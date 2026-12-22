"""Count document tokens locally with the pinned Qwen3 embedding tokenizer."""

from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from tokenizers import Tokenizer

from evidencedesk.ingestion.parsers import DocumentParseError

TOKENIZER_REVISION = "97b0c614be4d77ee51c0cef4e5f07c00f9eb65b3"
TOKENIZER_URL = (
    "https://huggingface.co/Qwen/Qwen3-Embedding-0.6B/resolve/"
    + TOKENIZER_REVISION
    + "/tokenizer.json"
)
TOKENIZER_PATH = (
    Path(__file__).resolve().parents[3] / "var" / "tokenizers" / (TOKENIZER_REVISION + ".json")
)


@lru_cache(maxsize=1)
def get_tokenizer() -> Tokenizer:
    """First use downloads tokenizer data only; subsequent runs can work offline."""
    try:
        if TOKENIZER_PATH.is_file():
            tokenizer = Tokenizer.from_file(str(TOKENIZER_PATH))
        else:
            response = httpx.get(TOKENIZER_URL, timeout=60, follow_redirects=True, trust_env=False)
            response.raise_for_status()
            tokenizer = Tokenizer.from_str(response.text)
            TOKENIZER_PATH.parent.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(dir=TOKENIZER_PATH.parent) as temporary:
                downloaded = Path(temporary) / "tokenizer.json"
                downloaded.write_bytes(response.content)
                downloaded.replace(TOKENIZER_PATH)
        tokenizer.no_truncation()
        tokenizer.no_padding()
        return tokenizer
    except Exception as exc:
        raise DocumentParseError(
            "INTERNAL_ERROR",
            "Qwen tokenizer is unavailable. Run python -m evidencedesk.ingestion.tokens "
            "once with internet access, or restore the local tokenizer cache.",
        ) from exc


if __name__ == "__main__":
    get_tokenizer()
    print(f"Qwen tokenizer ready: {TOKENIZER_PATH}")
