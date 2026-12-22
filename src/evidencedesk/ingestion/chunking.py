"""Recursive, source-preserving chunking behind the frozen Document/Passage models.

Preparation happens entirely in memory. No upload, indexing, or storage port is
called. Live chunk sizes use the Qwen tokenizer; explicit character budgets remain
available for small fixtures. Each passage is an exact source slice with locations.
"""

import hashlib
import json
import re
from collections.abc import Iterator
from dataclasses import dataclass, replace
from functools import lru_cache

from evidencedesk.contracts.models import Document, Metadata, Passage
from evidencedesk.ingestion.parsers import (
    DocumentParseError,
    ParsedDocument,
    SourceBlock,
    parse_document,
)
from evidencedesk.ingestion.tokens import get_tokenizer

MAX_DOCUMENT_PASSAGES = 500


@dataclass(frozen=True)
class ChunkingConfig:
    max_chars: int = 1200
    overlap_chars: int = 200
    group_html_sections: bool = False
    sentence_boundaries: bool = True
    max_tokens: int | None = None
    overlap_tokens: int = 0

    def __post_init__(self):
        if type(self.max_chars) is not int or self.max_chars < 1:
            raise ValueError("max_chars must be a positive integer.")
        if type(self.overlap_chars) is not int or not 0 <= self.overlap_chars < self.max_chars:
            raise ValueError("overlap_chars must be an integer from 0 to max_chars - 1.")
        if type(self.group_html_sections) is not bool:
            raise ValueError("group_html_sections must be boolean.")
        if type(self.sentence_boundaries) is not bool:
            raise ValueError("sentence_boundaries must be boolean.")
        if type(self.overlap_tokens) is not int:
            raise ValueError("overlap_tokens must be an integer.")
        if self.max_tokens is not None:
            if type(self.max_tokens) is not int or self.max_tokens < 1:
                raise ValueError("max_tokens must be a positive integer or None.")
            if (
                type(self.overlap_tokens) is not int
                or not 0 <= self.overlap_tokens < self.max_tokens
            ):
                raise ValueError("overlap_tokens must be between zero and max_tokens - 1.")
        elif self.overlap_tokens != 0:
            raise ValueError("overlap_tokens requires max_tokens.")


LIVE_CHUNKING = ChunkingConfig(max_tokens=500, overlap_tokens=75, group_html_sections=True)
COMPACT_CHUNKING = ChunkingConfig(max_tokens=250, overlap_tokens=35, group_html_sections=True)


@dataclass(frozen=True)
class LocatedPassage:
    """Internal citation sidecar; offsets are 0-based, end-exclusive in a block.

    block_index is 0-based in ParsedDocument.blocks. Line ranges are inclusive
    and 1-based. HTML retains its enclosing source block's range because visible
    text offsets cannot be mapped directly to raw markup. PDF lines remain None.
    """

    passage: Passage
    block_index: int
    start_offset: int
    end_offset: int
    start_line: int | None
    end_line: int | None


@dataclass(frozen=True)
class PreparedDocument:
    document: Document
    chunks: tuple[LocatedPassage, ...]
    warnings: tuple[str, ...]

    @property
    def passages(self) -> tuple[Passage, ...]:
        """The existing contract objects, without internal location fields."""
        return tuple(chunk.passage for chunk in self.chunks)


