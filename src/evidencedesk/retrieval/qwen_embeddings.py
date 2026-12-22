"""Native Qwen3 embeddings; query instructions follow the Qwen model card."""

import math

import httpx

from evidencedesk.assistant.model_runtime import MODEL_REQUEST_LOCK
from evidencedesk.contracts.models import EmbeddingInput, EmbeddingOutput, Envelope
from evidencedesk.core.responses import failure, success

EMBEDDING_MODEL = "qwen3-embedding:0.6b"
QUERY_INSTRUCTION = (
    "Instruct: Given a question, retrieve passages that answer the question\nQuery: "
)


class QwenEmbeddings:
    def __init__(self, client: httpx.Client, *, dimensions: int = 1024):
        if type(dimensions) is not int or not 32 <= dimensions <= 1024:
            raise ValueError("Qwen3 0.6B dimensions must be between 32 and 1024.")
        self.client = client
        self.dimensions = dimensions

    @property
    def profile(self):
        return {
            "model": EMBEDDING_MODEL,
            "dimensions": self.dimensions,
            "transform": "ollama-native-l2-v1",
            "prefixes": "qwen-retrieval-instruction-v1",
        }

    def _digest(self):
        response = self.client.get("/api/tags")
        response.raise_for_status()
        return next(
            (m["digest"] for m in response.json()["models"] if m["name"] == EMBEDDING_MODEL),
            None,
        )

    def __call__(self, request: EmbeddingInput) -> Envelope[EmbeddingOutput]:
        if not request.texts or any(not text.strip() for text in request.texts):
            return failure("BAD_INPUT", "Embedding requires nonblank texts.")
        if not MODEL_REQUEST_LOCK.acquire(blocking=False):
            return failure("BUSY", "Another local model request is running.", retryable=True)
        try:
            digest = self._digest()
            if not isinstance(digest, str) or not digest.strip():
                return failure("EMBEDDING_UNAVAILABLE", f"Install {EMBEDDING_MODEL} in Ollama.")
            vectors = []
            for start in range(0, len(request.texts), 16):
                texts = request.texts[start : start + 16]
                response = self.client.post(
                    "/api/embed",
                    json={
                        "model": EMBEDDING_MODEL,
                        "input": [
                            QUERY_INSTRUCTION + text if request.kind == "query" else text
                            for text in texts
                        ],
                        "dimensions": self.dimensions,
                        "truncate": False,
                        "keep_alive": "5m",
                    },
                )
                response.raise_for_status()
                data = response.json()
                batch = data["embeddings"]
                if data["model"] != EMBEDDING_MODEL or len(batch) != len(texts):
                    raise ValueError("Unexpected embedding model or vector count.")
                for vector in batch:
                    if len(vector) != self.dimensions or any(
                        type(v) not in (int, float) or not math.isfinite(v) for v in vector
                    ):
                        raise ValueError("Invalid embedding dimensions or values.")
                    norm = math.sqrt(sum(v * v for v in vector))
                    if not math.isfinite(norm) or norm == 0:
                        raise ValueError("Invalid vector norm.")
                    vectors.append([v / norm for v in vector])
            if self._digest() != digest:
                return failure("INVALID_MODEL_OUTPUT", "Embedding model changed during request.")
            return success(
                EmbeddingOutput(
                    model=EMBEDDING_MODEL,
                    model_digest=digest,
                    dimensions=self.dimensions,
                    vectors=vectors,
                )
            )
        except httpx.TimeoutException:
            return failure("MODEL_TIMEOUT", "Local embedding request timed out.", retryable=True)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 400:
                return failure(
                    "BAD_INPUT", "Ollama rejected the embedding input; check text length."
                )
            return failure(
                "EMBEDDING_UNAVAILABLE", "Qwen embedding service failed.", retryable=True
            )
        except httpx.RequestError:
            return failure("EMBEDDING_UNAVAILABLE", "Cannot reach local Ollama.", retryable=True)
        except (ValueError, KeyError, TypeError, OverflowError):
            return failure("INVALID_MODEL_OUTPUT", "Ollama returned invalid Qwen embedding data.")
        finally:
            MODEL_REQUEST_LOCK.release()
