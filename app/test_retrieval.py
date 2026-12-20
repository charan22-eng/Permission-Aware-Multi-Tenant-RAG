import numpy as np
from app import db
from eval.retrieval import benchmark, score


def test_rank_cutoffs_and_misses():
    rows = [dict(answerable=True, rank=i, hits=10) for i in (1, 3, 5, 10, 0)]
    rows.append(dict(answerable=False, rank=0, hits=10))
    assert score(rows) == {"answerable": 5, "unanswerable": 1, "unanswerable_with_hits": 1,
                           "recall@1": .2, "recall@3": .4, "recall@5": .6,
                           "recall@10": .8, "mrr@10": .3267}


def test_benchmark_uses_temporary_stores(monkeypatch, tmp_path):
    class Constant:
        def encode(self, text):
            return np.ones(384)

    sentinel = tmp_path / "untouched.db"
    monkeypatch.setattr(db, "DB_PATH", str(sentinel))
    result = benchmark(Constant())
    assert not sentinel.exists()
    assert db.DB_PATH == str(sentinel)
    assert result["chunks"] == 60
    assert result["isolation_checks"] == len(result["rows"]) == 70
    assert result["metrics"]["unanswerable"] > 0


def test_published_ranks_reproduce_metrics():
    import json
    from pathlib import Path
    from eval.retrieval import REVISION

    report = json.loads(Path("eval/ranking.json").read_text(encoding="utf-8"))
    assert report["revision"] == REVISION
    assert [row["question"] for row in report["rows"]] == list(range(1, 71))
    assert score(report["rows"]) == report["metrics"]
    assert report["metrics"]["recall@5"] >= .96
    assert report["metrics"]["mrr@10"] >= .93


def test_threshold_equality_empty_results_and_wrong_reference():
    from eval.retrieval import abstention

    rows = [
        dict(answerable=True, top_score=.5, rank=1),
        dict(answerable=True, top_score=.6, rank=2),
        dict(answerable=True, top_score=None, rank=0),
        dict(answerable=False, top_score=.49, rank=0),
        dict(answerable=False, top_score=.7, rank=0),
    ]
    assert abstention(rows, .5) == dict(threshold=.5, false_refusals=1,
                                       unanswerable_accepted=1, reference_at_1_retained=1)


def test_published_gate_sweep():
    import json
    from pathlib import Path
    from eval.retrieval import abstention

    report = json.loads(Path("eval/ranking.json").read_text(encoding="utf-8"))
    assert report["abstention"] == [
        abstention(report["rows"], t) for t in (.3, .4, .5, .6, .7, .8)
    ]


def test_external_ranking_excludes_query_and_caps_at_ten():
    from eval.arguana import rank

    assert rank("self", "gold", ["self", "gold"]) == 1
    assert rank("absent", "gold", ["other"] * 10 + ["gold"]) == 0
    assert rank("self", "gold", ["other"] * 9 + ["self", "gold"]) == 10


def test_external_documents_survive_real_access_checks(monkeypatch, tmp_path):
    from contextlib import closing
    from qdrant_client import QdrantClient
    from eval.arguana import evaluate

    class Batch:
        def encode(self, texts):
            return np.ones((len(texts), 384))

    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "external.db"))
    docs = {str(i): {"title": "Sample", "text": str(i)} for i in range(11)}
    with closing(QdrantClient(":memory:")) as index:
        report = evaluate(Batch(), index, docs, {"0": docs["0"]}, {"0": "1"})
    assert report["metrics"]["recall@10"] == 1
    assert report["isolation_checks"] == 1


def test_external_ranks_reproduce_report_without_downloads():
    import json
    from pathlib import Path
    from eval.arguana import SHA256, REVISION

    data = json.loads(Path("eval/arguana-results.json").read_text(encoding="utf-8"))
    assert data["sha256"] == SHA256 and data["revision"] == REVISION
    assert len(data["ranks"]) == data["isolation_checks"] == 1406
    assert data["documents"] == 8674
    assert all(type(v) is int and 0 <= v <= 10 for v in data["ranks"].values())
    rows = [dict(answerable=True, rank=v) for v in data["ranks"].values()]
    assert score(rows) == data["metrics"]
