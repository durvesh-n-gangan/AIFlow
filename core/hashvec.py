"""Built-in embedding fallback: signed feature hashing over word unigrams+bigrams.

Not semantic like a transformer model — it behaves like a fast lexical
similarity (BM25-ish) — but it lets RAG work with zero API keys and zero heavy
dependencies. Knowledge bases can instead use API embeddings via a connected
provider credential.
"""
import hashlib
import re

import numpy as np

DIM = 512
_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _tokens(text):
    toks = _TOKEN_RE.findall(text.lower())
    return toks + [f"{a}_{b}" for a, b in zip(toks, toks[1:])]


def embed_one(text):
    vec = np.zeros(DIM, dtype=np.float32)
    for tok in _tokens(text or ""):
        h = hashlib.blake2b(tok.encode("utf-8"), digest_size=8).digest()
        idx = int.from_bytes(h[:4], "little") % DIM
        sign = 1.0 if h[4] % 2 == 0 else -1.0
        vec[idx] += sign
    norm = np.linalg.norm(vec)
    return vec / norm if norm > 0 else vec


def embed(texts):
    return np.stack([embed_one(t) for t in texts]) if texts else np.zeros((0, DIM), dtype=np.float32)


def cosine_top_k(query_vec, matrix, k=5):
    """matrix rows are assumed L2-normalised float32; query is normalised here."""
    if matrix.shape[0] == 0:
        return []
    q = np.asarray(query_vec, dtype=np.float32)
    qn = np.linalg.norm(q)
    if qn > 0:
        q = q / qn
    scores = matrix @ q
    k = min(k, len(scores))
    idx = np.argpartition(-scores, k - 1)[:k]
    idx = idx[np.argsort(-scores[idx])]
    return [(int(i), float(scores[i])) for i in idx]


def normalise_rows(matrix):
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return (matrix / norms).astype(np.float32)
