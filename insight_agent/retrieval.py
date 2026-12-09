"""Persistent Qdrant dense retrieval + BM25 + reciprocal-rank fusion.

Qdrant local mode permits one process per directory. Instances in one process
share one locked client; builders and other processes must close readers first.
"""
from __future__ import annotations

import atexit
from collections import Counter, OrderedDict
from datetime import datetime, timezone
import hashlib
from importlib.metadata import version
import json
import math
import os
from pathlib import Path
import re
import threading
import time
import uuid
from urllib.error import URLError
from urllib.request import Request, urlopen

from qdrant_client import QdrantClient, models
from rank_bm25 import BM25Okapi

from .catalog import ROOT, DEFAULT_DOCUMENTS, sha256_file

TYPES = frozenset({"metric", "schema", "example", "entity"})
_REGISTRY = {}
_REGISTRY_LOCK = threading.RLock()


class IndexUnavailable(RuntimeError):
    pass


class StaleIndex(IndexUnavailable):
    pass


def _settings(config=None):
    if config is None:
        path = ROOT / "config_v2.json"
        if not path.exists():
            path = ROOT / "config.json"
        config = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
    elif isinstance(config, (str, Path)):
        config = json.loads(Path(config).read_text(encoding="utf-8-sig"))
    merged = dict(config)
    if isinstance(config.get("retrieval"), dict):
        merged.update(config["retrieval"])
    return merged


def _store_path(config):
    path = Path(config.get("vector_store_path", config.get("vector_store", "data/vector_store")))
    return (path if path.is_absolute() else ROOT / path).resolve()


def tokenize(text):
    """Same lowercase Latin tokens and Chinese unigrams/bigrams on both sides."""
    result = re.findall(r"[a-z0-9]+(?:[_-][a-z0-9]+)*", text.lower())
    for run in re.findall(r"[\u3400-\u9fff]+", text):
        result.extend(run)
        result.extend(run[i:i + 2] for i in range(len(run) - 1))
    return result or ["__empty__"]


def reciprocal_rank_fusion(rankings, k=60):
    if k < 1:
        raise ValueError("RRF k must be positive")
    totals = {}
    for ranking in rankings:
        # A document contributes once per retrieval route.
        seen = set()
        for rank, doc_id in enumerate(ranking, 1):
            if doc_id in seen:
                continue
            seen.add(doc_id)
            totals[doc_id] = totals.get(doc_id, 0.0) + 1.0 / (k + rank)
    return sorted(totals.items(), key=lambda item: (-item[1], item[0]))


class OllamaEmbedding:
    def __init__(self, config=None):
        self.config = _settings(config)
        self.base_url = self.config.get("base_url", "http://127.0.0.1:11434").rstrip("/")
        self.model = self.config.get("embedding_model", "bge-m3:567m-fp16")
        self.timeout = self.config.get("embedding_timeout", 180)
        self.calls = 0
        self.records = []
        self._identity = None

    def _request(self, endpoint, payload=None):
        body = None if payload is None else json.dumps(payload).encode("utf-8")
        request = Request(self.base_url + endpoint, body, {"Content-Type": "application/json"})
        try:
            with urlopen(request, timeout=self.timeout) as response:
                return json.load(response)
        except (OSError, ValueError, URLError) as exc:
            raise IndexUnavailable("Local embedding service is unavailable") from exc

    def identity(self):
        if self._identity is None:
            tags = self._request("/api/tags").get("models", [])
            found = next((m for m in tags if m.get("name") == self.model or m.get("model") == self.model), None)
            if not found or not found.get("digest"):
                raise IndexUnavailable("Configured embedding model is not installed")
            self._identity = {"model": self.model, "digest": found["digest"], "provider": "ollama_local"}
        return dict(self._identity)

    def embed(self, texts):
        if not texts:
            return []
        started = time.perf_counter()
        response = self._request("/api/embed", {"model": self.model, "input": texts,
            "truncate": False, "keep_alive": "5m", "options": {"num_ctx": 8192}})
        vectors = response.get("embeddings")
        if not isinstance(vectors, list) or len(vectors) != len(texts):
            raise IndexUnavailable("Embedding count does not match input count")
        self.calls += 1
        self.records.append({"inputs": len(texts), "duration_ms": round((time.perf_counter() - started) * 1000, 3),
                             "prompt_eval_count": response.get("prompt_eval_count")})
        return vectors


