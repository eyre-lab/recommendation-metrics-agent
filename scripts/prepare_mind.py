"""Download and fully aggregate the official MIND-small train/dev releases.

No additional sampling, timestamp synthesis, or negative downsampling is applied.
The entire ZIPs are retained and checked; only news/behaviors are extracted.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import csv
import hashlib
import json
import re
import time
import urllib.request
import zipfile
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data/mind"
OFFICIAL_SITE = "https://msnews.github.io/"
DESCRIPTION = "https://raw.githubusercontent.com/msnews/msnews.github.io/master/assets/doc/introduction.md"
REVISION = "2115068f457b577f93a268fffe22373e45727d89"
URLS = {split: f"https://huggingface.co/datasets/Recommenders/MIND/resolve/{REVISION}/MINDsmall_{split}.zip" for split in ("train", "dev")}
EXPECTED = {"train":{"sha256":"6ef97a271580b98ccfc4301ada55cc639423cb0576a78b8dcfcf74a4dbcc3194","bytes":52994575},
            "dev":{"sha256":"d6ce515dcaa6b6d47ddf0a326eebc8a31b84735ae410285c9882ca2a06eec669","bytes":30948560}}
FIELDS = ["event_date", "split", "category", "subcategory", "impressions", "clicks"]


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def atomic_json(path, record):
    path = Path(path)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


def download_split(split, force=False):
    target = DATA / "raw" / f"MINDsmall_{split}.zip"
    metadata_path = target.with_suffix(".download.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() and not force:
        with zipfile.ZipFile(target) as archive:
            invalid = archive.testzip()
            if invalid:
                raise RuntimeError(f"Cached ZIP CRC failed: {invalid}")
        meta = json.loads(metadata_path.read_text(encoding="utf-8")) if metadata_path.exists() else {}
        actual = sha256(target)
        if actual != EXPECTED[split]["sha256"] or target.stat().st_size != EXPECTED[split]["bytes"]:
            raise RuntimeError(f"Cached ZIP does not match pinned publisher LFS identity: {split}")
        if meta.get("sha256") and meta["sha256"] != actual:
            raise RuntimeError(f"Cached ZIP hash changed for {split}")
        return {**meta,"url":URLS[split],"path":str(target.relative_to(ROOT)),"bytes":target.stat().st_size,"sha256":actual,"zip_crc_checked":True}
    partial = target.with_suffix(".zip.part")
    for attempt in range(3):
        try:
            req = urllib.request.Request(URLS[split], headers={"User-Agent":"RecommendationMetricsResearch/2.0"})
            with urllib.request.urlopen(req, timeout=90) as response, partial.open("wb") as stream:
                headers = dict(response.headers)
                total, reported = 0, 0
                while chunk := response.read(1024 * 1024):
                    stream.write(chunk)
                    total += len(chunk)
                    if total - reported >= 8 * 1024 * 1024:
                        print(f"{split}: downloaded {total:,} bytes", flush=True)
                        reported = total
                expected = response.headers.get("Content-Length")
                if expected and int(expected) != total:
                    raise RuntimeError("Incomplete official ZIP download")
            with zipfile.ZipFile(partial) as archive:
                invalid = archive.testzip()
                if invalid:
                    raise RuntimeError(f"Downloaded ZIP CRC failed: {invalid}")
                if not {"news.tsv","behaviors.tsv"}.issubset(archive.namelist()):
                    raise RuntimeError("Missing required MIND archive members")
            if partial.stat().st_size != EXPECTED[split]["bytes"] or sha256(partial) != EXPECTED[split]["sha256"]:
                raise RuntimeError(f"Official mirror LFS checksum/size mismatch: {split}")
            partial.replace(target)
            meta = {"url": URLS[split], "path":str(target.relative_to(ROOT)),"bytes":target.stat().st_size,
                    "sha256":sha256(target),"downloaded_at_utc":datetime.now(timezone.utc).isoformat(),
                    "etag":headers.get("ETag"),"last_modified":headers.get("Last-Modified"),"zip_crc_checked":True,
                    "publisher_lfs_sha256":EXPECTED[split]["sha256"],"publisher_lfs_checked":True,
                    "mirror_revision":REVISION,
                    "integrity_note":"Complete ZIP checked against HTTP length, every ZIP member CRC32, and publisher mirror LFS SHA256 at pinned revision; not a cryptographic release signature."}
            atomic_json(metadata_path,meta)
            return meta
        except Exception:
            if attempt == 2:
                raise
            time.sleep(attempt+1)


def extract_and_aggregate(split):
    archive_path = DATA / "raw" / f"MINDsmall_{split}.zip"
    directory = DATA / "raw" / split
    directory.mkdir(exist_ok=True)
    members = {}
    with zipfile.ZipFile(archive_path) as archive:
        for filename in ("news.tsv","behaviors.tsv"):
            out = directory / filename
            # Only two explicit safe file names; never generic archive extraction.
            with archive.open(filename) as source, out.open("wb") as target:
                while chunk := source.read(1024 * 1024):
                    target.write(chunk)
            members[filename] = {"path":str(out.relative_to(ROOT)),"bytes":out.stat().st_size,"sha256":sha256(out)}
    news = {}
    with (directory / "news.tsv").open(encoding="utf-8-sig") as stream:
        for line_number, line in enumerate(stream,1):
            row = line.rstrip("\r\n").split("\t")
            if len(row) != 8 or not row[0] or not row[1] or not row[2]:
                raise ValueError(f"Invalid {split} news row {line_number}")
            if row[0] in news:
                raise ValueError(f"Duplicate news ID in {split}: {row[0]}")
            news[row[0]] = (row[1],row[2])
    aggregate = defaultdict(lambda: [0,0])
    dates = defaultdict(lambda: {"behaviors":0,"impressions":0,"clicks":0})
    users, behavior_ids, used_news = set(), set(), set()
    behaviors, candidates, clicks, duplicate_candidates = 0,0,0,0
    minimum_time, maximum_time = None, None
    with (directory / "behaviors.tsv").open(encoding="utf-8-sig") as stream:
        for line_number, line in enumerate(stream,1):
            row = line.rstrip("\r\n").split("\t")
            if len(row) != 5:
                raise ValueError(f"Invalid {split} behavior row {line_number}")
            behavior_id,user_id,logged,history,items = row
            if behavior_id in behavior_ids:
                raise ValueError(f"Duplicate behavior ID in {split}: {behavior_id}")
            behavior_ids.add(behavior_id)
            users.add(user_id)
            parsed = datetime.strptime(logged,"%m/%d/%Y %I:%M:%S %p")
            minimum_time = min(minimum_time,parsed) if minimum_time else parsed
            maximum_time = max(maximum_time,parsed) if maximum_time else parsed
            day = parsed.date().isoformat()
            behaviors += 1
            dates[day]["behaviors"] += 1
            seen = set()
            for token in items.split():
                news_id,label = token.rsplit("-",1)
                if label not in ("0","1") or news_id not in news:
                    raise ValueError(f"Unknown news ID or label at {split} behavior {line_number}: {token}")
                if news_id in seen:
                    duplicate_candidates += 1
                seen.add(news_id)
                used_news.add(news_id)
                clicked = int(label)
                category,subcategory = news[news_id]
                aggregate[(day,split,category,subcategory)][0] += 1
                aggregate[(day,split,category,subcategory)][1] += clicked
                dates[day]["impressions"] += 1
                dates[day]["clicks"] += clicked
                candidates += 1
                clicks += clicked
    record = {"split":split,"files":members,"news_rows":len(news),"news_ids_in_candidates":len(used_news),
              "behaviors":behaviors,"unique_users":len(users),"impressions":candidates,"clicks":clicks,
              "nonclicks":candidates-clicks,"duplicate_candidate_tokens":duplicate_candidates,
              "source_time_min":minimum_time.isoformat(),"source_time_max":maximum_time.isoformat(),
              "date_min":min(dates),"date_max":max(dates),"dates":dict(sorted(dates.items())),
              "categories":sorted({v[0] for v in news.values()}),"subcategories":sorted({v[1] for v in news.values()}),
              "aggregate_rows":len(aggregate),"unmatched_news_ids":0}
    return aggregate,record,users,set(news)


def prepare(download=False):
    DATA.mkdir(parents=True,exist_ok=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        archives = dict(zip(URLS,pool.map(lambda split:download_split(split,download),URLS)))
    reference=DATA / "reference"
    reference.mkdir(exist_ok=True)
    for name,url in (("official-site.html",OFFICIAL_SITE),("official-description.md",DESCRIPTION)):
        out=reference / name
        if not out.exists():
            with urllib.request.urlopen(url,timeout=30) as response:
                out.write_bytes(response.read())
    counts,split_meta,all_users,all_news = {},{},set(),set()
    for split in URLS:
        aggregation,info,users,news = extract_and_aggregate(split)
        counts.update(aggregation)
        split_meta[split] = info
        all_users.update(users)
        all_news.update(news)
        print(f"{split}: {info['behaviors']:,} behaviors, {info['impressions']:,} candidate labels, {info['clicks']:,} clicks",flush=True)
    output=DATA / "rec_daily.csv"
    with output.open("w",encoding="utf-8",newline="") as stream:
        writer=csv.writer(stream)
        writer.writerow(FIELDS)
        writer.writerows((*key,*value) for key,value in sorted(counts.items()))
    report={"dataset":"Microsoft MIND-small complete train and dev releases","schema_version":"mind_daily_v2.1",
            "official_site":OFFICIAL_SITE,"documentation_url":"https://github.com/msnews/msnews.github.io/blob/master/assets/doc/introduction.md",
            "license_url":"https://github.com/msnews/MIND/blob/master/MSR%20License_Data.pdf",
            "download_provenance":{"official_code":"https://github.com/recommenders-team/recommenders/blob/main/recommenders/models/newsrec/newsrec_utils.py",
                                   "mirror":"https://huggingface.co/datasets/Recommenders/MIND","revision":REVISION,
                                   "note":"Legacy Azure release endpoint returned HTTP 409 (public access disabled). Used the complete release mirror currently referenced by official Recommenders code; not an Azure download success claim."},
            "source_timezone":"source_logged","timezone_note":"Source uses MM/DD/YYYY hh:mm:ss AM/PM but the official format description does not specify a timezone. No timezone conversion applied.",
            "archives":archives,"splits":split_meta,"date_min":min(key[0] for key in counts),"date_max":max(key[0] for key in counts),
            "categories":sorted({key[2] for key in counts}),"subcategories":sorted({key[3] for key in counts}),
            "distinct_user_id_strings_across_splits":len(all_users),"unique_news_across_splits":len(all_news),
            "user_identity_note":"User IDs are anonymized dataset strings; no claim of cross-split global person identity or additive distinct-user counts is made.",
            "behaviors":sum(x["behaviors"] for x in split_meta.values()),"impressions":sum(x["impressions"] for x in split_meta.values()),
            "clicks":sum(x["clicks"] for x in split_meta.values()),"aggregate_rows":len(counts),
            "aggregate_file":"data/mind/rec_daily.csv","aggregate_sha256":sha256(output),
            "prepared_at_utc":datetime.now(timezone.utc).isoformat(),"derived_from_complete_archives":True,
            "transforms":{"event_date":"Calendar date of original behavior Time; no timezone conversion.","split":"Official archive membership (train/dev), retained as a first-class query filter.",
                          "category_subcategory":"Join each candidate news ID to news.tsv within its own archive.","impressions":"Count every newsID-0 or newsID-1 token in behavior Impressions, not the number of behavior rows.",
                          "clicks":"Sum binary labels from the candidate Impressions column; History IDs never counted as current clicks.",
                          "ctr":"SUM(clicks)::numeric / NULLIF(SUM(impressions),0). Descriptive labeled-candidate click proportion; not a production population CTR.",
                          "aggregation":"event_date × split × category × subcategory, every valid candidate counted once as recorded; no additional sampling or deduplication.",
                          "unexposed_measures":"Unique request/user counts are summarized only at source/split level; they are not additive category/day metrics and are absent from rec_daily."},
            "limitations":["MIND-small samples 50,000 users from MIND; it is not the full MIND release.","Both complete small-release archives were processed; no local head, random subset or negative subsampling was applied.",
                            "Recorded candidate/non-click sampling and research release construction do not establish production CTR or causal effects.","Candidate ordering is shuffled in the official data; no position/surface ranking analysis is claimed.",
                            "Training and validation dates/splits differ; combining them describes this released sample, not an A/B experiment."],
            "references":{name:{"path":str((reference/name).relative_to(ROOT)),"sha256":sha256(reference/name)} for name in ("official-site.html","official-description.md")}}
    path=DATA / "source.json"
    if path.exists():
        old=json.loads(path.read_text(encoding="utf-8"))
        if old.get("aggregate_sha256")==report["aggregate_sha256"] and {k:v["sha256"] for k,v in old.get("archives",{}).items()}=={k:v["sha256"] for k,v in archives.items()}:
            report["prepared_at_utc"]=old["prepared_at_utc"]
    atomic_json(path,report)
    import sys
    if str(ROOT) not in sys.path:
        sys.path.insert(0,str(ROOT))
    from insight_agent.data import build_catalog
    build_catalog()
    print(json.dumps({k:report[k] for k in ("date_min","date_max","categories","behaviors","impressions","clicks","aggregate_rows","aggregate_sha256")},ensure_ascii=False,indent=2),flush=True)
    return report


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--download",action="store_true",help="Redownload both complete official ZIP files")
    args=parser.parse_args()
    prepare(args.download)
