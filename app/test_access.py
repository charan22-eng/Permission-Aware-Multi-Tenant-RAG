"""Offline integration tests using real Qdrant filters and SQLite ACL lookups."""
import json
import os
import secrets
import sqlite3
import time
from unittest.mock import Mock

import jwt
import numpy as np
import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient, models

from app import db
from app.main import app


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "audit.db"))
    db.init_db()
    key = secrets.token_hex(32)
    monkeypatch.setenv("RAG_JWT_SECRET", key)
    monkeypatch.setenv("RAG_TENANTS", "apex,helix")
    monkeypatch.setenv("COLLECTION_NAME", "test")
    monkeypatch.delenv("EVAL_MODE", raising=False)
    index = QdrantClient(":memory:")
    index.create_collection("test", vectors_config=models.VectorParams(
        size=2, distance=models.Distance.COSINE))
    app.state.index = index
    app.state.encoder = Mock()
    app.state.encoder.encode.return_value = np.array([1., 0.])
    app.state.llm = Mock()
    generate = app.state.llm.chat.completions.create
    generate.return_value.choices = [Mock(message=Mock(content="Approved [1]"))]
    client = TestClient(app)

    def add(num, tenant="apex", roles=("reader",), users=(), version=1, missing=False):
        payload = dict(document_id=str(num), tenant_id=tenant, allowed_roles=list(roles),
                       allowed_users=list(users), acl_version=1, text=f"passage-{num}!")
        index.upsert("test", [models.PointStruct(id=num, vector=[1., 0.], payload=payload)])
        if not missing:
            with db.get_db_connection() as conn:
                conn.execute("INSERT INTO documents_acl VALUES (?,?,?,?,?,?)",
                             (str(num), tenant, "internal", json.dumps(roles), json.dumps(users), version))
                conn.commit()

    def query(body=None, signing=None, **overrides):
        now = int(time.time())
        claims = dict(tenant_id="apex", user_id="alex", roles=["reader"], iat=now, exp=now+300)
        claims.update(overrides)
        token = jwt.encode(claims, signing or key, algorithm="HS256")
        return client.post("/query", json=body or {"query": "sample"},
                           headers={"Authorization": f"Bearer {token}"})

    yield client, add, query, generate
    client.close()
    index.close()


def test_authentication_and_claims(api):
    client, add, query, generate = api
    assert client.post("/query", json={"query": "test"}).status_code == 401
    assert query(signing=secrets.token_hex(32)).status_code == 401
    assert query(exp=1).status_code == 401
    assert query(exp=int(time.time())+1200).status_code == 401
    assert query(tenant_id="unknown").status_code == 401
    assert query(roles="reader").status_code == 401
    assert query({"query": "sample", "tenant_id": "helix"}).status_code == 422
    assert query({"query": " "}).status_code == 422
    generate.assert_not_called()


def test_role_or_user_and_tenant_are_required(api):
    _, add, query, generate = api
    add(1)
    add(2, roles=(), users=("alex",))
    add(3, tenant="helix", users=("alex",))
    add(4, roles=("finance",))
    add(5, roles=())
    result = query().json()
    assert set(result["context_chunk_ids"]) == {"1", "2"}
    assert "eval_chunk_ids" not in result
    prompt = generate.call_args.kwargs["messages"][1]["content"]
    assert "passage-1!" in prompt and "passage-2!" in prompt
    assert all(f"passage-{i}!" not in prompt for i in [3, 4, 5])
    assert query(roles=["admin"], user_id="other").json()["context_chunk_ids"] == []
    assert query(tenant_id="helix").json()["context_chunk_ids"] == ["3"]
    with db.get_db_connection() as conn:
        assert conn.execute("SELECT sum(dropped_count) FROM retrieval_audit").fetchone()[0] == 0


def test_stale_missing_revoked_and_inconsistent_rows_fail_closed(api):
    _, add, query, generate = api
    add(1, version=2)
    add(2, missing=True)
    add(3)
    add(4)
    add(5)
    with db.get_db_connection() as conn:
        conn.execute("UPDATE documents_acl SET allowed_roles='[]' WHERE document_id='3'")
        conn.execute("UPDATE documents_acl SET tenant_id='helix' WHERE document_id='4'")
        conn.execute("UPDATE documents_acl SET allowed_roles='invalid' WHERE document_id='5'")
        conn.commit()
    assert query().json() == {"answer": "I don't know.", "context_chunk_ids": []}
    generate.assert_not_called()
    with db.get_db_connection() as conn:
        assert conn.execute("SELECT dropped_count FROM retrieval_audit").fetchone()[0] == 5
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM retrieval_audit")


def test_evaluation_never_bypasses_acl(api, monkeypatch):
    _, add, query, generate = api
    for i in range(7):
        add(i)
    add(10, tenant="helix")
    body = {"query": "sample", "k": 10}
    roles = ["admin", "reader"]
    assert query(body, roles=roles).status_code == 403
    monkeypatch.setenv("EVAL_MODE", "true")
    assert query(body).status_code == 403
    assert query(dict(body, k=11), roles=roles).status_code == 422
    result = query(body, roles=roles).json()
    assert set(result["eval_chunk_ids"]) == set(map(str, range(7)))
    assert len(result["context_chunk_ids"]) == 5
    assert "passage-10!" not in generate.call_args.kwargs["messages"][1]["content"]


