# Run the JavaScript / Qwen / Pinecone application

The current live factory uses `qwen3:1.7b`, `qwen3-embedding:0.6b`, and Pinecone.
The frontend and API share `http://127.0.0.1:8000`; Streamlit is no longer used.
See the root README for installation and `.env` settings. Keep credentials in
the local `.env`; never put them in JavaScript, chat messages, or Git.

## Existing index requirements

Obtain your index's host from the Pinecone console. The app connects directly over
HTTPS using Pinecone REST API version 2025-10 through the existing HTTP dependency.
Alternatively set `PINECONE_INDEX` (or `PINECONE_INDEX_NAME`) to an existing index
name; the backend resolves the host automatically at startup.
The index must use dense vectors, the cosine metric, and the configured number of
dimensions (default 1024; supported Qwen 0.6B range 32–1024).

Choose a fresh namespace, such as `evidencedesk-qwen-v1`, and a new SQLite catalog
path for this migration. An existing index can contain other namespaces. A populated
target namespace without its matching catalog fails startup, preserving existing data.
Old Nomic/Qdrant vectors are incompatible: re-upload the original documents.

Pinecone receives vectors, exact passage text, document metadata, and model digest.
Ollama provides local embeddings and generation; a live network connection to
Pinecone is required. This version is no longer a fully offline application.

## Start and readiness

```sh
.venv/bin/python -m uvicorn evidencedesk.api.app:app --host 127.0.0.1 --port 8000
```

Use one worker. The backend owns an Ollama client, a separate authenticated
Pinecone client, and the source catalog. A process lock prevents concurrent access
to the same catalog. Do not run different catalogs against the same namespace.
Shutdown drains active requests and closes the clients and catalog.

`GET /v1/health` reports model availability, a live Pinecone stats probe, and actual
committed document/revision counts. Missing credentials, wrong dimensions/metric,
incompatible catalog bindings, and missing committed vectors fail explicitly.
An empty healthy index accepts uploads and returns `INDEX_EMPTY` for search.

## Upload and retrieval

Use the browser's Upload documents form. Each file has a ready/duplicate/rejected
receipt. Renamed unchanged input deduplicates; different metadata/versions remain
distinct. Limits: 20 files, 10 MiB per file, 50 MiB per batch, 100 PDF pages, and
500 corpus passages. Live chunks use the pinned Qwen tokenizer with a 500-token
limit and a 75-token overlap target. Oversized sections recursively split through
paragraphs, sentences, lines, words, and finally Unicode characters. Tables, lists,
and fenced code stay whole when they fit; larger structures split by row/line first.
Overlap keeps whole trailing units where the budget permits, so it can be less than
75 tokens. HTML preserves table rows/cell separators and groups blocks only within
the same heading. Embedding-length rejection retries at 250/35 tokens.

The first token-based upload downloads the pinned tokenizer JSON (not model weights)
to ignored `var/tokenizers/`. To prepare the cache in advance, run
`python -m evidencedesk.ingestion.tokens`. Subsequent chunking runs locally without
Hugging Face access. Raw text token counts exclude model special tokens.

Chunking preserves source slices, pages, headings, and internal offsets. Boundary
recognition is heuristic; very long sentences/code lines may require hard splits.
Existing indexed documents are not rewritten automatically. Re-upload a document
to replace its chunks with the new profile. Changed slices receive different IDs.
Use a fresh namespace/catalog for a separate reproducible evaluation run.
For an oversized table, rows stay whole when they fit, but headers are not copied
into later chunks: every passage remains an exact, contiguous source slice.

Vectors are upserted under fresh generation IDs and fetched before the SQLite
transaction publishes them. Only committed remote IDs can enter semantic search.
Pinecone eventual visibility returns retryable `BUSY`, never a false ready receipt.
Failed/staged writes may leave unreachable vectors in the namespace; this version
does not garbage-collect them. They remain excluded by committed-ID filters.
An ambiguous failed acknowledgment requires restoring/checking the catalog before
retrying with another backend. SQLite is the authority for published document state.

BM25 uses the committed source catalog; Pinecone supplies cosine rankings. RRF
combines the channels and retains version counterparts in at most six public hits.
Product/environment matching ignores case, while versions match exactly.
Other-version evidence cannot support claims for an explicitly selected version.

## Persistence and limitations

Back up the catalog while the backend is stopped, and keep the matching Pinecone
namespace. Do not remove `var/pinecone-catalog.sqlite3` to reset an existing namespace.
Restore both together. Source text is copied into Pinecone metadata, but automatic
catalog reconstruction from remote records is not implemented.

Live semantic outages do not substitute BM25-only results or mocks. Qwen drafts
claims and independently checks them in a second call. Both calls use the same
model, so supported judgments are not independent quality measurements.
The existing evaluated answers belong to the older stack; rerun evaluation into a
new output directory before reporting accuracy for this migration.

## Verification

`pytest -q` covers mock HTTP/UI delivery, parsers, source locations, Qwen embedding
validation, Pinecone request shapes, failed writes, deduplication, scope/version
selection, model changes, semantic fallback, restart, and resource cleanup.
`npm test` checks browser request payloads, file limits, and explicit errors.
Run Ruff lint/format and `pip check` as described in the README.
