"""Embedding providers: ollama (default), openai, and an offline one for tests."""
from __future__ import annotations

import hashlib
import math
import os
import time

import httpx

from ingest.normalize import fts_query

BATCH = 32
RETRIES = 4


class EmbeddingError(RuntimeError):
    pass


def provider() -> str:
    return os.getenv("EMBEDDING_PROVIDER", "ollama")


def dimension() -> int:
    return int(os.getenv("EMBEDDING_DIM", "1024"))


def model_id() -> str:
    """Stored in documents.embedding_model, so a change of model is detectable."""
    p = provider()
    return "hash" if p == "hash" else f"{p}/{os.getenv('EMBEDDING_MODEL') or 'bge-m3'}"


def embed(texts: list[str]) -> list[list[float]]:
    out: list[list[float]] = []
    for i in range(0, len(texts), BATCH):
        out += _PROVIDERS[_checked(provider())](texts[i:i + BATCH])
    if len(out) != len(texts) or any(len(v) != dimension() for v in out):
        raise EmbeddingError(f"{model_id()} returned {len(out)} vectors of {len(out[0]) if out else 0} dimensions; "
                             f"expected {len(texts)} of {dimension()} (EMBEDDING_DIM)")
    return out


def _checked(name: str) -> str:
    if name not in _PROVIDERS:
        raise EmbeddingError(f"EMBEDDING_PROVIDER={name!r}; use one of {', '.join(_PROVIDERS)}")
    return name


def _post(url: str, body: dict, headers: dict | None = None) -> dict:
    for attempt in range(RETRIES):
        try:
            r = httpx.post(url, json=body, headers=headers, timeout=120)
            if r.status_code < 400:
                return r.json()
            problem = f"HTTP {r.status_code}: {r.text[:300]}"
            if r.status_code != 429 and r.status_code < 500:
                break  # our request is wrong; trying again will not help
        except httpx.TransportError as e:
            problem = f"{type(e).__name__}: {e}"
        if attempt < RETRIES - 1:
            time.sleep(2 ** attempt)
    raise EmbeddingError(f"{url}: {problem}")


def _ollama(texts: list[str]) -> list[list[float]]:
    base = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
    return _post(f"{base}/api/embed", {"model": os.getenv("EMBEDDING_MODEL") or "bge-m3", "input": texts})["embeddings"]


def _openai(texts: list[str]) -> list[list[float]]:
    data = _post("https://api.openai.com/v1/embeddings",
                 {"model": os.environ["EMBEDDING_MODEL"], "input": texts, "dimensions": dimension()},
                 {"Authorization": f"Bearer {os.environ['OPENAI_API_KEY']}"})["data"]
    return [d["embedding"] for d in sorted(data, key=lambda d: d["index"])]


def _hash(texts: list[str]) -> list[list[float]]:
    """Feature hashing of words and word starts. Deterministic and offline, but it
    only sees spelling, not meaning: never report its scores as vector-search quality."""
    out = []
    for text in texts:
        v = [0.0] * dimension()
        for word in fts_query(text).split() or ["∅"]:
            for feature in {word, word[:5]}:
                h = int.from_bytes(hashlib.sha1(feature.encode()).digest()[:8], "big")
                v[h % len(v)] += 1 if h >> 63 else -1
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        out.append([x / norm for x in v])
    return out


_PROVIDERS = {"ollama": _ollama, "openai": _openai, "hash": _hash}


def to_pgvector(v: list[float]) -> str:
    return "[" + ",".join(f"{x:.7g}" for x in v) + "]"
