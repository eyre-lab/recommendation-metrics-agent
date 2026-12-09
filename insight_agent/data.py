"""Auditable MIND catalog and local/PostgreSQL content snapshot verification.

The query catalog is derived only from source data metadata, never eval cases.
"""
from __future__ import annotations

import csv
import hashlib
import json
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data/mind"
VIEW = "analytics_v2.rec_daily"
FIELDS = ("event_date","split","category","subcategory","impressions","clicks")
COLUMNS = {"event_date":"date","split":"text","category":"text","subcategory":"text","impressions":"bigint","clicks":"bigint"}


class SnapshotMismatch(RuntimeError):
    """The current files/database no longer match the frozen source manifest."""


def file_hash(path):
    digest=hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda:stream.read(1024*1024),b""):
            digest.update(block)
    return digest.hexdigest()


def load_source():
    return json.loads((DATA / "source.json").read_text(encoding="utf-8-sig"))


def load_rows():
    with (DATA / "rec_daily.csv").open(encoding="utf-8",newline="") as stream:
        reader=csv.DictReader(stream)
        if tuple(reader.fieldnames or ()) != FIELDS:
            raise SnapshotMismatch("Unexpected MIND aggregate CSV columns")
        return [(*[r[k] for k in FIELDS[:4]],int(r["impressions"]),int(r["clicks"])) for r in reader]


def content_hash(rows):
    normalized=[list(row) for row in rows]
    return hashlib.sha256(json.dumps(normalized,ensure_ascii=False,separators=(",",":")).encode()).hexdigest()


def verify_local_snapshot(require_raw=False):
    source=load_source()
    if file_hash(DATA / "rec_daily.csv") != source["aggregate_sha256"]:
        raise SnapshotMismatch("MIND aggregate CSV SHA256 does not match source.json")
    rows=load_rows()
    if len(rows)!=source["aggregate_rows"] or len(set(r[:4] for r in rows))!=len(rows):
        raise SnapshotMismatch("MIND aggregate row count/key integrity mismatch")
    totals=defaultdict(lambda:[0,0,0])
    for day,split,category,subcategory,impressions,clicks in rows:
        if impressions<0 or clicks<0 or clicks>impressions:
            raise SnapshotMismatch("Invalid MIND count constraints")
        totals[split][0]+=1
        totals[split][1]+=impressions
        totals[split][2]+=clicks
    for split,summary in source["splits"].items():
        if totals[split]!=[summary["aggregate_rows"],summary["impressions"],summary["clicks"]]:
            raise SnapshotMismatch("MIND split totals differ from source manifest")
    if require_raw:
        for split,archive in source["archives"].items():
            if file_hash(ROOT/archive["path"]) != archive["sha256"]:
                raise SnapshotMismatch(f"MIND {split} archive SHA256 mismatch")
            for member in source["splits"][split]["files"].values():
                if file_hash(ROOT/member["path"]) != member["sha256"]:
                    raise SnapshotMismatch(f"MIND {split} extracted member SHA256 mismatch")
    return {"verified":True,"aggregate_sha256":source["aggregate_sha256"],"source_sha256":file_hash(DATA/"source.json"),
            "content_sha256":content_hash(rows),"aggregate_rows":len(rows),"impressions":sum(r[4] for r in rows),
            "clicks":sum(r[5] for r in rows),"raw_verified":require_raw}


def build_catalog(write=True):
    identity=verify_local_snapshot()
    source=load_source()
    relationships=defaultdict(set)
    for row in load_rows():
        relationships[row[2]].add(row[3])
    dates={split:{"start_date":m["date_min"],"end_date_inclusive":m["date_max"],
                  "date_min":m["date_min"],"date_max":m["date_max"],"event_dates":list(m["dates"])}
           for split,m in source["splits"].items()}
    catalog={"schema_version":source["schema_version"],"dataset":"MIND-small train+dev complete",
             "view":VIEW,"allowed_view":VIEW,"columns":COLUMNS,"fields":list(FIELDS),
             "timezone":"source_logged","date_min":source["date_min"],"date_max":source["date_max"],
             "splits":["train","dev"],"categories":source["categories"],"subcategories":source["subcategories"],
             "category_subcategories":{k:sorted(v) for k,v in sorted(relationships.items())},
             "values":{"split":["train","dev"],"category":source["categories"],"subcategory":source["subcategories"]},
             "date_ranges":dates,"source_path":"data/mind/source.json","snapshot":identity,
             "metrics":{"impressions":{"label":"候选曝光量","formula":"SUM(impressions)","unit":"条"},
                        "clicks":{"label":"点击量","formula":"SUM(clicks)","unit":"次"},
                        "ctr":{"label":"样本点击率","formula":"SUM(clicks)::numeric / NULLIF(SUM(impressions),0)","unit":"比例"}},
             "warnings":["Click proportion describes released labeled candidates, not production CTR.",
                         "The original logged timestamp has no specified timezone; use source calendar date.",
                         "User/request distinct counts and impression position are not exposed by this view."]}
    if write:
        (DATA/"catalog.json").write_text(json.dumps(catalog,ensure_ascii=False,indent=2),encoding="utf-8")
    return catalog


def load_catalog():
    # Re-derive from checked CSV/source rather than trusting a stale edited catalog.
    return build_catalog(write=False)


get_catalog=load_catalog


def verify_database(config_path=None, *, require_raw=False):
    import psycopg
    local=verify_local_snapshot(require_raw=require_raw)
    config=json.loads(Path(config_path or ROOT/"db_v2.local.json").read_text(encoding="utf-8-sig"))
    with psycopg.connect(**config["reader"],connect_timeout=5) as conn:
        with conn.transaction():
            conn.execute("SET TRANSACTION READ ONLY")
            conn.execute("SET LOCAL search_path=pg_catalog")
            conn.execute("SET LOCAL statement_timeout='5000ms'")
            rows=conn.execute("SELECT event_date,split,category,subcategory,impressions,clicks FROM analytics_v2.rec_daily ORDER BY event_date,split,category,subcategory").fetchall()
    actual=[(r[0].isoformat(),*r[1:]) for r in rows]
    expected=sorted(load_rows())
    if actual != expected:
        raise SnapshotMismatch("PostgreSQL MIND authorized view differs from complete local aggregate snapshot")
    return {**local,"database_verified":True,"database":"rec_analytics_v2","view":VIEW,"database_content_sha256":content_hash(actual)}