def _validate_vectors(vectors, count, dimensions=None):
    if len(vectors) != count:
        raise ValueError("Wrong embedding count")
    dims = dimensions or (len(vectors[0]) if vectors else 0)
    if dims < 1:
        raise ValueError("Embedding dimensions must be positive")
    for vector in vectors:
        if len(vector) != dims or any(not math.isfinite(float(x)) for x in vector):
            raise ValueError("Invalid or inconsistent embedding vector")
        if sum(float(x) ** 2 for x in vector) <= 0:
            raise ValueError("A zero embedding cannot be indexed")
    return dims


def _validate_documents(documents):
    if not documents or len({d["id"] for d in documents}) != len(documents):
        raise ValueError("Knowledge documents must be nonempty with unique IDs")
    for doc in documents:
        if doc.get("type") not in TYPES or not all(isinstance(doc.get(k), str) and doc[k] for k in ("id", "text", "source")):
            raise ValueError("Invalid knowledge document")
        name = Path(doc["source"].split("#", 1)[0]).name.lower()
        if name in {"dev.json", "test.json", "dev.jsonl", "test.jsonl"}:
            raise ValueError("Held-out evaluation data cannot enter the index")
        if doc["type"] == "example":
            metadata = doc.get("metadata", {})
            if metadata.get("sample_set") != "train" or not str(metadata.get("family", "")).startswith("TRAIN_"):
                raise ValueError("SQL examples must belong to frozen TRAIN_ families")


def _atomic_json(path, value):
    temp = path.with_name(path.name + ".tmp-" + uuid.uuid4().hex)
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp, path)


