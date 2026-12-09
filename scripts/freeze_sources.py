"""Freeze official tutorial reference and local application/data fingerprints."""
import hashlib
import json
from pathlib import Path
from datetime import datetime, timezone
import urllib.request
import re

ROOT = Path(__file__).resolve().parents[1]


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "metrics-agent-reproduction"})
    with urllib.request.urlopen(req, timeout=60) as r: return r.read()


def main():
    vendor = ROOT / "vendor"
    vendor.mkdir(exist_ok=True)
    source = vendor / "sources.json"
    if not source.exists():
        try:
            commit = json.loads(fetch("https://api.github.com/repos/langchain-ai/docs/commits?path=src/oss/langgraph/sql-agent.mdx&per_page=1"))[0]["sha"]
        except Exception:
            page = fetch("https://github.com/langchain-ai/docs/blob/main/src/oss/langgraph/sql-agent.mdx").decode()
            match = re.search(r'"currentOid":"([0-9a-f]{40})"', page)
            if not match: raise RuntimeError("Cannot determine official source commit")
            commit = match.group(1)
        url = f"https://raw.githubusercontent.com/langchain-ai/docs/{commit}/src/oss/langgraph/sql-agent.mdx"
        data = fetch(url)
        (vendor / "sql-agent.mdx").write_bytes(data)
        source.write_text(json.dumps({"repo": "https://github.com/langchain-ai/docs", "commit": commit,
            "url": url, "sha256": hashlib.sha256(data).hexdigest(), "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "use": "Method reference only; application nodes independently implemented."}, indent=2), encoding="utf-8")
        (vendor / "LICENSE").write_bytes(fetch(f"https://raw.githubusercontent.com/langchain-ai/docs/{commit}/LICENSE"))
    paths = []
    for folder in ("app", "scripts", "tests", "data", "eval", "vendor"):
        paths.extend(p for p in (ROOT / folder).rglob("*") if p.is_file() and "__pycache__" not in p.parts and not p.name.startswith("results"))
    paths += [ROOT / "config.json", ROOT / "requirements.lock.txt"]
    result = {str(p.relative_to(ROOT)).replace("\\", "/"): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(paths)}
    (ROOT / "runs" / "source-manifest.json").write_text(json.dumps({"created_at": datetime.now(timezone.utc).isoformat(), "files": result}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Frozen {len(result)} files")


if __name__ == "__main__": main()
