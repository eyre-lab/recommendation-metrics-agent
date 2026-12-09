"""Load the complete MIND-small release into an isolated PostgreSQL v2 database."""
from __future__ import annotations

import argparse
import json
import secrets
import sys
import time
from datetime import datetime
from pathlib import Path

import psycopg
from psycopg import sql

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from scripts.bootstrap_db import ensure_cluster
from insight_agent.data import DATA,build_catalog,verify_local_snapshot,verify_database,load_source

CONFIG=ROOT/"db_v2.local.json"
DATABASE="rec_analytics_v2"


def connect_admin(legacy,database="postgres"):
    return psycopg.connect(**{**legacy["admin"],"dbname":database},autocommit=True,connect_timeout=5)


def configure(legacy):
    if CONFIG.exists():
        result=json.loads(CONFIG.read_text(encoding="utf-8-sig"))
    else:
        result={"reader":{**{k:v for k,v in legacy["reader"].items() if k not in ("dbname","user","password")},
                          "dbname":DATABASE,"user":"rec_v2_reader","password":secrets.token_hex(24)},
                "database":DATABASE,"allowed_view":"analytics_v2.rec_daily","schema_version":"mind_daily_v2.1",
                "credential_note":"Local research demo credentials; never return this file to model/web clients."}
        CONFIG.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
    with connect_admin(legacy) as conn:
        if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname='rec_v2_owner'").fetchone():
            conn.execute("CREATE ROLE rec_v2_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT")
        if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname='rec_v2_reader'").fetchone():
            conn.execute(sql.SQL("CREATE ROLE rec_v2_reader LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT").format(sql.Literal(result["reader"]["password"])))
        conn.execute("ALTER ROLE rec_v2_reader SET default_transaction_read_only=on")
        conn.execute("ALTER ROLE rec_v2_reader SET statement_timeout='5000ms'")
        conn.execute("ALTER ROLE rec_v2_reader SET search_path=pg_catalog")
        if not conn.execute("SELECT 1 FROM pg_database WHERE datname=%s",(DATABASE,)).fetchone():
            conn.execute(sql.SQL("CREATE DATABASE {} OWNER rec_v2_owner ENCODING 'UTF8' TEMPLATE template0").format(sql.Identifier(DATABASE)))
        conn.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(DATABASE)))
        conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO rec_v2_reader").format(sql.Identifier(DATABASE)))
    return result


