"""Benchmark authorized ranking without calling a generator or touching application data."""
import json
import statistics
import tempfile
from contextlib import closing, redirect_stdout
from pathlib import Path
from time import perf_counter_ns
from unittest.mock import patch
import sys

from qdrant_client import QdrantClient
from app import db
from app.access import Principal, retrieve_authorized
from scripts import ingest

MODEL = "sentence-transformers/all-MiniLM-L6-v2"
REVISION = "c9745ed1d9f207416be6d2e6f8de32d1f16199bf"


def score(rows):
    ranks = [r["rank"] for r in rows if r["answerable"]]
    if not ranks:
        raise ValueError("No labeled answerable questions")
    return {
        "answerable": len(ranks),
        "unanswerable": len(rows) - len(ranks),
        "unanswerable_with_hits": sum(not r["answerable"] and r["hits"] > 0 for r in rows),
        **{f"recall@{k}": round(sum(0 < rank <= k for rank in ranks) / len(ranks), 4)
           for k in (1, 3, 5, 10)},
        "mrr@10": round(sum(1 / rank for rank in ranks if rank) / len(ranks), 4),
    }


def abstention(rows, threshold):
    """Apply a top-score gate before generation, without changing retrieval."""
    def accepts(row):
        return row["top_score"] is not None and row["top_score"] >= threshold

    known = [r for r in rows if r["answerable"]]
    unknown = [r for r in rows if not r["answerable"]]
    return dict(threshold=threshold,
                false_refusals=sum(not accepts(r) for r in known),
                unanswerable_accepted=sum(accepts(r) for r in unknown),
                reference_at_1_retained=sum(accepts(r) and r["rank"] == 1 for r in known))


def benchmark(model):
    if not Path("data/seed_data.jsonl").is_file():
        raise ValueError("Run from the repository root")
    questions = [json.loads(line) for line in Path("eval/questions_v2.jsonl").read_text(
        encoding="utf-8").splitlines() if line.strip()]
    reader = Principal("apex", "benchmark", ("reader",))
    outsider = Principal("helix", "benchmark", ("reader",))
    rows, elapsed = [], []
    with tempfile.TemporaryDirectory() as tmp, patch.object(db, "DB_PATH", str(Path(tmp)/"audit.db")), \
            patch.object(ingest, "DATA_PATH", "data/seed_data.jsonl"), \
            patch.object(ingest, "COLLECTION_NAME", "bench"), closing(QdrantClient(":memory:")) as index:
        with redirect_stdout(sys.stderr):
            ingest.ingest(index, model)
        points, cursor = index.scroll("bench", limit=10000, with_payload=False)
        ids = {str(point.id) for point in points}
        if cursor is not None:
            raise ValueError("Corpus exceeds benchmark limit")
        for i, item in enumerate(questions, 1):
            expected = item["source_chunk_id"]
            known = expected != "unanswerable"
            if known and expected not in ids:
                raise ValueError(f"Unknown reference at question {i}")
            vector = model.encode(item["question"]).tolist()
            start = perf_counter_ns()
            results = retrieve_authorized(index, "bench", vector, 10, reader, f"reader-{i}")
            elapsed.append((perf_counter_ns() - start) / 1e6)
            if retrieve_authorized(index, "bench", vector, 10, outsider, f"other-{i}"):
                raise RuntimeError(f"Tenant isolation failed at question {i}")
            found = [str(hit.id) for hit in results]
            rows.append(dict(question=i, answerable=known, hits=len(found),
                             top_score=float(results[0].score) if found else None,
                             rank=found.index(expected)+1 if expected in found else 0))
    return dict(chunks=len(ids), isolation_checks=len(rows), metrics=score(rows),
                abstention=[abstention(rows, t) for t in (.3, .4, .5, .6, .7, .8)],
                median_authorized_search_ms=round(statistics.median(elapsed), 3), rows=rows)


if __name__ == "__main__":
    from sentence_transformers import SentenceTransformer
    model = SentenceTransformer(MODEL, revision=REVISION, device="cpu", trust_remote_code=False)
    report = dict(model=MODEL, revision=REVISION, **benchmark(model))
    print(json.dumps(report, indent=2))
