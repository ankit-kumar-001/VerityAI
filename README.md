# VerityAI

Ask questions about PDF, HTML, Markdown, and TXT documents, inspect exact cited
excerpts, and compare conflicting versions. The browser interface uses JavaScript,
HTML, and CSS. FastAPI serves both the interface and API on one port.

## Architecture

```text
JavaScript browser UI → FastAPI → BM25 + Pinecone semantic search
                                  → Qwen draft → verification → cited answer

Documents → parsers → recursive token chunks → Qwen embeddings → Pinecone
                       ↳ stable source locations + SQLite commit/source catalog
```

- Answers and semantic verification: Ollama `qwen3:1.7b`.
- Embeddings: Ollama `qwen3-embedding:0.6b`, 1,024 dimensions by default.
- Storage: Pinecone dense cosine index, with a dedicated namespace.
- Chunking: recursive section/paragraph/sentence/line/word splitting, a 500-token
  limit and 75-token overlap target using the Qwen tokenizer. Small tables, lists,
  and fenced code blocks stay intact. Source slices and citation locations remain exact.
- Source catalog: local SQLite for source browsing, BM25, and committed remote IDs.
  Preserve this file alongside the Pinecone namespace. Vectors are stored in Pinecone.
- Evaluation: separate Ragas environment. Existing results describe the previous
  stack; the migrated pipeline has no measured quality score yet.

## Setup and start

Use Python 3.13. From this directory on macOS/Linux:

```sh
python3.13 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m uvicorn evidencedesk.api.app:app --host 127.0.0.1 --port 8000
```

On Windows, use `python` and `.venv\Scripts\python.exe`. Create `.env` only if it
does not already exist. Open [VerityAI](http://127.0.0.1:8000).
[API documentation](http://127.0.0.1:8000/docs) · [Health](http://127.0.0.1:8000/v1/health)

The default `APP_MODE=mock` needs no credentials or models. It returns one fixed,
explicitly synthetic response and rejects uploads with `NOT_IMPLEMENTED`.
The frontend has no build step, package downloads, or separate server.
The tokenizer setup command downloads only the pinned Qwen tokenizer JSON into
ignored `var/tokenizers/`. Chunking uses that local cache afterward. Token-based
uploads can also initialize it on first use; no document text is sent to Hugging Face.

## Connect your existing Pinecone index

Install/start [Ollama](https://ollama.com/) and ensure both models are available:

```sh
ollama pull qwen3:1.7b
ollama pull qwen3-embedding:0.6b
.venv/bin/python -m evidencedesk.ingestion.tokens
```

Set these values in your local `.env`, then restart FastAPI:

```dotenv
APP_MODE=live
OLLAMA_BASE_URL=http://127.0.0.1:11434
GENERATION_MODEL=qwen3:1.7b
EMBEDDING_MODEL=qwen3-embedding:0.6b
EMBEDDING_DIMENSIONS=1024
PINECONE_API_KEY=your-key
PINECONE_INDEX_HOST=https://your-index-host.svc.region.pinecone.io
PINECONE_NAMESPACE=evidencedesk-qwen-v1
PINECONE_CATALOG_PATH=./var/pinecone-catalog.sqlite3
```

You can set `PINECONE_INDEX=your-existing-index-name` instead of
`PINECONE_INDEX_HOST`; the backend resolves its host at startup. `PINECONE_INDEX_NAME`
is also accepted. This uses an existing index and does not create one.

Use a **dense index with cosine metric and 1,024 dimensions**, or configure a
matching reduced Qwen dimension between 32 and 1,024. An index created for another
embedding model must be reindexed into a compatible index/namespace. The app does
not create, delete, resize, or automatically adopt an existing populated namespace.
No API key is sent to the browser. Live uploads send passage text, source metadata,
and embeddings to Pinecone; generation and embedding inference run locally.

Upload files using **Upload documents**. Optional product/version/environment/family
metadata supports scoped answers and comparisons. Use a fresh namespace and catalog
for this migration, and re-upload your documents. See [the live runbook](docs/live-runbook.md).

## Checks

The `tests/` folder is excluded from this repository at the project owner's request.
The test commands below require the local test suite; lint and syntax checks work
from a fresh clone.

```sh
.venv/bin/python -m pytest -q
.venv/bin/python -m ruff check .
.venv/bin/python -m ruff format --check .
.venv/bin/python -m pip check
npm test
npm run check
```

Node.js 22+ is needed only for JavaScript checks. The test suite uses deterministic
Ollama/Pinecone HTTP fixtures; it does not upload to your live account. The optional
Ragas provider test requires the separate evaluation environment.

## Limits and accuracy

20 files per batch, 10 MiB per file, 50 MiB per batch, 100 PDF pages, and 500
committed passages. Run one backend worker per catalog and namespace. No OCR or
JavaScript-rendered HTML extraction. The page shows one answer at a time.
Exact quotes are checked deterministically; semantic verification can still be wrong.
Changing storage or embeddings alone does not establish better answer accuracy.

## Project members

Vinay Puppala · Anurag Gupta · Koushik Sharma · Shivam Bhosle
