# Permission-Aware Multi-Tenant RAG

This project investigates how to evaluate answers from a document search system before adding tenant permissions. The current [FastAPI service](app/main.py) implements a **single-corpus baseline**. It accepts a question and a result count. Tenant identity and permission filters are still planned. Use synthetic documents only.

## How a question moves through the system

1. [Ingestion](scripts/ingest.py) splits the seed documents, encodes passages with MiniLM and saves 384-dimensional vectors in local Qdrant storage.
2. `POST /query` retrieves up to ten passages by cosine similarity. At most five go to the model.
3. Ollama runs Llama 3.1 with instructions to cite a passage or abstain. The response separates the IDs provided to the model from those retrieved for evaluation.
4. [SQLite](app/db.py) records the question, retrieved IDs, answer, model and latency. Inspect these records to distinguish retrieval misses from unsupported answers.

## Run the baseline locally

Use a fresh Python 3.11 environment from the repository root. Start Ollama locally on port 11434. The initial setup downloads model weights. The ingestion script imports a text splitter separately from the requirements file.

```sh
python -m pip install -r requirements.txt langchain-text-splitters
ollama pull llama3.1
python scripts/ingest.py
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Wait for ingestion to finish before starting the API. Both processes open the same embedded Qdrant directory. Open [the API docs](http://localhost:8000/docs), check `GET /health`, then try this request in `POST /query`.

```json
{"query": "Who founded the company in 2010?", "k": 8}
```

Compare the answer and its citation with the first record in [the synthetic corpus](data/seed_data.jsonl). Check whether that passage appears in the retrieval results and in the smaller context sent to the model.

## Evaluation status

The [recorded verification run](docs/VERIFICATION_STATUS.md) stopped at the first infrastructure check. It does not establish end-to-end correctness. The [evaluation script](eval/run_eval.py) and [design notes](docs/PHASE1_DESIGN.md) provide context for further work.

## Known limitations
- Q0 and Q2 dense-only misses (Q0 improves when the company name is removed, Q2 does not)
- numeric veto is one-directional and passes answers containing no numbers
- judge prompt was tuned on a small set
- the corpus is one-fact-per-chunk so the eval is a regression detector, not proof of quality
- spelled-out numbers are invisible to the numeric check