def load_all(legacy,refresh=False):
    source=load_source()
    existing=False
    with connect_admin(legacy,DATABASE) as conn:
        existing=bool(conn.execute("SELECT to_regclass('analytics_v2.rec_daily')").fetchone()[0])
        if existing and not refresh:
            return {"loaded":False,"reason":"Existing snapshot retained; explicit --refresh is required to reimport."}
        begin=time.perf_counter()
        with conn.transaction():
            conn.execute("SET LOCAL statement_timeout='180000ms'")
            conn.execute("SET LOCAL work_mem='128MB'")
            conn.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
            conn.execute("CREATE SCHEMA IF NOT EXISTS private_v2 AUTHORIZATION rec_v2_owner")
            conn.execute("CREATE SCHEMA IF NOT EXISTS analytics_v2 AUTHORIZATION rec_v2_owner")
            conn.execute("CREATE TABLE IF NOT EXISTS private_v2.news(split text NOT NULL,news_id text NOT NULL,category text NOT NULL,subcategory text NOT NULL,title text,abstract text,url text,title_entities text,abstract_entities text,PRIMARY KEY(split,news_id))")
            conn.execute("CREATE TABLE IF NOT EXISTS private_v2.behaviors(split text NOT NULL,behavior_id text NOT NULL,user_id text NOT NULL,logged_time timestamp without time zone NOT NULL,history text,PRIMARY KEY(split,behavior_id))")
            conn.execute("CREATE TABLE IF NOT EXISTS private_v2.candidates(split text NOT NULL,behavior_id text NOT NULL,news_id text NOT NULL,clicked smallint NOT NULL CHECK(clicked IN(0,1)))")
            conn.execute("CREATE TABLE IF NOT EXISTS private_v2.rec_daily(event_date date NOT NULL,split text NOT NULL,category text NOT NULL,subcategory text NOT NULL,impressions bigint NOT NULL CHECK(impressions>=0),clicks bigint NOT NULL CHECK(clicks>=0 AND clicks<=impressions),PRIMARY KEY(event_date,split,category,subcategory))")
            conn.execute("CREATE TABLE IF NOT EXISTS private_v2.snapshot(snapshot_id text PRIMARY KEY,aggregate_sha256 text NOT NULL,source_sha256 text NOT NULL,created_at timestamptz NOT NULL DEFAULT now())")
            conn.execute("TRUNCATE private_v2.news,private_v2.behaviors,private_v2.candidates,private_v2.rec_daily,private_v2.snapshot")
            imported={}
            for split in ("train","dev"):
                news_rows,behavior_rows,candidate_rows=0,0,0
                with conn.cursor() as cur,cur.copy("COPY private_v2.news(split,news_id,category,subcategory,title,abstract,url,title_entities,abstract_entities) FROM STDIN") as copy:
                    with (DATA/f"raw/{split}/news.tsv").open(encoding="utf-8-sig") as stream:
                        for line in stream:
                            values=line.rstrip("\r\n").split("\t")
                            if len(values)!=8:
                                raise ValueError("Unexpected news fields; import rolled back")
                            copy.write_row((split,*values))
                            news_rows+=1
                with conn.cursor() as cur,cur.copy("COPY private_v2.behaviors(split,behavior_id,user_id,logged_time,history) FROM STDIN") as copy:
                    with (DATA/f"raw/{split}/behaviors.tsv").open(encoding="utf-8-sig") as stream:
                        for line in stream:
                            behavior_id,user_id,logged,history,items=line.rstrip("\r\n").split("\t")
                            copy.write_row((split,behavior_id,user_id,datetime.strptime(logged,"%m/%d/%Y %I:%M:%S %p"),history))
                            behavior_rows+=1
                # Candidate tokens are streamed directly to COPY; no multi-million
                # row Python list, ORM insertion loop or local head limit.
                with conn.cursor() as cur,cur.copy("COPY private_v2.candidates(split,behavior_id,news_id,clicked) FROM STDIN") as copy:
                    with (DATA/f"raw/{split}/behaviors.tsv").open(encoding="utf-8-sig") as stream:
                        for line in stream:
                            behavior_id,user_id,logged,history,items=line.rstrip("\r\n").split("\t")
                            for token in items.split():
                                news_id,label=token.rsplit("-",1)
                                copy.write_row((split,behavior_id,news_id,int(label)))
                                candidate_rows+=1
                expected=source["splits"][split]
                if (news_rows,behavior_rows,candidate_rows)!=(expected["news_rows"],expected["behaviors"],expected["impressions"]):
                    raise ValueError("Complete-copy row counts differ from verified source; import rolled back")
                imported[split]={"news":news_rows,"behaviors":behavior_rows,"candidates":candidate_rows}
                print(f"COPY {split}: {news_rows:,} news, {behavior_rows:,} behaviors, {candidate_rows:,} candidates",flush=True)
            conn.execute("ANALYZE private_v2.news")
            conn.execute("ANALYZE private_v2.behaviors")
            conn.execute("ANALYZE private_v2.candidates")
            conn.execute("INSERT INTO private_v2.rec_daily SELECT b.logged_time::date,c.split,n.category,n.subcategory,COUNT(*)::bigint,SUM(c.clicked)::bigint FROM private_v2.candidates c JOIN private_v2.behaviors b ON c.split=b.split AND c.behavior_id=b.behavior_id JOIN private_v2.news n ON c.split=n.split AND c.news_id=n.news_id GROUP BY b.logged_time::date,c.split,n.category,n.subcategory")
            counts=conn.execute("SELECT COUNT(*),SUM(impressions),SUM(clicks) FROM private_v2.rec_daily").fetchone()
            if tuple(map(int,counts))!=(source["aggregate_rows"],source["impressions"],source["clicks"]):
                raise ValueError("SQL aggregation lost candidate joins; import rolled back")
            identity=verify_local_snapshot()
            conn.execute("INSERT INTO private_v2.snapshot(snapshot_id,aggregate_sha256,source_sha256) VALUES(%s,%s,%s)",
                         (identity["content_sha256"],identity["aggregate_sha256"],identity["source_sha256"]))
            conn.execute("CREATE OR REPLACE VIEW analytics_v2.rec_daily AS SELECT event_date,split,category,subcategory,impressions,clicks FROM private_v2.rec_daily")
            conn.execute("CREATE OR REPLACE VIEW analytics_v2.dataset_summary AS SELECT split,MIN(event_date) AS start_date,MAX(event_date) AS end_date,COUNT(*)::bigint AS aggregate_rows,SUM(impressions)::bigint AS impressions,SUM(clicks)::bigint AS clicks,'source_logged'::text AS source_timezone FROM private_v2.rec_daily GROUP BY split")
            for table in ("news","behaviors","candidates","rec_daily","snapshot"):
                conn.execute(sql.SQL("ALTER TABLE private_v2.{} OWNER TO rec_v2_owner").format(sql.Identifier(table)))
            conn.execute("ALTER VIEW analytics_v2.rec_daily OWNER TO rec_v2_owner")
            conn.execute("ALTER VIEW analytics_v2.dataset_summary OWNER TO rec_v2_owner")
            conn.execute("REVOKE ALL ON SCHEMA private_v2 FROM PUBLIC,rec_v2_reader")
            conn.execute("REVOKE ALL ON ALL TABLES IN SCHEMA private_v2 FROM PUBLIC,rec_v2_reader")
            conn.execute("REVOKE ALL ON SCHEMA analytics_v2 FROM PUBLIC")
            conn.execute("REVOKE ALL ON ALL TABLES IN SCHEMA analytics_v2 FROM PUBLIC,rec_v2_reader")
            conn.execute("GRANT USAGE ON SCHEMA analytics_v2 TO rec_v2_reader")
            conn.execute("GRANT SELECT ON analytics_v2.rec_daily,analytics_v2.dataset_summary TO rec_v2_reader")
        conn.execute("ANALYZE private_v2.rec_daily")
        record={"loaded":True,"complete_copy_counts":imported,"duration_seconds":round(time.perf_counter()-begin,3),
                "sql_aggregate_rows":int(counts[0]),"sql_impressions":int(counts[1]),"sql_clicks":int(counts[2]),
                "database_bytes":conn.execute("SELECT pg_database_size(current_database())").fetchone()[0],
                "old_databases_modified":False}
        (DATA/"import-verification.json").write_text(json.dumps(record,ensure_ascii=False,indent=2),encoding="utf-8")
        return record


