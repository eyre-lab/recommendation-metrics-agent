"""Real local Qdrant persistence tests with explicitly fake embeddings.

These establish implementation behavior and leakage guards, not BGE quality.
"""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path

import pytest

from insight_agent.catalog import build_documents, get_catalog, load_training_examples, sha256_file
from insight_agent.retrieval import Retriever, IndexUnavailable, StaleIndex, build, reciprocal_rank_fusion, tokenize


class FakeEmbedding:
    def __init__(self, digest="fixture-digest"):
        self.digest = digest
        self.calls = 0

    def identity(self):
        return {"provider": "fixed_test_fixture", "model": "test-semantic-counts", "digest": self.digest}

    def embed(self, texts):
        self.calls += 1
        groups = [("ctr", "点击率"), ("sports", "体育"), ("finance", "财经"), ("date", "日期")]
        return [[1.0 + sum(text.lower().count(word) for word in group) * 5 for group in groups] for text in texts]


@pytest.fixture
def documents():
    return [
        {"id": "metric:ctr", "type": "metric", "text": "CTR 点击率 SUM(clicks) / NULLIF(SUM(impressions),0)", "source": "catalog.json"},
        {"id": "entity:sports", "type": "entity", "text": "体育 sports category sports", "source": "catalog.json"},
        {"id": "entity:finance", "type": "entity", "text": "财经 finance category finance", "source": "catalog.json"},
        {"id": "schema:date", "type": "schema", "text": "日期 date event_date source_logged", "source": "catalog.json"},
        {"id": "example:1", "type": "example", "text": "训练示例 点击率 CTR finance 财经",
         "source": "train.json#1", "metadata": {"sample_set": "train", "family": "TRAIN_total_ctr"}},
    ]


@pytest.fixture
def index(tmp_path, documents):
    source = tmp_path / "source.json"
    source.write_text('{"snapshot":"one"}', encoding="utf-8")
    settings = {"vector_store_path": str(tmp_path / "vector_store")}
    manifest = build(settings, documents=documents, embedder=FakeEmbedding(),
                     source_checks=[{"path": str(source), "sha256": sha256_file(source)}], batch_size=2)
    return settings, manifest, source


def test_real_qdrant_persistence_hybrid_and_types(index):
    settings, manifest, _ = index
    assert manifest["backend"] == "qdrant_local_persistent"
    assert manifest["document_count"] == 5 and manifest["dimensions"] == 4
    assert (Path(settings["vector_store_path"]) / "meta.json").is_file()
    with Retriever(settings, embedder=FakeEmbedding()) as searcher:
        assert searcher.search("点击率 CTR", 1)[0]["id"] == "metric:ctr"
        entities = searcher.search("体育 sports", 3, types=["entity"])
        assert entities[0]["id"] == "entity:sports"
        assert all(doc["type"] == "entity" for doc in entities)
        assert searcher.last_search["dense_candidates"] == 2
        assert searcher.last_search["bm25_candidates"] == 1
        assert searcher.search("日期", mode="bm25")[0]["id"] == "schema:date"
    # A new Qdrant client reads the exact persisted collection after close.
    with Retriever(settings, embedder=FakeEmbedding()) as reopened:
        assert reopened.snapshot["snapshot"] == manifest["snapshot"]
        assert reopened.search("财经 finance", mode="dense")[0]["id"] == "entity:finance"


def test_singleton_workers_query_cache_and_reference_count(index):
    settings, _, _ = index
    first_model, second_model = FakeEmbedding(), FakeEmbedding()
    first = Retriever(settings, embedder=first_model)
    second = Retriever(settings, embedder=second_model)
    try:
        assert first._store is second._store
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: second.search("体育 sports", 2), range(8)))
        assert all(result[0]["id"] == "entity:sports" for result in results)
        assert second_model.calls == 1
        first.close()
        assert second.search("CTR", 1)[0]["id"] == "metric:ctr"
    finally:
        first.close()
        second.close()
    with pytest.raises(IndexUnavailable, match="closed"):
        second.search("CTR")


def test_source_changes_and_embedding_digest_are_rejected(index):
    settings, _, source = index
    with Retriever(settings, embedder=FakeEmbedding("different")) as searcher:
        with pytest.raises(StaleIndex, match="digest"):
            searcher.search("CTR")
        # BM25 has no embedding call but still validates source provenance.
        assert searcher.search("CTR", mode="bm25")
        source.write_text('{"snapshot":"two"}', encoding="utf-8")
        with pytest.raises(StaleIndex, match="source changed"):
            searcher.search("CTR", mode="bm25")


