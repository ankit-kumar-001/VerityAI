# Document ingestion

`parsers.py` extracts text from PDF, HTML, Markdown, and TXT files. PDF passages
retain original page numbers. HTML and Markdown retain heading paths. Text inputs
accept UTF-8 or BOM-marked UTF-16; line endings normalize to LF. HTML ignores scripts,
styles, comments, and hidden elements. OCR and JavaScript rendering are unsupported.

`chunking.py` creates exact source slices with deterministic document/passage IDs.
Live chunks use the pinned Qwen tokenizer: at most 500 text tokens, with a 75-token
overlap target. Oversized sections recursively split by paragraph, sentence, line,
word, then Unicode character. Small tables, lists and fenced code stay whole;
oversized structures split at rows/lines first. Overlap retains whole units only
when the token limit permits. Chunks never cross headings or PDF pages. Adjacent
HTML blocks group under the same heading; HTML tables retain cells and rows.
Citation sidecars preserve exact offsets and source line ranges where available.
Oversized table headers are not repeated into later chunks, preserving exact slices.
Character-budget configuration remains available for small fixtures and library callers.

`tokens.py` caches the pinned Qwen tokenizer JSON in ignored `var/tokenizers/`.
Run `python -m evidencedesk.ingestion.tokens` once to pre-download it. Missing or
invalid tokenizer data fails explicitly; token counting never silently uses estimates.

`batching.py` validates strict base64, format, and input limits: 20 files, 10 MiB
per file, 50 MiB per batch, and 100 PDF pages. Invalid files get explicit errors.

`live.py` submits prepared passages to Pinecone through the index adapter. The
corpus limit is 500 committed passages. An embedding-length rejection retries
that file with a 250-token limit and a 35-token overlap target.
Only confirmed writes return ready receipts. Renamed unchanged documents
deduplicate; content or metadata changes produce a different document identity.

`tools.py` supplies explicitly labelled mock tools. Mock uploads return
`NOT_IMPLEMENTED`. `import_corpus.py` imports the documented public corpus archive.

Run ingestion checks with `.venv/bin/python -m pytest tests/ingestion -q`.
