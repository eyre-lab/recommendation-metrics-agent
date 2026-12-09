"""Create auditable daily aggregates from the pinned public YiDian News sample."""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import urllib.request
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
COMMIT = "6e87f4d59a13a313dc38808df678ed24533430e1"
PATH = "examples/matching/data/yidian_news/yidian_news_sampled.csv"
SOURCE = f"https://raw.githubusercontent.com/datawhalechina/torch-rechub/{COMMIT}/{PATH}"


def prepare(download=False):
    raw = ROOT / "data/raw/yidian_news_sampled.csv"
    raw.parent.mkdir(parents=True, exist_ok=True)
    if download or not raw.exists():
        with urllib.request.urlopen(SOURCE, timeout=60) as response:
            raw.write_bytes(response.read())
    content = raw.read_bytes()
    data = list(csv.DictReader(io.StringIO(content.decode("utf-8-sig"))))
    counts = defaultdict(lambda: [0, 0])
    surface_counts = defaultdict(lambda: [0, 0])
    for row in data:
        clicked = int(row["click"])
        position = int(row["showPos"])
        if clicked not in (0, 1) or position < 0:
            raise ValueError("Unexpected click label or recommendation position")
        # Source timestamp magnitude is Unix milliseconds; local business day is explicit.
        day = datetime.fromtimestamp(int(row["showTime"]) / 1000, timezone.utc).astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat()
        surface = "前排" if position < 5 else "中排" if position < 10 else "后排"
        counts[(day, surface)][0] += 1
        counts[(day, surface)][1] += clicked
        surface_counts[surface][0] += 1
        surface_counts[surface][1] += clicked
    out = ROOT / "data/rec_daily.csv"
    with out.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["event_date", "surface", "impressions", "clicks"])
        writer.writerows((day, surface, *value) for (day, surface), value in sorted(counts.items()))
    record = {
        "dataset": "YiDian News public debug sample from torch-rechub",
        "source_url": f"https://github.com/datawhalechina/torch-rechub/blob/{COMMIT}/{PATH}",
        "download_url": SOURCE,
        "documentation_url": f"https://github.com/datawhalechina/torch-rechub/blob/{COMMIT}/examples/matching/README.md#yidian-news",
        "upstream_dataset_url": "https://aistudio.baidu.com/dataset/detail/389517",
        "commit": COMMIT,
        "raw_file": "data/raw/yidian_news_sampled.csv",
        "raw_sha256": hashlib.sha256(content).hexdigest(),
        "aggregate_file": "data/rec_daily.csv",
        "aggregate_sha256": hashlib.sha256(out.read_bytes()).hexdigest(),
        "acquired_at_utc": datetime.now(timezone.utc).isoformat(),
        "raw_rows": len(data), "aggregate_rows": len(counts),
        "impressions": len(data), "clicks": sum(v[1] for v in counts.values()),
        "date_min": min(k[0] for k in counts), "date_max": max(k[0] for k in counts),
        "surfaces": ["前排", "中排", "后排"],
        "surface_totals": {k: {"impressions": v[0], "clicks": v[1]} for k, v in surface_counts.items()},
        "timezone": "Asia/Shanghai",
        "transform": {
            "event_date": "showTime is interpreted as Unix epoch milliseconds, converted to Asia/Shanghai then date",
            "surface": "Project-defined demo grouping: showPos 0..4=前排, 5..9=中排, >=10=后排; these are derived groups, not named upstream business surfaces",
            "impressions": "COUNT(*) of sample rows; every row is one exposure record",
            "clicks": "SUM(click), where click in {0,1}",
            "ctr": "SUM(clicks)::numeric / NULLIF(SUM(impressions),0)",
            "deduplication": "None: preserve all public sample exposure rows; no exposure unique-key or production cleaning claim",
        },
        "notes": [
            "Public debug sample, not the full competition data or a representative production sample.",
            "Upstream README describes 1000-row debug data; the pinned CSV actually has 999 data rows plus header.",
            "Do not interpret sample CTR as causal effect of recommendation position or production CTR.",
            "User/device/demographic fields are retained only in the supplied raw file; the database imports only aggregate date, surface, impressions and clicks.",
        ],
    }
    metadata = ROOT / "data/source.json"
    if metadata.exists():
        original = json.loads(metadata.read_text(encoding="utf-8-sig"))
        if original.get("raw_sha256") == record["raw_sha256"]:
            # Rebuilding identical aggregates must not rewrite the acquisition
            # date or invalidate a reproducible data-snapshot identity.
            record["acquired_at_utc"] = original["acquired_at_utc"]
    metadata.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return record


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--download", action="store_true")
    args = parser.parse_args()
    print(json.dumps(prepare(args.download), ensure_ascii=False, indent=2))