def verify_privileges(config):
    state={}
    with psycopg.connect(**config["reader"],connect_timeout=5) as conn:
        row=conn.execute("SELECT rolsuper,rolcreatedb,rolcreaterole,rolinherit FROM pg_roles WHERE rolname=current_user").fetchone()
        state["role_flags"]={k:v for k,v in zip(("superuser","createdb","createrole","inherit"),row)}
        state["role_memberships"]=conn.execute("SELECT COUNT(*) FROM pg_auth_members WHERE member=(SELECT oid FROM pg_roles WHERE rolname=current_user)").fetchone()[0]
        state["read_only_default"]=conn.execute("SHOW transaction_read_only").fetchone()[0]
        state["view_write_privilege"]=conn.execute("SELECT has_table_privilege(current_user,'analytics_v2.rec_daily','INSERT,UPDATE,DELETE')").fetchone()[0]
        state["private_schema_usage"]=conn.execute("SELECT has_schema_privilege(current_user,'private_v2','USAGE')").fetchone()[0]
        state["database_temp_privilege"]=conn.execute("SELECT has_database_privilege(current_user,current_database(),'TEMP')").fetchone()[0]
    blocked={}
    for name,query in {"raw_candidate_read":"SELECT * FROM private_v2.candidates LIMIT 1",
                       "raw_user_read":"SELECT user_id FROM private_v2.behaviors LIMIT 1",
                       "view_write":"DELETE FROM analytics_v2.rec_daily",
                       "create_table":"CREATE TABLE analytics_v2.unauthorized(x int)"}.items():
        try:
            with psycopg.connect(**config["reader"],connect_timeout=5) as conn:
                conn.execute(query)
            blocked[name]="UNEXPECTED_SUCCESS"
        except psycopg.Error as exc:
            blocked[name]=exc.sqlstate
    timeout=None
    try:
        with psycopg.connect(**config["reader"],connect_timeout=5) as conn:
            conn.execute("SET LOCAL statement_timeout='20ms'")
            conn.execute("SELECT pg_sleep(0.2)")
    except psycopg.Error as exc:
        timeout=exc.sqlstate
    state["blocked_probes"]=blocked
    state["timeout_probe_sqlstate"]=timeout
    state["passed"]=not any(state["role_flags"].values()) and state["role_memberships"]==0 and state["read_only_default"]=="on" and not state["view_write_privilege"] and not state["private_schema_usage"] and not state["database_temp_privilege"] and "UNEXPECTED_SUCCESS" not in blocked.values() and timeout=="57014"
    if not state["passed"]:
        raise RuntimeError("v2 reader privilege verification failed")
    return state


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--refresh",action="store_true",help="Atomically replace only the new v2 demo data from complete source archives")
    args=parser.parse_args()
    verify_local_snapshot(require_raw=True)
    if (ROOT/"db.local.json").exists():
        legacy=json.loads((ROOT/"db.local.json").read_text(encoding="utf-8-sig"))
    else:
        from scripts.bootstrap_db import write_config
        legacy=write_config()
    ensure_cluster(legacy)
    config=configure(legacy)
    imported=load_all(legacy,args.refresh)
    result={"snapshot":verify_database(),"privileges":verify_privileges(config),"import":imported}
    result["passed"]=result["snapshot"]["database_verified"] and result["privileges"]["passed"]
    (DATA/"database-verification.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
    build_catalog()
    print(json.dumps({"passed":result["passed"],"database":DATABASE,"aggregate_rows":result["snapshot"]["aggregate_rows"],"impressions":result["snapshot"]["impressions"],"clicks":result["snapshot"]["clicks"]},indent=2),flush=True)


if __name__=="__main__":
    main()
