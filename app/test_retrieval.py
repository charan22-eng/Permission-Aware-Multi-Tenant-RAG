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
