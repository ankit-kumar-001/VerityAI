"""Pinecone dense vectors with a durable SQLite source/commit catalog.

Only vectors referenced by committed catalog rows participate in retrieval. A
failed remote write cannot publish a document. Keep the catalog when restarting;
one backend process owns each catalog/namespace. No index is created or deleted.
"""

import json
import logging
import math
import sqlite3
from hashlib import sha256
from pathlib import Path
from threading import RLock
from time import sleep
from uuid import uuid4

import httpx

from evidencedesk.contracts.models import (
    Document,
    EmbeddingInput,
    IngestItem,
    IngestResult,
    Passage,
    SearchResult,
    SourcesResult,
)
from evidencedesk.core.responses import failure, success
from evidencedesk.retrieval.bm25 import BM25Corpus, reciprocal_rank_fusion
from evidencedesk.retrieval.hybrid import (
    Evidence,
    make_hit,
    matches_scope,
    select_version_counterparts,
)

LOG = logging.getLogger(__name__)


class PineconeIndex:
    def __init__(self, client, embedder, *, namespace, catalog_path):
        if not namespace.strip():
            raise ValueError("Use a dedicated, nonblank Pinecone namespace.")
        self.client = client
        self.embedder = embedder
        self.namespace = namespace
        self._lock = RLock()
        self._closed = False
        path = Path(catalog_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lease = sqlite3.connect(str(path) + ".lease", timeout=0, check_same_thread=False)
        try:
            self._lease.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            self._lease.close()
            raise RuntimeError(
                "Another backend owns this Pinecone catalog; use one worker."
            ) from exc
        self.db = sqlite3.connect(path, check_same_thread=False)
        try:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT)")
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS documents "
                "(id TEXT PRIMARY KEY, fingerprint TEXT, document TEXT, "
                "passages TEXT, vectors TEXT)"
            )
            self.db.commit()
            binding = {
                "host": str(client.base_url),
                "namespace": namespace,
                "profile": embedder.profile,
            }
            previous = self._state("binding")
            if previous is not None and previous != binding:
                raise RuntimeError(
                    "Catalog belongs to a different Pinecone index or vector profile."
                )
            stats = self._post("/describe_index_stats", {})
            self._validate_stats(stats)
            if previous is None:
                count = stats.get("namespaces", {}).get(namespace, {}).get("vectorCount", 0)
                if count:
                    raise RuntimeError(
                        "Namespace already contains vectors. Restore its matching catalog "
                        "or choose a fresh namespace; existing vectors were not changed."
                    )
                with self.db:
                    self._set_state("binding", binding)
                    self._set_state("revision", 0)
            # Verify committed remote records before accepting traffic.
            ids = [v for row in self._rows() for v in json.loads(row[4])]
            for start in range(0, len(ids), 50):
                expected = ids[start : start + 50]
                if set(self._fetch(expected)) != set(expected):
                    raise RuntimeError("Committed Pinecone vectors are missing; restore the index.")
        except Exception:
            self.db.close()
            self._lease.close()
            raise

    def _state(self, key):
        row = self.db.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def _set_state(self, key, value):
        self.db.execute("INSERT OR REPLACE INTO state VALUES (?,?)", (key, json.dumps(value)))

    def _rows(self):
        return self.db.execute("SELECT * FROM documents ORDER BY id").fetchall()

    def _post(self, route, payload):
        response = self.client.post(route, json=payload)
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError("Invalid Pinecone response.")
        return data

    def _fetch(self, ids):
        params = [("namespace", self.namespace), *(("ids", value) for value in ids)]
        response = self.client.get("/vectors/fetch", params=params)
        response.raise_for_status()
        return response.json()["vectors"]

    def _validate_stats(self, stats):
        if stats.get("dimension") != self.embedder.dimensions:
            raise RuntimeError(
                f"Pinecone index must have {self.embedder.dimensions} dimensions. "
                "Use a matching index; existing vectors cannot be reused across models."
            )
        if stats.get("metric") != "cosine":
            raise RuntimeError("Pinecone index must use the cosine metric.")

    def _wait_visible(self, ids):
        expected = set(ids)
        for attempt in range(6):
            if set(self._fetch(ids)) == expected:
                return True
            if attempt < 5:
                sleep(min(0.25 * 2**attempt, 2))
        return False

    @property
    def ready(self):
        return not self._closed

    @property
    def index_revision(self):
        with self._lock:
            return self._state("revision") or 0

    @property
    def document_count(self):
        with self._lock:
            return self.db.execute("SELECT COUNT(*) FROM documents").fetchone()[0]

    def probe(self):
        with self._lock:
            if self._closed:
                return False
            try:
                self._validate_stats(self._post("/describe_index_stats", {}))
                return True
            except (httpx.HTTPError, ValueError, KeyError, TypeError, RuntimeError):
                return False

    def close(self):
        with self._lock:
            if not self._closed:
                self.db.close()
                self._lease.close()
                self._closed = True

    def _catalog(self):
        evidence, remote_ids = {}, {}
        for _, _, document, passages, vectors in self._rows():
            doc = Document.model_validate_json(document)
            for passage, remote_id in zip(json.loads(passages), json.loads(vectors), strict=True):
                value = Passage.model_validate(passage)
                evidence[value.passage_id] = Evidence(doc, value)
                remote_ids[value.passage_id] = remote_id
        return evidence, remote_ids

    def index_document(self, document, passages):
        with self._lock:
            passages = list(passages)
            if not passages:
                return failure("EMPTY_DOCUMENT", "No passages supplied.")
            corpus, _ = self._catalog()
            others = {
                key: value
                for key, value in corpus.items()
                if value.document.document_id != document.document_id
            }
            identifiers = [p.passage_id for p in passages]
            if (
                not document.document_id.strip()
                or document.passage_count != len(passages)
                or len(set(identifiers)) != len(identifiers)
                or len(others) + len(passages) > 500
                or any(
                    not p.passage_id.strip()
                    or p.passage_id in others
                    or p.document_id != document.document_id
                    or not p.text.strip()
                    or (document.format != "pdf" and p.page is not None)
                    for p in passages
                )
            ):
                return failure(
                    "BAD_INPUT", "Invalid passages or 500-passage corpus limit exceeded."
                )
            serialized = [p.model_dump(mode="json") for p in passages]
            fingerprint = sha256(
                json.dumps(
                    [document.model_dump(exclude={"filename"}), serialized], sort_keys=True
                ).encode()
            ).hexdigest()
            existing = self.db.execute(
                "SELECT fingerprint FROM documents WHERE id=?", (document.document_id,)
            ).fetchone()
            if existing and existing[0] == fingerprint:
                return self._receipt(document, "duplicate")
            response = self.embedder(
                EmbeddingInput(texts=[p.text for p in passages], kind="document")
            )
            if not response.ok or response.data is None:
                return response
            embedded = response.data
            if self._state("digest") not in (None, embedded.model_digest):
                return failure(
                    "EMBEDDING_UNAVAILABLE", "Model changed; use a new namespace/catalog."
                )
            if embedded.dimensions != self.embedder.dimensions or len(embedded.vectors) != len(
                passages
            ):
                return failure("INVALID_MODEL_OUTPUT", "Embedding profile mismatch.")
            generation = uuid4().hex
            vectors = [
                {
                    "id": f"{generation}-{i}",
                    "values": vector,
                    "metadata": {
                        "record_id": f"{generation}-{i}",
                        "document_id": document.document_id,
                        "passage_id": passage.passage_id,
                        "document_json": document.model_dump_json(),
                        "passage_json": passage.model_dump_json(),
                        "model_digest": embedded.model_digest,
                    },
                }
                for i, (passage, vector) in enumerate(zip(passages, embedded.vectors, strict=True))
            ]
            try:
                for start in range(0, len(vectors), 50):
                    batch = vectors[start : start + 50]
                    result = self._post(
                        "/vectors/upsert", {"namespace": self.namespace, "vectors": batch}
                    )
                    if result.get("upsertedCount") != len(batch):
                        raise ValueError("Incomplete Pinecone upsert.")
                    # Eventual visibility is explicit: retrying an upload is safe.
                    if not self._wait_visible([v["id"] for v in batch]):
                        return failure(
                            "BUSY",
                            "Pinecone write is not visible yet; retry the upload.",
                            retryable=True,
                        )
                with self.db:
                    self.db.execute(
                        "INSERT OR REPLACE INTO documents VALUES (?,?,?,?,?)",
                        (
                            document.document_id,
                            fingerprint,
                            document.model_dump_json(),
                            json.dumps(serialized),
                            json.dumps([v["id"] for v in vectors]),
                        ),
                    )
                    self._set_state("digest", embedded.model_digest)
                    self._set_state("revision", self.index_revision + 1)
                return self._receipt(document, "ready")
            except (httpx.HTTPError, ValueError, KeyError, TypeError, sqlite3.Error):
                LOG.exception("Pinecone indexing did not commit.")
                return failure(
                    "INTERNAL_ERROR",
                    "Pinecone indexing failed; document not committed.",
                    retryable=True,
                )

    def _receipt(self, document, state):
        return success(
            IngestResult(
                index_revision=self.index_revision,
                results=[
                    IngestItem(
                        filename=document.filename,
                        state=state,
                        document_id=document.document_id,
                        passage_count=document.passage_count,
                        error=None,
                    )
                ],
            )
        )

    def read_sources(self, request):
        with self._lock:
            corpus, _ = self._catalog()
            docs = {e.document.document_id: e.document for e in corpus.values()}
            if request.document_id is None:
                return success(SourcesResult(documents=list(docs.values()), passages=[]))
            if request.document_id not in docs:
                return failure("NOT_FOUND", "Document not found.")
            return success(
                SourcesResult(
                    documents=[docs[request.document_id]],
                    passages=[
                        e.passage
                        for e in corpus.values()
                        if e.document.document_id == request.document_id
                    ],
                )
            )

    def search(self, request):
        with self._lock:
            corpus, ids = self._catalog()
            if not corpus:
                return failure("INDEX_EMPTY", "No documents have been committed.")
            eligible = {
                key for key, e in corpus.items() if matches_scope(e.document, request.context)
            }
            if not eligible:
                return success(
                    SearchResult(index_revision=self.index_revision, hits=[], warnings=[])
                )
            response = self.embedder(EmbeddingInput(texts=[request.question], kind="query"))
            if not response.ok or response.data is None:
                return response
            if response.data.model_digest != self._state("digest"):
                return failure(
                    "EMBEDDING_UNAVAILABLE", "Model changed; use a new namespace/catalog."
                )
            try:
                remote_to_local = {ids[key]: key for key in eligible}
                result = self._post(
                    "/query",
                    {
                        "namespace": self.namespace,
                        "vector": response.data.vectors[0],
                        "filter": {"record_id": {"$in": sorted(remote_to_local)}},
                        "topK": len(eligible),
                        "includeMetadata": False,
                        "includeValues": False,
                    },
                )
                semantic = {}
                for match in result["matches"]:
                    if match["id"] in remote_to_local:
                        score = match["score"]
                        if type(score) not in (int, float) or not math.isfinite(score):
                            raise ValueError("Invalid Pinecone similarity score.")
                        semantic[remote_to_local[match["id"]]] = score
                if set(semantic) != eligible:
                    return failure(
                        "BUSY", "Pinecone search is not consistent yet; retry.", retryable=True
                    )
                lexical = BM25Corpus({k: corpus[k].lexical_text for k in eligible}).scores(
                    request.question
                )
                ranked = [
                    make_hit(
                        corpus[key],
                        rank=rank,
                        scope=request.context,
                        bm25_score=lexical.get(key),
                        cosine_score=semantic.get(key),
                        rrf_score=score,
                    )
                    for rank, (key, score) in enumerate(
                        reciprocal_rank_fusion(lexical, semantic), 1
                    )
                ]
                hits, warnings = select_version_counterparts(ranked, corpus, request)
                return success(
                    SearchResult(index_revision=self.index_revision, hits=hits, warnings=warnings)
                )
            except (httpx.HTTPError, ValueError, KeyError, TypeError):
                LOG.exception("Pinecone query failed.")
                return failure("INTERNAL_ERROR", "Pinecone search failed.", retryable=True)
