"""Text utilities: token estimation, chunking, and a small dependency-free BM25."""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Iterable

_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|\d+")


def estimate_tokens(text: str) -> int:
    """Cheap token estimate (~4 chars/token). The gateway reports real counts from API usage;
    this estimate is only used for local decisions (thresholds) and is calibrated by the gateway."""
    return (len(text) + 3) // 4


def terms(text: str) -> list[str]:
    """Lowercased identifier/number terms; splits snake_case and camelCase pieces too."""
    out: list[str] = []
    for tok in _TOKEN_RE.findall(text):
        low = tok.lower()
        out.append(low)
        parts = [p for p in re.split(r"_|(?<=[a-z])(?=[A-Z])", tok) if p]
        if len(parts) > 1:
            out.extend(p.lower() for p in parts)
    return out


def chunk_lines(text: str, lines_per_chunk: int = 40) -> list[tuple[int, int, str]]:
    """Split text into (start_line, end_line, chunk) with 1-based inclusive line numbers."""
    lines = text.splitlines()
    chunks = []
    for i in range(0, len(lines), lines_per_chunk):
        part = lines[i : i + lines_per_chunk]
        chunks.append((i + 1, i + len(part), "\n".join(part)))
    return chunks


class BM25:
    """Okapi BM25 over a fixed list of documents."""

    def __init__(self, docs: Iterable[str], k1: float = 1.5, b: float = 0.75):
        self.docs = [terms(d) for d in docs]
        self.k1, self.b = k1, b
        self.n = len(self.docs)
        self.avgdl = (sum(len(d) for d in self.docs) / self.n) if self.n else 0.0
        self.tf = [Counter(d) for d in self.docs]
        df: Counter[str] = Counter()
        for d in self.tf:
            df.update(d.keys())
        self.idf = {t: math.log(1 + (self.n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def score(self, query: str) -> list[float]:
        q = terms(query)
        scores = []
        for tf, doc in zip(self.tf, self.docs):
            dl = len(doc) or 1
            s = 0.0
            for t in q:
                f = tf.get(t)
                if not f:
                    continue
                s += self.idf[t] * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * dl / self.avgdl))
            scores.append(s)
        return scores

    def top(self, query: str, k: int) -> list[int]:
        """Indices of the k best-scoring docs (score > 0), best first; ties broken by position."""
        scores = self.score(query)
        ranked = sorted((i for i, s in enumerate(scores) if s > 0), key=lambda i: (-scores[i], i))
        return ranked[:k]
