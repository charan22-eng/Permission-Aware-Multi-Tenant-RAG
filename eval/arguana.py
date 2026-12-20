"""External document-ranking test. No application data or generator required."""
import csv
import hashlib
import io
import json
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.request import urlopen

from qdrant_client import QdrantClient, models
from app import db
from app.access import Principal, retrieve_authorized
from eval.retrieval import MODEL, REVISION, score

URL = "https://public.ukp.informatik.tu-darmstadt.de/thakur/BEIR/datasets/arguana.zip"
SHA256 = "cfdf79adce27a401b3cd3ea267903134dbfab2c6afeb95d7fe5724a00bf7557b"


def load(blob):
    if hashlib.sha256(blob).hexdigest() != SHA256:
        raise ValueError("Unexpected ArguAna archive")
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        def records(name):
            with z.open("arguana/" + name + ".jsonl") as f:
                return {r["_id"]: r for r in map(json.loads, f)}

        docs, queries = records("corpus"), records("queries")
        with z.open("arguana/qrels/test.tsv") as f:
            labels = list(csv.DictReader(io.TextIOWrapper(f), delimiter="\t"))
        gold = {r["query-id"]: r["corpus-id"] for r in labels if int(r["score"]) > 0}
        if (len(docs), len(queries), len(labels), len(gold)) != (8674, 1406, 1406, 1406):
            raise ValueError("Unexpected test split")
        if any(q == d or q not in queries for q, d in gold.items()):
            raise ValueError("Invalid gold pair")
        return docs, queries, gold


def rank(query_id, reference, candidates):
    # The corpus also contains many of the query documents themselves.
    others = [d for d in candidates if d != query_id][:10]
    return others.index(reference) + 1 if reference in others else 0


def evaluate(model, index, docs, queries, gold):
    db.init_db()
    reader = Principal("debate", "benchmark", ("reader",))
    outsider = Principal("other", "benchmark", ("reader",))
    with db.get_db_connection() as conn:
        conn.executemany("INSERT INTO documents_acl "
                         "(document_id,tenant_id,classification,allowed_roles,allowed_users,acl_version) "
                         "VALUES (?,?,?,?,?,?)",
                         [(k, reader.tenant, "internal", '["reader"]', "[]", 1) for k in docs])
        conn.commit()
    index.create_collection("external", vectors_config=models.VectorParams(
        size=384, distance=models.Distance.COSINE))
    keys = list(docs)
    for start in range(0, len(keys), 128):
        batch = keys[start:start + 128]
        vectors = model.encode([(docs[k]["title"] + " " + docs[k]["text"]).strip() for k in batch])
        index.upsert("external", points=[
            models.PointStruct(id=start + i, vector=v.tolist(), payload={
                "document_id": k, "text": docs[k]["text"],
                "tenant_id": reader.tenant, "allowed_roles": ["reader"],
                "allowed_users": [], "acl_version": 1})
            for i, (k, v) in enumerate(zip(batch, vectors, strict=True))])
    vectors = model.encode([queries[q]["text"] for q in gold])
    rows = []
    for i, ((q, reference), v) in enumerate(zip(gold.items(), vectors, strict=True)):
        hits = retrieve_authorized(index, "external", v.tolist(), 11, reader, f"in-{i}")
        if retrieve_authorized(index, "external", v.tolist(), 11, outsider, f"out-{i}"):
            raise RuntimeError("Cross-tenant retrieval")
        ids = [h.payload["document_id"] for h in hits]
        if len(ids) != 11:
            raise RuntimeError("Incomplete result set")
        rows.append(dict(question=q, answerable=True, rank=rank(q, reference, ids)))
    return dict(dataset=URL, sha256=SHA256, model=MODEL, revision=REVISION,
                documents=len(docs), missing_references=sum(d not in docs for d in gold.values()),
                isolation_checks=len(rows), metrics=score(rows), rows=rows)


if __name__ == "__main__":
    from sentence_transformers import SentenceTransformer

    with urlopen(URL, timeout=90) as response:
        corpus = load(response.read(16 * 1024 * 1024))
    model = SentenceTransformer(MODEL, revision=REVISION, device="cpu", trust_remote_code=False)
    with tempfile.TemporaryDirectory() as tmp, patch.object(db, "DB_PATH", str(Path(tmp)/"acl.db")), \
            closing(QdrantClient(":memory:")) as index:
        print(json.dumps(evaluate(model, index, *corpus), indent=2))
