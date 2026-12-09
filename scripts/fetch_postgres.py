"""Fetch only PostgreSQL runtime ZIP entries from the official EDB archive.

HTTP range requests avoid downloading pgAdmin, documentation, and debugging files.
Every extracted file is validated against the ZIP CRC32. No system installation.
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import json
import struct
import time
import urllib.request
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
URL = "https://get.enterprisedb.com/postgresql/postgresql-17.7-1-windows-x64-binaries.zip"


def fetch(start: int, end: int) -> bytes:
    for attempt in range(4):
        try:
            req = urllib.request.Request(URL, headers={"Range": f"bytes={start}-{end}"})
            with urllib.request.urlopen(req, timeout=60) as response:
                if response.status != 206:
                    raise RuntimeError("Server did not honor HTTP Range")
                content = response.read()
                if len(content) != end - start + 1:
                    raise RuntimeError("Incomplete HTTP Range response")
                return content
        except Exception:
            if attempt == 3:
                raise
            time.sleep(attempt + 1)


def main():
    with urllib.request.urlopen(urllib.request.Request(URL, method="HEAD"), timeout=30) as r:
        size = int(r.headers["Content-Length"])
    tail = fetch(size - 65536, size - 1)
    eocd = tail.rfind(b"PK\x05\x06")
    _, _, _, _, count, cd_size, cd_offset, _ = struct.unpack("<4s4H2LH", tail[eocd:eocd + 22])
    cached = ROOT / ".runtime/pg_zip_cd.bin"
    cd = cached.read_bytes() if cached.exists() else fetch(cd_offset, cd_offset + cd_size - 1)
    position = 0
    entries = []
    while position < len(cd):
        h = struct.unpack("<4s6H3L5H2L", cd[position:position+46])
        if h[0] != b"PK\x01\x02":
            raise RuntimeError("Invalid central directory")
        name = cd[position+46:position+46+h[10]].decode("utf-8")
        position += 46 + h[10] + h[11] + h[12]
        if name.endswith("/"):
            continue
        keep = (name.startswith("pgsql/bin/") or name.startswith("pgsql/share/")
                or (name.startswith("pgsql/lib/") and name.endswith(".dll")))
        if not keep:
            continue
        if "/../" in name or name.startswith("/"):
            raise RuntimeError("Unsafe archive entry")
        entries.append({"name": name, "method": h[4], "crc": h[7], "compressed": h[8],
                        "size": h[9], "offset": h[-1]})
    print(f"Selected {len(entries)} of {count} files; compressed {sum(x['compressed'] for x in entries):,} bytes", flush=True)

    def cached_entry(entry):
        out = ROOT / ".runtime" / entry["name"]
        if out.exists() and out.stat().st_size == entry["size"]:
            raw = out.read_bytes()
            if zlib.crc32(raw) == entry["crc"]:
                return {"path": entry["name"], "sha256": hashlib.sha256(raw).hexdigest()}
        return None

    manifest, pending = [], []
    for entry in entries:
        existing = cached_entry(entry)
        if existing:
            manifest.append(existing)
        else:
            pending.append(entry)
    groups = []
    for entry in sorted(pending, key=lambda x: x["offset"]):
        end = entry["offset"] + entry["compressed"] + 30 + len(entry["name"].encode()) + 512
        if groups and entry["offset"] - groups[-1]["end"] < 65536 and end - groups[-1]["start"] < 4_000_000:
            groups[-1]["entries"].append(entry)
            groups[-1]["end"] = end
        else:
            groups.append({"start": entry["offset"], "end": end, "entries": [entry]})
    print(f"Cached {len(manifest)} files; fetching {len(groups)} merged ranges", flush=True)

    def one(group):
        block = fetch(group["start"], group["end"])
        results = []
        for entry in group["entries"]:
            local = entry["offset"] - group["start"]
            fields = struct.unpack("<4s5H3L2H", block[local:local+30])
            start = local + 30 + fields[-2] + fields[-1]
            data = block[start:start+entry["compressed"]]
            raw = zlib.decompress(data, -15) if entry["method"] == 8 else data
            if len(raw) != entry["size"] or zlib.crc32(raw) != entry["crc"]:
                raise RuntimeError(f"ZIP integrity check failed: {entry['name']}")
            out = ROOT / ".runtime" / entry["name"]
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(raw)
            results.append({"path": entry["name"], "sha256": hashlib.sha256(raw).hexdigest()})
        print(f"Extracted {len(results)} files", flush=True)
        return results

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        for result in pool.map(one, groups):
            manifest.extend(result)
    record = {"url": URL, "version": "17.7", "archive_size": size,
              "integrity": "ZIP CRC32 per file plus recorded SHA256 (not an independent signature)",
              "files": manifest}
    (ROOT / ".runtime/postgres-binaries.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
    print("PostgreSQL runtime ready.", flush=True)


if __name__ == "__main__":
    main()