def build(config=None, *, documents=None, documents_path=None, embedder=None, source_checks=None, batch_size=16):
    """Build a new versioned collection, publishing its manifest only when complete.

    Existing collections are retained; a failed embedding never publishes a new
    snapshot. Callers must close all Retriever instances before rebuilding.
    """
    settings = _settings(config)
    path = _store_path(settings)
    docs_path = Path(documents_path or DEFAULT_DOCUMENTS)
    if documents is None:
        documents = [json.loads(line) for line in docs_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    _validate_documents(documents)
    if not 1 <= batch_size <= 128:
        raise ValueError("batch_size must be in 1..128")
    serialized = "".join(json.dumps(d, ensure_ascii=False, sort_keys=True) + "\n" for d in documents)
    documents_hash = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
    embedder = embedder or OllamaEmbedding(settings)
    identity = embedder.identity()
    fingerprint = hashlib.sha256(json.dumps({"documents": documents_hash, "embedding": identity,
        "tokenizer": "latin-chinese-unigram-bigram-v1", "distance": "cosine"}, sort_keys=True).encode()).hexdigest()
    collection = "mind_knowledge_" + fingerprint[:16] + "_" + uuid.uuid4().hex[:8]
    key = str(path).casefold()
    started = time.perf_counter()
    with _REGISTRY_LOCK:
        if key in _REGISTRY:
            raise IndexUnavailable("Close all Retriever instances before rebuilding the local store")
        path.mkdir(parents=True, exist_ok=True)
        try:
            client = QdrantClient(path=str(path))
        except RuntimeError as exc:
            raise IndexUnavailable("Local Qdrant directory is already open in another process; close eval/server before build") from exc
        try:
            # Finish actual model work before touching the current manifest.
            vectors = []
            dimensions = None
            for offset in range(0, len(documents), batch_size):
                batch = embedder.embed([d["text"] for d in documents[offset:offset + batch_size]])
                dimensions = _validate_vectors(batch, min(batch_size, len(documents) - offset), dimensions)
                vectors.extend(batch)
            client.create_collection(collection, vectors_config=models.VectorParams(size=dimensions, distance=models.Distance.COSINE))
            for offset in range(0, len(documents), 64):
                points = [models.PointStruct(id=str(uuid.uuid5(uuid.NAMESPACE_URL, doc["id"])), vector=vector,
                    payload={"doc_id": doc["id"], "type": doc["type"], "text": doc["text"], "source": doc["source"],
                             "metadata": doc.get("metadata", {})})
                    for doc, vector in zip(documents[offset:offset + 64], vectors[offset:offset + 64])]
                client.upsert(collection, points=points, wait=True)
            if client.count(collection, exact=True).count != len(documents):
                raise IndexUnavailable("Qdrant point count failed verification")
            checks = list(source_checks or [])
            if docs_path.is_file() and not any(Path(c["path"]).resolve() == docs_path.resolve() for c in checks):
                checks.append({"path": str(docs_path.resolve()), "sha256": sha256_file(docs_path)})
            snapshot = {"schema_version": "qdrant_catalog_v1", "snapshot": fingerprint,
                "created_at_utc": datetime.now(timezone.utc).isoformat(), "collection": collection,
                "backend": "qdrant_local_persistent", "qdrant_client_version": version("qdrant-client"),
                "embedding": identity, "dimensions": dimensions, "distance": "cosine",
                "documents_file": "documents_" + fingerprint + ".jsonl",
                "documents_sha256": documents_hash, "document_count": len(documents),
                "type_counts": dict(Counter(d["type"] for d in documents)),
                "train_families": sorted({d.get("metadata", {}).get("family") for d in documents if d["type"] == "example"}),
                "source_checks": checks, "tokenizer": "latin-chinese-unigram-bigram-v1",
                "rrf_k": int(settings.get("rrf_k", 60)), "batch_size": batch_size,
                "embedding_calls": getattr(embedder, "calls", None),
                "embedding_records": getattr(embedder, "records", []),
                "build_duration_ms": round((time.perf_counter() - started) * 1000, 3),
                "evaluation_note": "Frozen train examples only; build statistics are not retrieval or model accuracy."}
            documents_file = path / snapshot["documents_file"]
            temp = path / (documents_file.name + ".tmp-" + uuid.uuid4().hex)
            temp.write_bytes(serialized.encode("utf-8"))
            os.replace(temp, documents_file)
            _atomic_json(path / "snapshot.json", snapshot)
            return snapshot
        finally:
            client.close()


class _SharedStore:
    def __init__(self, path):
        self.path = path
        self.lock = threading.RLock()
        manifest = path / "snapshot.json"
        if not manifest.is_file():
            raise IndexUnavailable("Vector index is missing; run scripts/build_vector_index.py first")
        self.manifest_hash = sha256_file(manifest)
        self.snapshot = json.loads(manifest.read_text(encoding="utf-8"))
        docs_path = path / self.snapshot["documents_file"]
        if sha256_file(docs_path) != self.snapshot["documents_sha256"]:
            raise StaleIndex("Stored knowledge documents do not match the snapshot")
        self.documents = [json.loads(line) for line in docs_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        _validate_documents(self.documents)
        self.by_id = {d["id"]: d for d in self.documents}
        self.bm25 = BM25Okapi([tokenize(d["text"]) for d in self.documents])
        self.refs = 0
        self.query_cache = OrderedDict()
        self.check_integrity()
        try:
            # Qdrant local uses SQLite internally; every operation is protected
            # by self.lock, satisfying its external thread-safety requirement.
            self.client = QdrantClient(path=str(path), force_disable_check_same_thread=True)
        except RuntimeError as exc:
            raise IndexUnavailable("Local Qdrant directory is open in another process; run eval and server sequentially") from exc
        try:
            if self.client.count(self.snapshot["collection"], exact=True).count != self.snapshot["document_count"]:
                raise StaleIndex("Qdrant collection point count differs from the snapshot")
        except Exception:
            self.client.close()
            raise

    def check_integrity(self):
        if sha256_file(self.path / "snapshot.json") != self.manifest_hash:
            raise StaleIndex("Index snapshot changed; close and reopen the Retriever")
        for source in self.snapshot.get("source_checks", []):
            path = Path(source["path"])
            if not path.is_file() or sha256_file(path) != source["sha256"]:
                raise StaleIndex("A knowledge source changed; rebuild the vector index")


class Retriever:
    def __init__(self, config=None, *, embedder=None):
        self.settings = _settings(config)
        self.path = _store_path(self.settings)
        self.key = str(self.path).casefold()
        self.embedder = embedder or OllamaEmbedding(self.settings)
        self.closed = False
        self.last_search = {}
        with _REGISTRY_LOCK:
            if self.key not in _REGISTRY:
                _REGISTRY[self.key] = _SharedStore(self.path)
            self._store = _REGISTRY[self.key]
            self._store.refs += 1

    @property
    def snapshot(self):
        return dict(self._store.snapshot)

    def search(self, question, top_k=6, mode="hybrid", types=None):
        if self.closed:
            raise IndexUnavailable("Retriever is closed")
        if not isinstance(question, str) or not question.strip() or len(question) > 6000:
            raise ValueError("Search query must contain 1..6000 characters")
        if not isinstance(top_k, int) or isinstance(top_k, bool) or not 1 <= top_k <= 30:
            raise ValueError("top_k must be in 1..30")
        if mode not in {"dense", "bm25", "hybrid"}:
            raise ValueError("Retrieval mode must be dense, bm25 or hybrid")
        wanted = TYPES if types is None else frozenset([types] if isinstance(types, str) else types)
        if not wanted.issubset(TYPES):
            raise ValueError("Unknown metadata type filter")
        if not wanted:
            return []
        started = time.perf_counter()
        store = self._store
        with store.lock:
            store.check_integrity()
            candidate_k = min(120, max(20, top_k * 4))
            dense, lexical = [], []
            dense_scores, lexical_scores = {}, {}
            embedding_cached = False
            if mode != "bm25":
                identity = self.embedder.identity()
                if identity != store.snapshot["embedding"]:
                    raise StaleIndex("Embedding model or digest differs from the index; rebuild first")
                cache_key = (identity["digest"], question)
                if cache_key in store.query_cache:
                    vector = store.query_cache[cache_key]
                    store.query_cache.move_to_end(cache_key)
                    embedding_cached = True
                else:
                    vector = self.embedder.embed([question])[0]
                    _validate_vectors([vector], 1, store.snapshot["dimensions"])
                    store.query_cache[cache_key] = vector
                    if len(store.query_cache) > 128:
                        store.query_cache.popitem(last=False)
                filtered = models.Filter(must=[models.FieldCondition(key="type", match=models.MatchAny(any=sorted(wanted)))])
                hits = store.client.query_points(store.snapshot["collection"], query=vector,
                    query_filter=filtered, limit=candidate_k, with_payload=True).points
                for hit in hits:
                    doc_id = hit.payload["doc_id"]
                    if doc_id not in store.by_id or store.by_id[doc_id]["type"] not in wanted:
                        raise StaleIndex("Qdrant payload does not match the knowledge snapshot")
                    dense.append(doc_id)
                    dense_scores[doc_id] = float(hit.score)
            if mode != "dense":
                scores = store.bm25.get_scores(tokenize(question))
                candidates = [(doc["id"], float(score)) for doc, score in zip(store.documents, scores)
                              if doc["type"] in wanted and score > 0]
                lexical = [doc_id for doc_id, score in sorted(candidates, key=lambda x: (-x[1], x[0]))[:candidate_k]]
                lexical_scores = dict(candidates)
            ranked = (reciprocal_rank_fusion([dense, lexical], store.snapshot["rrf_k"]) if mode == "hybrid"
                      else [(doc_id, dense_scores[doc_id]) for doc_id in dense] if mode == "dense"
                      else [(doc_id, lexical_scores[doc_id]) for doc_id in lexical])
            result = []
            for doc_id, score in ranked[:top_k]:
                doc = store.by_id[doc_id]
                result.append({"id": doc_id, "type": doc["type"], "text": doc["text"], "score": score,
                    "source": doc["source"], "title": doc.get("title", doc_id),
                    "dense_rank": dense.index(doc_id) + 1 if doc_id in dense else None,
                    "bm25_rank": lexical.index(doc_id) + 1 if doc_id in lexical else None})
            self.last_search = {"mode": mode, "types": sorted(wanted), "top_k": top_k,
                "candidate_k_per_route": candidate_k, "dense_candidates": len(dense), "bm25_candidates": len(lexical),
                "embedding_cached": embedding_cached, "snapshot": store.snapshot["snapshot"],
                "duration_ms": round((time.perf_counter() - started) * 1000, 3), "returned_ids": [d["id"] for d in result]}
            return result

    def close(self):
        with _REGISTRY_LOCK:
            if self.closed:
                return
            self.closed = True
            self._store.refs -= 1
            if self._store.refs == 0:
                with self._store.lock:
                    self._store.client.close()
                _REGISTRY.pop(self.key, None)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def _shutdown():
    with _REGISTRY_LOCK:
        for store in _REGISTRY.values():
            with store.lock:
                store.client.close()
        _REGISTRY.clear()


atexit.register(_shutdown)