def prepare_document(
    filename: str,
    content: bytes,
    metadata: Metadata,
    *,
    config: ChunkingConfig | None = None,
) -> PreparedDocument:
    """Parse bytes and construct a document and passages, without indexing them.

    Document identity includes the raw-byte SHA-256, parsed format, and complete
    metadata. Renaming a file preserves IDs; changing source metadata or bytes
    creates a different identity. IDs are independent of Python's randomized hash.
    This derives identifiers only: duplicate detection remains a later phase.
    """
    parsed = parse_document(filename, content)
    if parsed.format == "html" and config is not None and config.group_html_sections:
        blocks: list[SourceBlock] = []
        for block in parsed.blocks:
            if blocks and blocks[-1].section_path == block.section_path:
                previous = blocks[-1]
                blocks[-1] = replace(
                    previous, text=previous.text + "\n" + block.text, end_line=block.end_line
                )
            else:
                blocks.append(block)
        parsed = replace(parsed, blocks=tuple(blocks))
    metadata_snapshot = metadata.model_copy(deep=True)
    digest = hashlib.sha256(content).hexdigest()
    document_id = _stable_id(
        "doc",
        {
            "schema": "evidencedesk.document.v1",
            "sha256": digest,
            "format": parsed.format,
            "metadata": metadata_snapshot.model_dump(mode="json"),
        },
    )
    chunks = chunk_document(parsed, document_id, config=config)
    document = Document(
        document_id=document_id,
        filename=filename,
        format=parsed.format,
        metadata=metadata_snapshot,
        sha256=digest,
        passage_count=len(chunks),
    )
    return PreparedDocument(document, chunks, parsed.warnings)


def chunk_document(
    parsed: ParsedDocument,
    document_id: str,
    *,
    config: ChunkingConfig | None = None,
) -> tuple[LocatedPassage, ...]:
    """Split blocks independently; never cross a heading, page, or block boundary.

    Oversized units recursively split by paragraph, sentence, line, word, then
    character. Tables, lists, and fenced code stay intact when they fit. Token
    overlap is a target: whole units and the hard size limit take priority.
    """
    if not document_id.strip():
        raise ValueError("document_id must be nonblank.")
    policy = config or ChunkingConfig()
    chunks: list[LocatedPassage] = []
    for block_index, block in enumerate(parsed.blocks):
        for start, end in _recursive_spans(block.text, policy):
            if not block.text[start:end].strip():
                continue
            if len(chunks) >= MAX_DOCUMENT_PASSAGES:
                raise DocumentParseError(
                    "BAD_INPUT",
                    "Document exceeds 500 passages; increase the chunk budget or reduce overlap.",
                )
            text = block.text[start:end]
            passage_id = _stable_id(
                "passage",
                {
                    "schema": "evidencedesk.passage.v1",
                    "document_id": document_id,
                    "block_index": block_index,
                    "section_path": block.section_path,
                    "page": block.page,
                    "start_offset": start,
                    "end_offset": end,
                    "text": text,
                },
            )
            passage = Passage(
                passage_id=passage_id,
                document_id=document_id,
                section_path=list(block.section_path),
                page=block.page,
                text=text,
            )
            start_line, end_line = _line_range(parsed, block, start, end)
            chunks.append(LocatedPassage(passage, block_index, start, end, start_line, end_line))
    if not chunks:
        raise DocumentParseError("EMPTY_DOCUMENT", "No nonblank passages could be constructed.")
    return tuple(chunks)


_SEPARATORS = (
    r"\n[ \t]*\n+",  # paragraph
    r'[.!?]["\u201d\u2019\')\]]*\s+',  # sentence
    r"\n",  # row or line
    r"\s+",  # word
)
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_LIST = re.compile(r"^\s*(?:[-*+] |\d+[.)] )")


def _table_line(line: str) -> bool:
    value = line.strip()
    return value.count("|") >= 2 or "\t" in value or bool(re.search(r"\S {2,}\S", value))


