"""Inject tool implementations without changing other members' modules."""

from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import quote, urlparse

import httpx

from evidencedesk.assistant.tools import draft_answer, verify_answer
from evidencedesk.contracts.models import Health
from evidencedesk.contracts.ports import DraftTool, IngestTool, SearchTool, SourcesTool, VerifyTool
from evidencedesk.core.settings import Settings
from evidencedesk.ingestion.tools import ingest_documents, read_sources
from evidencedesk.retrieval.tools import search_passages


@dataclass(frozen=True)
class Tools:
    ingest: IngestTool
    sources: SourcesTool
    search: SearchTool
    draft: DraftTool
    verify: VerifyTool
    health: Callable[[], Health] | None = None
    close: Callable[[], None] | None = None


def build_tools(settings: Settings) -> Tools:
    if settings.app_mode == "live":
        return _build_live_tools(settings)
    if settings.app_mode != "mock":
        raise RuntimeError("APP_MODE must be mock or live.")
    return Tools(
        ingest=ingest_documents,
        sources=read_sources,
        search=search_passages,
        draft=draft_answer,
        verify=verify_answer,
    )


def _build_live_tools(settings: Settings) -> Tools:
    from evidencedesk.assistant.drafting import GroundedDraftAnswer
    from evidencedesk.assistant.generation import GENERATION_MODEL, OllamaGeneration
    from evidencedesk.assistant.verification import GroundedVerifier
    from evidencedesk.ingestion.live import LiveIngestion
    from evidencedesk.retrieval.pinecone import PineconeIndex
    from evidencedesk.retrieval.qwen_embeddings import EMBEDDING_MODEL, QwenEmbeddings

    if (settings.generation_model, settings.embedding_model) != (GENERATION_MODEL, EMBEDDING_MODEL):
        raise RuntimeError(f"Live mode requires {GENERATION_MODEL} and {EMBEDDING_MODEL}.")
    host = settings.pinecone_index_host.strip().rstrip("/")
    if not host and settings.pinecone_index and settings.pinecone_api_key.strip():
        # Accept an existing index name from .env as well as a direct host URL.
        with httpx.Client(
            base_url="https://api.pinecone.io",
            headers={"Api-Key": settings.pinecone_api_key, "X-Pinecone-Api-Version": "2025-10"},
            timeout=20,
            trust_env=False,
        ) as control:
            response = control.get("/indexes/" + quote(settings.pinecone_index, safe=""))
            if not response.is_success:
                raise RuntimeError(
                    f"Pinecone index lookup failed (HTTP {response.status_code}). "
                    "Check PINECONE_INDEX and the API key's project/access."
                )
            description = response.json()
            if not description.get("status", {}).get("ready"):
                raise RuntimeError("The configured Pinecone index is not ready yet.")
            host = description.get("host", "")
    if host and "://" not in host:
        host = "https://" + host
    parsed = urlparse(host)
    if (
        not settings.pinecone_api_key.strip()
        or parsed.scheme != "https"
        or not (parsed.hostname or "").endswith(".pinecone.io")
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.path not in ("", "/")
        or parsed.port is not None
    ):
        raise RuntimeError(
            "Configure PINECONE_API_KEY and PINECONE_INDEX, or an HTTPS "
            "PINECONE_INDEX_HOST ending in .pinecone.io."
        )
    pinecone = httpx.Client(
        base_url=host,
        headers={"Api-Key": settings.pinecone_api_key, "X-Pinecone-Api-Version": "2025-10"},
        timeout=httpx.Timeout(30, connect=5),
        trust_env=False,
    )
    client = httpx.Client(
        base_url=settings.ollama_base_url, timeout=httpx.Timeout(240, connect=3), trust_env=False
    )
    try:
        index = PineconeIndex(
            pinecone,
            QwenEmbeddings(client, dimensions=settings.embedding_dimensions),
            namespace=settings.pinecone_namespace,
            catalog_path=settings.pinecone_catalog_path,
        )
    except Exception:
        client.close()
        pinecone.close()
        raise
    generation = OllamaGeneration(client)

    def health() -> Health:
        available = False
        try:
            response = client.get("/api/tags", timeout=2)
            response.raise_for_status()
            models = {entry["name"] for entry in response.json()["models"]}
            available = {GENERATION_MODEL, EMBEDDING_MODEL} <= models
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            pass
        return Health(
            mode="live",
            ready=index.probe() and available,
            ollama_available=available,
            generation_model=settings.generation_model,
            embedding_model=settings.embedding_model,
            index_revision=index.index_revision,
            document_count=index.document_count,
        )

    def close() -> None:
        try:
            index.close()
        finally:
            client.close()
            pinecone.close()

    return Tools(
        ingest=LiveIngestion(index),
        sources=index.read_sources,
        search=index.search,
        draft=GroundedDraftAnswer(generation),
        verify=GroundedVerifier(generation),
        health=health,
        close=close,
    )
