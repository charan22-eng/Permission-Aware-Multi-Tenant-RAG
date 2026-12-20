# Local evaluation diagnostics

Run these from the repository root with the evaluation environment active. These scripts inspect specific examples outside the automated evaluation suite.

| Command | Purpose |
| --- | --- |
| `python scripts/diagnostics/diag_q0_q2.py` | Inspect two reference chunks in a populated local `qdrant_storage` directory. |
| `python scripts/diagnostics/diag_llama_reasoning.py` | Inspect model behavior using a local Llama 3.1 endpoint on port 11434. |
| `python scripts/diagnostics/test_det.py` | Explore the deterministic key fact scoring heuristic. |

Keep transcripts and document contents local. Use the evaluation instructions in the [project README](../../README.md) for reproducible results.
