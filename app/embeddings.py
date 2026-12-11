"""Embedders: a deterministic hash-based mock and a local sentence-transformers model."""

import hashlib
import math
import re
from typing import Protocol

from app.models import EMBED_DIM

STOPWORDS = {
    "a",
    "an",
    "and",
    "the",
    "of",
    "to",
    "for",
    "with",
    "in",
    "on",
    "at",
    "by",
    "from",
    "or",
    "my",
    "our",
    "your",
    "their",
    "who",
    "that",
    "is",
    "are",
    "be",
    "as",
    "into",
    "who's",
    "someone",
    "looking",
    "need",
    "needs",
    "want",
    "help",
    "background",
    "deep",
    "experienced",
}


def tokenize(text: str) -> list[str]:
    """Lower-case word tokens with stop words removed and a naive plural strip."""
    out = []
    for tok in re.findall(r"[a-z0-9]+", text.lower()):
        if tok in STOPWORDS or len(tok) < 2:
            continue
        if len(tok) > 4 and tok.endswith("s") and not tok.endswith("ss"):
            tok = tok[:-1]
        out.append(tok)
    return out


def join_list(items: list[str]) -> str:
    return "; ".join(items)


class Embedder(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]: ...


class MockEmbedder:
    """Bag-of-words hashed into 384 dims, L2-normalised. Deterministic, no downloads."""

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._one(t) for t in texts]

    @staticmethod
    def _one(text: str) -> list[float]:
        vec = [0.0] * EMBED_DIM
        for tok in tokenize(text):
            h = hashlib.sha256(tok.encode()).digest()
            idx = int.from_bytes(h[:4], "big") % EMBED_DIM
            sign = 1.0 if h[4] % 2 == 0 else -1.0
            vec[idx] += sign
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]


class SentenceTransformerEmbedder:
    """all-MiniLM-L6-v2 run locally (install with `pip install ".[embeddings]"`)."""

    def __init__(self, model_name: str = "all-MiniLM-L6-v2"):
        from sentence_transformers import SentenceTransformer  # lazy: heavy import

        self.model = SentenceTransformer(model_name)

    def embed(self, texts: list[str]) -> list[list[float]]:
        vecs = self.model.encode(texts, normalize_embeddings=True)
        return [list(map(float, v)) for v in vecs]


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)


def make_embedder(mode: str) -> Embedder:
    return SentenceTransformerEmbedder() if mode == "real" else MockEmbedder()
