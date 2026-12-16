"""Split pages into ~500-token chunks with ~80 tokens of overlap.

Chunks never cross a page, so a citation always names one exact page. Token
counts are an estimate (4 characters per token): the real tokenizer depends on
the embedding provider, and all supported models accept far more than 500.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from ingest.parse import Page

CHARS_PER_TOKEN = 4
MAX_TOKENS = 500
OVERLAP_TOKENS = 80


@dataclass(frozen=True)
class Chunk:
    index: int
    page: int | None
    text: str


def _split(text: str, limit: int) -> list[str]:
    """Pieces of at most `limit` characters: paragraphs, then sentences, then words, then a hard cut."""
    for pattern in (r"\n\s*\n", r"\n", r"(?<=[.!?؟])\s+", r"\s+"):
        if len(text) <= limit:
            return [text]
        parts = [p for p in re.split(pattern, text) if p.strip()]
        if len(parts) > 1:
            return [piece for p in parts for piece in _split(p.strip(), limit)]
    return [text[i:i + limit] for i in range(0, len(text), limit)]


def _tail(text: str, size: int) -> str:
    """The last `size` characters, starting at a word."""
    if len(text) <= size:
        return text
    cut = text[-size:]
    return cut.split(None, 1)[-1] if re.search(r"\s", cut) else cut


def chunk_pages(pages: list[Page], max_tokens: int = MAX_TOKENS, overlap_tokens: int = OVERLAP_TOKENS) -> list[Chunk]:
    limit, overlap = max_tokens * CHARS_PER_TOKEN, overlap_tokens * CHARS_PER_TOKEN
    out: list[Chunk] = []
    for page in pages:
        text = page.text.strip()
        if not text:
            continue
        # Pieces leave room for the overlap and a separator, so no chunk exceeds the limit.
        current, has_new = "", False
        for piece in ([text] if len(text) <= limit else _split(text, limit - overlap - 2)):
            if has_new and len(current) + 2 + len(piece) > limit:
                out.append(Chunk(len(out), page.number, current))
                current = _tail(current, overlap)
            current = f"{current}\n\n{piece}" if current else piece
            has_new = True
        out.append(Chunk(len(out), page.number, current))
    return out
