# Permission-aware multi-tenant RAG

A local FastAPI service searches only the passages a signed-in caller is allowed to read. The query body contains the question. A signed, short-lived token supplies the tenant, user and roles.

[![Retrieval access checks](https://github.com/charan22-eng/Permission-Aware-Multi-Tenant-RAG/actions/workflows/access.yml/badge.svg)](https://github.com/charan22-eng/Permission-Aware-Multi-Tenant-RAG/actions/workflows/access.yml)

## Isolation results

The [access matrix](app/test_access.py) exercises **36 signed requests** across three tenants, two user identities and six role combinations. Fifteen synthetic passages share identical embeddings, including stale and missing ACLs. The test checks both the response IDs and the text sent to a simulated generator.

| Check | Result |
| --- | ---: |
| Requests with the expected authorized passage set | 30/30 |
| Empty permissions correctly handled without a model call | 6/6 |
| Unauthorized passages sent to the generator | 0 |
| Unauthorized IDs returned to the client | 0 |

This measures access control on the synthetic fixture. It does not measure semantic relevance, generated answer quality or behavior on production data.

## How retrieval works

1. [Authentication](app/access.py) checks an HS256 token, the tenant allowlist and a maximum lifetime of 15 minutes. The service refuses to start without a signing key of at least 32 bytes.
2. Qdrant filters by tenant **and** an explicit role or user grant before ranking. No role has a blanket bypass. Even a public document needs a grant.
3. SQLite supplies the authoritative ACL. Missing documents, mismatched tenants, stale versions and revoked grants are excluded before [prompt construction](app/main.py). An empty result returns “I don't know.” without calling the generator.
4. At most five approved passages go to Llama 3.1. The response lists their IDs. An append-only SQLite retrieval log records caller IDs, authorized candidate IDs and the number dropped. It excludes the question and answer. The database owner remains trusted.

## Reproduce the access checks

Use Python 3.11 in a fresh virtual environment. The [tests](app/test_access.py) use real embedded Qdrant and temporary SQLite databases with simulated embeddings and generation. They need no model weights or network services after installation.

~~~sh
python -m pip install -r requirements-test.txt
python -m pytest app/test_access.py -q -s
~~~

The suite checks invalid identities, tenant separation, role and user grants, revocation, missing and malformed ACLs, audit integrity, evaluation permissions, ingestion and startup.

## Local demo

Install [the full dependencies](requirements.txt) and start Ollama on port 11434. Run these commands in Bash from the repository root. Keep the signing key local. Use a fresh demo directory for the index and database if you have existing data.

~~~sh
python -m pip install -r requirements.txt
ollama pull llama3.1
export RAG_JWT_SECRET="$(python -c 'import secrets; print(secrets.token_hex(32))')"
export QDRANT_PATH=qdrant_storage/demo
export SQLITE_DB_PATH=demo.sqlite
python scripts/ingest.py
export TOKEN="$(python -m app.dev_token apex alex reader)"
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 &
SERVER_PID=$!
~~~

Once the server starts, use the same shell to query the bundled synthetic corpus.

~~~sh
curl -sS http://127.0.0.1:8000/query -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"query":"Who founded the company in 2010?"}'
~~~

Try a token from `python -m app.dev_token helix alex reader` with the same question. The bundled documents belong to Apex, so the Helix caller should receive no passages. Stop the server with `kill "$SERVER_PID"` before re-ingestion. The embedded index supports a single process.

## Run with Docker Compose

Start Ollama on the host and export the same random signing key as in the local demo. The container uses an embedded index and SQLite in a dedicated named volume. Stop any local process already listening on port 8000. The host Ollama endpoint must be reachable from Docker.

~~~sh
docker compose run --rm api python scripts/ingest.py
docker compose up -d api
export TOKEN="$(docker compose exec -T api python -m app.dev_token apex alex reader)"
~~~

Use the same curl command as above. Stop the API before ingesting again. This configuration uses separate storage from older Compose and local runs. Existing data stays in place.

## Migration and document permissions

Anonymous requests now receive HTTP 401. The bundled [seed file](data/seed_data.jsonl) uses the Apex reader grant at ACL version 2. Re-ingest before querying. Only the original version 1 empty seed grants are automatically migrated. For custom JSONL set `RAG_DATA_PATH` to your file. Each record needs a globally unique document ID, an explicit tenant and grant lists.

~~~json
{"id":"helix-guide","content":"Synthetic example","tenant_id":"helix","classification":"internal","allowed_roles":["reader"],"allowed_users":[],"acl_version":1}
~~~

Use lower-case identifiers. Increase the ACL version when changing grants or replacing content. An omitted row in an incremental ingest does not revoke access. Revoke with empty grants and a higher version. Back up both stores before changes. Updates across SQLite and Qdrant are not atomic. A version mismatch blocks retrieval until both stores agree.

## Authorized retrieval benchmark

[Per-question ranks](eval/ranking.json) · [Benchmark code](eval/retrieval.py) · [Measured run](https://github.com/charan22-eng/Permission-Aware-Multi-Tenant-RAG/actions/runs/50345474524)

MiniLM ranked the reference first for **55 of 60** answerable questions. With the service's five-passage context limit, 58 references reached the candidate context. Questions 1 and 3 ranked seventh and eighth respectively (one-based numbering).

| Recall@1 | Recall@3 | Recall@5 | Recall@10 | MRR@10 |
| ---: | ---: | ---: | ---: | ---: |
| 91.67% | 91.67% | 96.67% | 100% | 0.9328 |

Each answerable question has one labeled passage. Recall counts references in the first k results. Mean reciprocal rank averages 1/rank with zero for misses outside ten. All ten unanswerable questions still returned candidates and are excluded from these ranking metrics. A high similarity rank alone cannot justify answering.

The runner ingests 60 synthetic passages into in-memory Qdrant with a temporary SQLite ACL and audit log. It invokes the same authorized search function used by the API. A second tenant received zero passages across 70 negative controls. Median authorized search took 3.417 ms in this CPU run, including the audit write and excluding encoding, authentication, HTTP and generation. No language model generates answers in this benchmark.

From the repository root with Python 3.11, run the following in a fresh environment. Initial setup downloads the pinned MiniLM model. The workflow also supports a manual rerun with a JSON artifact.

~~~sh
python -m pip install -r requirements-test.txt sentence-transformers
python -m eval.retrieval > ranking.json
python -m pytest app/test_access.py app/test_retrieval.py -q
~~~

## External test on counterargument retrieval

On [BEIR ArguAna](https://github.com/beir-cellar/beir), MiniLM put the labeled counterargument in the first five results for **881 of 1,406 queries**. The same queries returned zero documents for a reader from a different tenant across 1,406 checks.

| Documents | Recall@1 | Recall@5 | Recall@10 | MRR@10 |
| ---: | ---: | ---: | ---: | ---: |
| 8,674 | 26.17% | 62.66% | 79.09% | 0.4137 |

This test asks for a counterargument. Two passages can discuss the same topic and still take the same side. The synthetic question set above tests a different task with a much smaller candidate pool. Keep the results separate.

- The [runner](eval/arguana.py) verifies the archive checksum, embeds the title and body as one input per document using the pinned model and its default truncation, then applies the service’s Qdrant and SQLite access checks. The access grants are synthetic. This bypasses the application's chunker and generator.
- It requests 11 results, removes the query document by ID if present and scores the first 10 remaining candidates. Rank zero means no top-ten match. The 5 labels with missing corpus documents remain in the denominator as misses.
- All labels are positive. The test cannot establish abstention quality, citation faithfulness or field accuracy.

After installing the ranking dependencies, run `python -m eval.arguana > external.json` or dispatch **Retrieval access checks** manually. The [recorded CI run](https://github.com/charan22-eng/Permission-Aware-Multi-Tenant-RAG/actions/runs/50680997199) produces the full JSON. The [compact record](eval/arguana-results.json) keeps query IDs and ranks for offline verification. It contains no document text.

## Evaluation and limitations

The [version 2 questions](eval/questions_v2.jsonl) use deterministic passage IDs. The test suite checks every answerable reference against the bundled corpus. The [evaluation client](eval/run_eval.py) requires the server to start with `EVAL_MODE=true` and a fresh `RAG_EVAL_TOKEN` issued to an Apex user with both `reader` and `admin` roles. Only that mode allows custom k up to 10 and returns authorized evaluation IDs. Use a trusted local API endpoint. The [historical verification report](docs/VERIFICATION_STATUS.md) describes a separate, incomplete benchmark.

This prototype trusts the local token issuer, vector store and SQLite owner. Use synthetic data. Signing keys belong on the server. The local token utility is for development only. Access tests do not establish answer accuracy or verify that generated citations support the answer.

- Q0 and Q2 dense-only misses (Q0 improves when the company name is removed, Q2 does not)
- Numeric checks require the reference numbers missing from the question and reject new numbers. The checks do not infer equivalent units.
- judge prompt was tuned on a small set
- the corpus is one-fact-per-chunk so the eval is a regression detector, not proof of quality
- spelled-out numbers are invisible to the numeric check

## When should retrieval abstain?

The ranking job also simulates a pre-generation gate. For each cosine threshold from 0.3 through 0.8, it accepts a query only if the best authorized passage reaches that score. Empty results always abstain. Inspect the `abstention` array in the workflow artifact.

Compare false refusals among 60 answerable questions with accepted requests among 10 unanswerable questions. The retained rank-one count checks how often the first candidate still points to the labeled reference. This measures retrieval behavior only. It cannot establish whether a generated answer would be supported. Validate the operating threshold on independent data before using it in an application.

[Recorded CPU run](https://github.com/charan22-eng/Permission-Aware-Multi-Tenant-RAG/actions/runs/50678835553) · [Per-question scores](eval/ranking.json)

| Minimum cosine | Answerable rejected / 60 | Unanswerable accepted / 10 | Correct first passages retained / 55 |
| ---: | ---: | ---: | ---: |
| 0.30 | 0 | 9 | 55 |
| 0.40 | 0 | 7 | 55 |
| 0.50 | 0 | 4 | 55 |
| 0.60 | 2 | 2 | 54 |
| 0.70 | 14 | 1 | 45 |
| 0.80 | 32 | 1 | 28 |

Raising the cutoff from 0.50 to 0.60 blocked two more unanswerable queries and also rejected two answerable ones. At 0.80 one unanswerable query still passed, while 32 answerable questions were rejected. The application’s access checks remain independent of these experimental cutoffs.
