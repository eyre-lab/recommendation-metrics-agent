"""Build a real local Qdrant index from imported MIND metadata + frozen train."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from insight_agent.catalog import build_documents, DEFAULT_CATALOG, DEFAULT_TRAIN, DEFAULT_DOCUMENTS, sha256_file
from insight_agent.retrieval import build


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default=None)
    parser.add_argument("--catalog", type=Path, default=DEFAULT_CATALOG)
    parser.add_argument("--train", type=Path, default=DEFAULT_TRAIN)
    parser.add_argument("--documents", type=Path, default=DEFAULT_DOCUMENTS)
    parser.add_argument("--batch-size", type=int, default=16)
    args = parser.parse_args()
    docs = build_documents(args.catalog, args.train, args.documents)
    checks = [{"path": str(path.resolve()), "sha256": sha256_file(path)} for path in
              (args.catalog, args.catalog.with_name("source.json"), args.train) if path.is_file()]
    print(f"Embedding {len(docs)} knowledge documents; Qwen is not called.", flush=True)
    snapshot = build(args.config, documents=docs, documents_path=args.documents,
                     source_checks=checks, batch_size=args.batch_size)
    (ROOT / "runs").mkdir(exist_ok=True)
    (ROOT / "runs/vector-index-build.json").write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({key: snapshot[key] for key in ("snapshot", "collection", "document_count", "type_counts", "embedding", "dimensions", "train_families", "build_duration_ms")}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