def _structures(text: str) -> Iterator[tuple[int, int, bool]]:
    """Recognize fenced code, lists, and text tables without rewriting evidence."""
    lines = text.splitlines(keepends=True)
    offsets = [0]
    for line in lines:
        offsets.append(offsets[-1] + len(line))
    plain = i = 0
    while i < len(lines):
        fence = _FENCE.match(lines[i])
        table = _table_line(lines[i])
        listing = _LIST.match(lines[i])
        if not (fence or table or listing):
            i += 1
            continue
        if plain < i:
            yield offsets[plain], offsets[i], False
        end = i + 1
        if fence:
            marker = fence.group(1)
            close = re.compile(
                r"^ {0,3}" + re.escape(marker[0]) + "{" + str(len(marker)) + r",}\s*$"
            )
            while end < len(lines):
                end += 1
                if close.match(lines[end - 1]):
                    break
        elif table:
            while end < len(lines) and (not lines[end].strip() or _table_line(lines[end])):
                end += 1
        else:
            while end < len(lines) and (
                _LIST.match(lines[end]) or lines[end].startswith(("  ", "\t"))
            ):
                end += 1
        yield offsets[i], offsets[end], True
        plain = i = end
    if plain < len(lines):
        yield offsets[plain], len(text), False


def _recursive_spans(text: str, config: ChunkingConfig) -> Iterator[tuple[int, int]]:
    """Recursively split only oversized units, then merge contiguous units to budget."""
    tokenizer = get_tokenizer() if config.max_tokens is not None else None
    maximum = config.max_tokens if tokenizer is not None else config.max_chars
    overlap = config.overlap_tokens if tokenizer is not None else config.overlap_chars

    @lru_cache(maxsize=256)
    def size(start: int, end: int) -> int:
        if tokenizer is None:
            return end - start
        return len(tokenizer.encode(text[start:end], add_special_tokens=False).ids)

    def split(start: int, end: int, level: int) -> Iterator[tuple[int, int]]:
        if size(start, end) <= maximum:
            yield start, end
            return
        if level == len(_SEPARATORS):
            if tokenizer is None:
                yield from ((index, index + 1) for index in range(start, end))
                return
            # Split at Unicode character boundaries, never by decoding token fragments.
            while start < end:
                low, high, cut = start + 1, min(end, start + maximum * 16), start
                while low <= high:
                    middle = (low + high) // 2
                    if size(start, middle) <= maximum:
                        cut = middle
                        low = middle + 1
                    else:
                        high = middle - 1
                if cut == start:
                    raise DocumentParseError("BAD_INPUT", "Token budget cannot fit one character.")
                yield start, cut
                start = cut
            return
        if level == 1 and not config.sentence_boundaries:
            yield from split(start, end, level + 1)
            return
        cuts = [m.end() for m in re.finditer(_SEPARATORS[level], text[start:end])]
        previous = start
        for relative in cuts:
            boundary = start + relative
            if boundary > previous:
                yield from split(previous, boundary, level + 1)
                previous = boundary
        if previous < end:
            yield from split(previous, end, level + 1)

    def units():
        for start, end, structured in _structures(text):
            # Oversized tables/code/lists split by line first, keeping rows intact
            # when each row fits. Smaller structures are atomic merge units.
            yield from split(start, end, 2 if structured else 0)

    pending: list[tuple[int, int]] = []
    for start, end in units():
        if pending and size(pending[0][0], end) > maximum:
            yield pending[0][0], pending[-1][1]
            # Keep only whole trailing units that fit the overlap target AND the
            # next chunk. No overlap crosses a parser block, heading, or PDF page.
            while pending and (
                size(pending[0][0], pending[-1][1]) > overlap or size(pending[0][0], end) > maximum
            ):
                pending.pop(0)
        pending.append((start, end))
    if pending:
        yield pending[0][0], pending[-1][1]


def _line_range(
    parsed: ParsedDocument, block: SourceBlock, start: int, end: int
) -> tuple[int | None, int | None]:
    if parsed.format == "pdf":
        return None, None
    if parsed.format == "html" or block.start_line is None:
        return block.start_line, block.end_line
    return (
        block.start_line + block.text.count("\n", 0, start),
        block.start_line + block.text.count("\n", 0, end - 1),
    )


def _stable_id(prefix: str, payload: dict[str, object]) -> str:
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return f"{prefix}_{hashlib.sha256(canonical.encode('utf-8')).hexdigest()}"