def test_tampered_stored_documents_rejected_on_reopen(index):
    settings, manifest, _ = index
    docs = Path(settings["vector_store_path"]) / manifest["documents_file"]
    docs.write_text(docs.read_text(encoding="utf-8").replace("点击率", "每日平均点击率"), encoding="utf-8")
    with pytest.raises(StaleIndex, match="documents"):
        Retriever(settings, embedder=FakeEmbedding())


def test_reader_prevents_build_and_close_releases_store(index, documents):
    settings, _, _ = index
    with Retriever(settings, embedder=FakeEmbedding()):
        with pytest.raises(IndexUnavailable, match="Close all"):
            build(settings, documents=documents, embedder=FakeEmbedding())
    assert build(settings, documents=documents, embedder=FakeEmbedding())["document_count"] == 5


def test_leakage_guard_rejects_held_out_family_and_source(tmp_path, documents):
    settings = {"vector_store_path": str(tmp_path / "store")}
    documents[-1]["metadata"]["family"] = "TEST_total_ctr"
    with pytest.raises(ValueError, match="TRAIN_"):
        build(settings, documents=documents, embedder=FakeEmbedding())
    documents[-1]["metadata"]["family"] = "TRAIN_total_ctr"
    documents[-1]["source"] = "eval/v2/dev.json#hidden"
    with pytest.raises(ValueError, match="Held-out"):
        build(settings, documents=documents, embedder=FakeEmbedding())


def test_bad_vectors_never_publish_new_snapshot(tmp_path, documents):
    class Broken(FakeEmbedding):
        def embed(self, texts):
            return [[float("nan"), 1.0] for _ in texts]
    settings = {"vector_store_path": str(tmp_path / "store")}
    with pytest.raises(ValueError, match="embedding"):
        build(settings, documents=documents, embedder=Broken())
    assert not (tmp_path / "store/snapshot.json").exists()


def test_catalog_aliases_dates_and_train_only_jsonl(tmp_path):
    catalog_file = tmp_path / "catalog.json"
    catalog_file.write_text(json.dumps({"date_min": "2019-11-09", "date_max": "2019-11-15",
        "categories": ["sports", "finance"], "subcategories": ["basketball_nba", "markets"],
        "category_subcategories": {"sports": ["basketball_nba"], "finance": ["markets"]}}), encoding="utf-8")
    train_file = tmp_path / "train.json"
    train = [{"id": "train1", "family": "TRAIN_ctr", "split": "train", "question": "看体育点击率",
              "gold_plan": {"metrics": ["ctr"]}, "gold_sql": "SELECT 1"}]
    train_file.write_text(json.dumps(train), encoding="utf-8")
    catalog = get_catalog(catalog_file)
    assert catalog["category_aliases"]["体育"] == "sports"
    assert catalog["subcategory_aliases"]["nba"] == "basketball_nba"
    assert catalog["timezone"] == "source_logged" and catalog["ready"]
    target = tmp_path / "knowledge/catalog.jsonl"
    docs = build_documents(catalog_file, train_file, target, min_examples=1)
    assert sum(d["type"] == "example" for d in docs) == 1
    assert all(d["metadata"]["sample_set"] == "train" for d in docs if d["type"] == "example")
    assert any("source_logged" in d["text"] for d in docs)
    train[0]["split"] = "dev"
    train_file.write_text(json.dumps(train), encoding="utf-8")
    with pytest.raises(ValueError, match="TRAIN_"):
        load_training_examples(train_file)


def test_missing_catalog_has_no_invented_dates_or_entities(tmp_path):
    catalog = get_catalog(tmp_path / "absent.json")
    assert not catalog["ready"] and catalog["date_min"] is None and catalog["categories"] == []


def test_rrf_and_shared_tokenization():
    ranked = reciprocal_rank_fusion([["a", "b"], ["b", "c"]], k=60)
    assert ranked[0][0] == "b"
    assert ranked[0][1] == pytest.approx(1 / 62 + 1 / 61)
    assert {"ctr", "体育", "点击", "率"}.issubset(set(tokenize("CTR 体育点击率")))
