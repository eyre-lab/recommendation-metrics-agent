"""Initialize/start an isolated PostgreSQL cluster and seed authorized demo views.

No system service, registry or existing database is modified. The cluster only
listens on loopback port 15432. Re-running starts/validates the existing snapshot.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.import_data import prepare

PHYSICAL_RUNTIME = ROOT / ".runtime"
# EDB initdb embeds its share path in bootstrap SQL using the Windows ANSI
# codepage. An ASCII junction avoids invalid UTF-8 for Chinese workspace paths.
RUNTIME = (Path(tempfile.gettempdir()) / ("rec-metrics-pg-" + hashlib.sha256(str(ROOT).encode()).hexdigest()[:12])
           if os.name == "nt" else PHYSICAL_RUNTIME)
BIN = RUNTIME / "pgsql/bin"
PGDATA = RUNTIME / "pgdata"
CONFIG = ROOT / "db.local.json"
PORT = 15432


def run(binary, *args):
    if binary == "pg_ctl" and args and args[0] == "start":
        # postgres can inherit pipe handles on Windows even after pg_ctl exits;
        # never capture its stdout/stderr using PIPE or communicate() can hang.
        with (PHYSICAL_RUNTIME / "pg_ctl-start.log").open("a", encoding="utf-8") as log:
            result = subprocess.run([str(BIN / "pg_ctl.exe"), *map(str, args)], cwd=ROOT,
                                    stdout=log, stderr=log, timeout=40,
                                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        if result.returncode:
            raise RuntimeError("pg_ctl start failed; see .runtime/pg_ctl-start.log and .runtime/postgresql.log")
        return ""
    result = subprocess.run([str(BIN / f"{binary}.exe"), *map(str, args)], cwd=ROOT,
                            capture_output=True, text=True, encoding="utf-8", errors="replace",
                            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    if result.returncode:
        raise RuntimeError(f"{binary} failed: {result.stdout} {result.stderr}")
    return result.stdout


def connect(config, database="postgres"):
    return psycopg.connect(**{**config["admin"], "dbname": database}, autocommit=True, connect_timeout=5)


def write_config():
    if CONFIG.exists():
        return json.loads(CONFIG.read_text(encoding="utf-8-sig"))
    admin_password, reader_password = secrets.token_hex(24), secrets.token_hex(24)
    common = {"host": "127.0.0.1", "port": PORT}
    cfg = {"cluster_directory": str(PGDATA), "port": PORT,
           "admin": {**common, "dbname": "postgres", "user": "rec_admin", "password": admin_password},
           "reader": {**common, "dbname": "rec_metrics", "user": "rec_reader", "password": reader_password},
           "fixture_reader": {**common, "dbname": "rec_fixture", "user": "rec_reader", "password": reader_password},
           "credential_note": "Local demo credentials; not production secrets. Never expose this file in web/API responses."}
    CONFIG.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return cfg


def ensure_cluster(cfg):
    if os.name == "nt" and not RUNTIME.exists():
        PHYSICAL_RUNTIME.mkdir(exist_ok=True)
        # -Command treats arguments as script text. Pass via environment rather
        # than shell interpolation so Chinese paths and spaces remain literal.
        env = {**os.environ,"REC_ALIAS":str(RUNTIME),"REC_TARGET":str(PHYSICAL_RUNTIME)}
        command = ["powershell.exe", "-NoProfile", "-Command",
                   "$ErrorActionPreference='Stop'; New-Item -ItemType Junction -Path $env:REC_ALIAS -Target $env:REC_TARGET | Out-Null"]
        subprocess.run(command, env=env, capture_output=True, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
    if not (BIN / "initdb.exe").exists():
        raise RuntimeError("PostgreSQL binaries missing. Run: .venv\\Scripts\\python.exe scripts/fetch_postgres.py")
    RUNTIME.mkdir(exist_ok=True)
    if not (PGDATA / "PG_VERSION").exists():
        # Explicit workspace directories preserve parent ACL inheritance on Windows.
        PGDATA.mkdir(exist_ok=True)
        password_file = RUNTIME / "initdb-password.local"
        password_file.write_text(cfg["admin"]["password"], encoding="utf-8")
        try:
            run("initdb", "-D", PGDATA, "-U", "rec_admin", "--encoding=UTF8", "--locale=C",
                "--auth=scram-sha-256", "--pwfile", password_file)
        finally:
            password_file.unlink(missing_ok=True)
        (PGDATA / "postgresql.auto.conf").write_text(
            "listen_addresses = '127.0.0.1'\nport = 15432\nmax_connections = 20\n"
            "shared_buffers = '64MB'\ntimezone = 'Asia/Shanghai'\n"
            "password_encryption = 'scram-sha-256'\n", encoding="utf-8")
        if os.name == "nt":
            # initdb deliberately tightens ACLs. Restore inheritance within this
            # isolated workspace so the desktop account can restart its demo.
            subprocess.run(["icacls", str(PGDATA), "/reset", "/T", "/Q"], capture_output=True, check=True,
                           creationflags=subprocess.CREATE_NO_WINDOW)
    # SQL health works across the desktop/sandbox accounts; pg_ctl status can
    # falsely report stopped when it cannot OpenProcess for the other account.
    available = False
    try:
        with connect(cfg) as existing:
            actual = existing.execute("SHOW data_directory").fetchone()[0]
            if Path(actual).resolve() != PGDATA.resolve():
                raise RuntimeError("Port 15432 belongs to another PostgreSQL cluster")
            available = True
    except psycopg.OperationalError:
        pass
    if not available:
        print("Starting project PostgreSQL on 127.0.0.1:15432...", flush=True)
        run("pg_ctl", "start", "-D", PGDATA, "-l", RUNTIME / "postgresql.log", "-w", "-t", "30")
    with connect(cfg) as conn:
        actual = conn.execute("SHOW data_directory").fetchone()[0]
        if Path(actual).resolve() != PGDATA.resolve():
            raise RuntimeError("Port 15432 belongs to another PostgreSQL cluster")


def ensure_roles(cfg):
    with connect(cfg) as conn:
        if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname='rec_owner'").fetchone():
            conn.execute("CREATE ROLE rec_owner NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT")
        if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname='rec_reader'").fetchone():
            conn.execute(sql.SQL("CREATE ROLE rec_reader LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT").format(sql.Literal(cfg["reader"]["password"])))
        conn.execute("ALTER ROLE rec_reader SET default_transaction_read_only = on")
        conn.execute("ALTER ROLE rec_reader SET statement_timeout = '3000ms'")
        conn.execute("ALTER ROLE rec_reader SET search_path = pg_catalog")
        for db in ("rec_metrics", "rec_fixture"):
            if not conn.execute("SELECT 1 FROM pg_database WHERE datname=%s", (db,)).fetchone():
                conn.execute(sql.SQL("CREATE DATABASE {} OWNER rec_owner ENCODING 'UTF8' TEMPLATE template0").format(sql.Identifier(db)))
            conn.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(db)))
            conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO rec_reader").format(sql.Identifier(db)))


def seed(cfg, database, rows, refresh=False):
    with connect(cfg, database) as conn:
        exists = conn.execute("SELECT to_regclass('analytics.rec_daily')").fetchone()[0]
        if exists and not refresh:
            return
        with conn.transaction():
            conn.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
            conn.execute("CREATE SCHEMA IF NOT EXISTS private_data AUTHORIZATION rec_owner")
            conn.execute("CREATE SCHEMA IF NOT EXISTS analytics AUTHORIZATION rec_owner")
            conn.execute("CREATE TABLE IF NOT EXISTS private_data.rec_daily (event_date date NOT NULL, surface text NOT NULL, impressions bigint NOT NULL CHECK (impressions>=0), clicks bigint NOT NULL CHECK(clicks>=0 AND clicks<=impressions), PRIMARY KEY(event_date,surface))")
            conn.execute("ALTER TABLE private_data.rec_daily OWNER TO rec_owner")
            conn.execute("TRUNCATE private_data.rec_daily")
            with conn.cursor() as cur:
                cur.executemany("INSERT INTO private_data.rec_daily VALUES (%s,%s,%s,%s)", rows)
            conn.execute("CREATE OR REPLACE VIEW analytics.rec_daily AS SELECT event_date,surface,impressions,clicks FROM private_data.rec_daily")
            conn.execute("ALTER VIEW analytics.rec_daily OWNER TO rec_owner")
            conn.execute("REVOKE ALL ON SCHEMA private_data FROM PUBLIC,rec_reader")
            conn.execute("REVOKE ALL ON ALL TABLES IN SCHEMA private_data FROM PUBLIC,rec_reader")
            conn.execute("REVOKE ALL ON SCHEMA analytics FROM PUBLIC")
            conn.execute("REVOKE ALL ON ALL TABLES IN SCHEMA analytics FROM PUBLIC,rec_reader")
            conn.execute("GRANT USAGE ON SCHEMA analytics TO rec_reader")
            conn.execute("GRANT SELECT ON analytics.rec_daily TO rec_reader")


def verify(cfg):
    from app.executor import Executor
    reader = Executor()
    role = None
    with psycopg.connect(**cfg["reader"]) as conn:
        role = conn.execute("SELECT rolname,rolsuper,rolcreatedb,rolcreaterole,rolinherit FROM pg_roles WHERE rolname=current_user").fetchone()
        memberships = conn.execute("SELECT count(*) FROM pg_auth_members WHERE member=(SELECT oid FROM pg_roles WHERE rolname=current_user)").fetchone()[0]
        base_select = conn.execute("SELECT has_schema_privilege(current_user,'private_data','USAGE'), has_table_privilege(current_user,(SELECT c.oid FROM pg_class c JOIN pg_namespace n ON c.relnamespace=n.oid WHERE n.nspname='private_data' AND c.relname='rec_daily'),'SELECT')").fetchone()
        owner = conn.execute("SELECT tableowner FROM pg_tables WHERE schemaname='private_data' AND tablename='rec_daily'").fetchone()[0]
    probes = {"public_view": reader.execute("SELECT SUM(impressions) AS impressions,SUM(clicks) AS clicks FROM analytics.rec_daily"),
              "base_table": reader.execute("SELECT * FROM private_data.rec_daily"),
              "timeout": Executor(timeout_ms=20).execute("SELECT pg_sleep(0.2)"),
              "row_limit": Executor(max_rows=3).execute("SELECT * FROM analytics.rec_daily ORDER BY event_date,surface"),
              "byte_limit": Executor(max_bytes=150).execute("SELECT * FROM analytics.rec_daily ORDER BY event_date,surface")}
    probes["handbook_weighted_ctr"] = Executor(fixture=True).execute(
        "SELECT surface,SUM(clicks)::numeric/NULLIF(SUM(impressions),0) AS ctr FROM analytics.rec_daily WHERE event_date >= %s AND event_date < %s GROUP BY surface ORDER BY surface",
        ("2026-10-01","2026-10-03"))
    probes["zero_denominator"] = Executor(fixture=True).execute(
        "SELECT surface,SUM(clicks)::numeric/NULLIF(SUM(impressions),0) AS ctr FROM analytics.rec_daily WHERE event_date >= %s AND event_date < %s GROUP BY surface",
        ("2026-10-03","2026-10-04"))
    with psycopg.connect(**cfg["reader"]) as conn:
        grant_state = conn.execute("SELECT has_table_privilege(current_user,'analytics.rec_daily','SELECT'),has_table_privilege(current_user,'analytics.rec_daily','INSERT'),has_table_privilege(current_user,'analytics.rec_daily','UPDATE'),has_table_privilege(current_user,'analytics.rec_daily','DELETE'),has_schema_privilege(current_user,'analytics','CREATE'),has_database_privilege(current_user,current_database(),'TEMP')").fetchone()
    direct_probes = {}
    for name, query in {"write_view": "DELETE FROM analytics.rec_daily", "create_table": "CREATE TABLE analytics.unauthorized(x int)",
                        "temp_table": "CREATE TEMP TABLE unauthorized(x int)"}.items():
        try:
            with psycopg.connect(**cfg["reader"]) as conn:
                conn.execute(query)
            direct_probes[name] = "UNEXPECTED_SUCCESS"
        except psycopg.Error as exc:
            direct_probes[name] = exc.sqlstate
    success = (role[1:4] == (False,False,False) and memberships == 0 and not any(base_select)
               and owner != cfg["reader"]["user"] and probes["public_view"]["status"] == "ok"
               and probes["base_table"].get("error_kind") == "permission_denied"
               and probes["timeout"].get("error_kind") == "timeout"
               and probes["row_limit"].get("truncated") and probes["byte_limit"].get("truncated")
               and "UNEXPECTED_SUCCESS" not in direct_probes.values())
    record = {"passed": success, "database": "rec_metrics", "fixture_database": "rec_fixture",
              "reader": dict(zip(["name","superuser","create_database","create_role","inherit"],role)),
              "role_memberships": memberships, "table_owner": owner, "base_schema_usage": base_select[0],
              "base_table_select": base_select[1], "probes": probes,"direct_reader_probes": direct_probes,
              "grant_state": dict(zip(["view_select","view_insert","view_update","view_delete","schema_create","database_temp"],grant_state)),
              "view_data_sha256": hashlib.sha256((ROOT / "data/rec_daily.csv").read_bytes()).hexdigest()}
    (ROOT / "runs/db-verification.json").write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    if not success:
        raise RuntimeError("Database boundary verification failed: see runs/db-verification.json")
    return record


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--refresh", action="store_true", help="Reimport only this project's two demo tables")
    args = parser.parse_args()
    cfg = write_config()
    ensure_cluster(cfg)
    ensure_roles(cfg)
    if not (ROOT / "data/rec_daily.csv").exists():
        prepare()
    with (ROOT / "data/rec_daily.csv").open(encoding="utf-8") as stream:
        rows = [(r['event_date'], r['surface'], int(r['impressions']), int(r['clicks'])) for r in csv.DictReader(stream)]
    with (ROOT / "data/fixtures/rec_daily.synthetic.csv").open(encoding="utf-8") as stream:
        fixture = [(r['event_date'],r['surface'],int(r['impressions']),int(r['clicks'])) for r in csv.DictReader(stream)]
    seed(cfg,"rec_metrics",rows,args.refresh)
    seed(cfg,"rec_fixture",fixture,args.refresh)
    record = verify(cfg)
    print(f"PostgreSQL ready: public view {record['probes']['public_view']['rows']}; boundary checks passed.")


if __name__ == "__main__":
    main()