def test_local_ingestion_and_service_startup(api, monkeypatch, tmp_path):
    import sys
    from types import SimpleNamespace
    from scripts import ingest

    encoder = Mock()
    encoder.encode.return_value = np.ones(384)
    monkeypatch.setitem(sys.modules, "sentence_transformers",
                        SimpleNamespace(SentenceTransformer=lambda _: encoder))
    path = str(tmp_path / "index")
    monkeypatch.setattr(ingest, "QDRANT_PATH", path)
    monkeypatch.setattr(ingest, "COLLECTION_NAME", "test")
    monkeypatch.setenv("QDRANT_PATH", path)
    monkeypatch.setenv("SQLITE_DB_PATH", db.DB_PATH)
    source = tmp_path / "fixture.jsonl"
    monkeypatch.setattr(ingest, "DATA_PATH", str(source))
    doc = dict(id="unique", tenant_id="helix", content="other tenant",
               classification="internal", allowed_roles=["reader"], allowed_users=[], acl_version=1)
    source.write_text(json.dumps(doc), encoding="utf-8")
    ingest.main()
    with TestClient(app) as client:
        now = int(time.time())
        token = jwt.encode(dict(tenant_id="apex", user_id="alex", roles=["reader"],
                                 iat=now, exp=now+300), os.environ["RAG_JWT_SECRET"],
                           algorithm="HS256")
        response = client.post("/query", json={"query": "sample"},
                               headers={"Authorization": f"Bearer {token}"})
        assert response.json()["context_chunk_ids"] == []
    source.write_text(json.dumps(dict(doc, tenant_id="apex", acl_version=2)), encoding="utf-8")
    with pytest.raises(ValueError, match="globally unique"):
        ingest.main()


def test_seed_ids_match_evaluation_file(api, monkeypatch):
    from pathlib import Path
    from scripts import ingest

    monkeypatch.setattr(ingest, "DATA_PATH", "data/seed_data.jsonl")
    monkeypatch.setattr(ingest, "COLLECTION_NAME", "seed")
    encoder = Mock()
    encoder.encode.return_value = np.ones(384)
    index = QdrantClient(":memory:")
    try:
        ingest.ingest(index, encoder)
        points, _ = index.scroll("seed", limit=500)
        ids = {p.id for p in points}
        assert ids and all(p.payload["allowed_roles"] == ["reader"] for p in points)
        lines = Path("eval/questions_v2.jsonl").read_text(encoding="utf-8").splitlines()
        expected = {json.loads(line)["source_chunk_id"] for line in lines if line.strip()}
        assert expected - {"unanswerable"} <= ids
    finally:
        index.close()


def test_missing_signing_key_prevents_startup(monkeypatch):
    monkeypatch.delenv("RAG_JWT_SECRET", raising=False)
    with pytest.raises(RuntimeError, match="RAG_JWT_SECRET"):
        with TestClient(app):
            pass


def test_isolation_matrix(api, monkeypatch):
    """Keep similarity identical, so only grants and live ACLs affect the answer."""
    import re
    from itertools import product

    tenants = ("apex", "northwind", "helix")
    monkeypatch.setenv("RAG_TENANTS", ",".join(tenants))
    _, add, query, generate = api
    for i, tenant in enumerate(tenants):
        base = 10 * i
        add(base + 1, tenant, roles=("reader",))
        add(base + 2, tenant, roles=("finance",))
        add(base + 3, tenant, roles=(), users=("alex",))
        add(base + 4, tenant, roles=("reader",), version=2)
        add(base + 5, tenant, roles=("admin",), missing=True)

    counts = dict(requests=0, expected_empty=0, correct_abstentions=0,
                  false_refusals=0, unauthorized_ids=0, unauthorized_passages=0)
    # The expected list is a fixed test oracle, independent of the production ACL functions.
    cases = [((), ()), (("admin",), ()), (("reader",), (1,)),
             (("finance",), (2,)), (("reader", "finance"), (1, 2)),
             (("admin", "reader"), (1,))]
    for i, user, (roles, allowed) in product(range(3), ("alex", "sam"), cases):
        generate.reset_mock()
        expected = {str(i * 10 + j) for j in allowed}
        if user == "alex":
            expected.add(str(i * 10 + 3))
        response = query(tenant_id=tenants[i], user_id=user, roles=list(roles))
        assert response.status_code == 200
        body = response.json()
        ids = set(body["context_chunk_ids"])
        prompt = generate.call_args.kwargs["messages"][1]["content"] if generate.called else ""
        sent = set(re.findall(r"passage-(\d+)!", prompt))
        counts["requests"] += 1
        counts["unauthorized_ids"] += len(ids - expected)
        counts["unauthorized_passages"] += len(sent - expected)
        if not expected:
            counts["expected_empty"] += 1
            counts["correct_abstentions"] += int(body["answer"] == "I don't know." and not generate.called)
        else:
            counts["false_refusals"] += int(not generate.called)
        assert ids == sent == expected, (tenants[i], user, roles)
    print(json.dumps(counts, sort_keys=True))
    assert counts["correct_abstentions"] == counts["expected_empty"] == 6
    assert counts["false_refusals"] == 0
