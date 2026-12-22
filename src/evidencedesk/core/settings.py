"""Read shared configuration without requiring any external services."""

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[3]


@dataclass(frozen=True)
class Settings:
    app_mode: str = "mock"
    ollama_base_url: str = "http://127.0.0.1:11434"
    generation_model: str = "qwen3:1.7b"
    embedding_model: str = "qwen3-embedding:0.6b"
    pinecone_api_key: str = ""
    pinecone_index_host: str = ""
    pinecone_index: str = ""
    pinecone_namespace: str = "evidencedesk-qwen-v1"
    pinecone_catalog_path: str = "./var/pinecone-catalog.sqlite3"
    embedding_dimensions: int = 1024


def get_settings() -> Settings:
    load_dotenv(PROJECT_ROOT / ".env", override=False)
    return Settings(
        app_mode=os.getenv("APP_MODE", "mock"),
        ollama_base_url=os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434"),
        generation_model=os.getenv("GENERATION_MODEL", "qwen3:1.7b"),
        embedding_model=os.getenv("EMBEDDING_MODEL", "qwen3-embedding:0.6b"),
        pinecone_api_key=os.getenv("PINECONE_API_KEY", ""),
        pinecone_index_host=os.getenv("PINECONE_INDEX_HOST", ""),
        pinecone_index=os.getenv("PINECONE_INDEX", "") or os.getenv("PINECONE_INDEX_NAME", ""),
        pinecone_namespace=os.getenv("PINECONE_NAMESPACE", "evidencedesk-qwen-v1"),
        pinecone_catalog_path=os.getenv("PINECONE_CATALOG_PATH", "./var/pinecone-catalog.sqlite3"),
        embedding_dimensions=int(os.getenv("EMBEDDING_DIMENSIONS", "1024")),
    )
