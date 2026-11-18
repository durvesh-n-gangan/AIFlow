"""Embedding dispatch for a knowledge base."""
from __future__ import annotations

import numpy as np

from core import hashvec


def embed_texts(kb, texts: list[str], on_usage=None) -> np.ndarray:
    """Return an (n, dim) float32 L2-normalised matrix for ``texts``."""
    if not texts:
        return np.zeros((0, kb.dim or hashvec.DIM), dtype=np.float32)

    if kb.embedder == "api":
        return _api_embed(kb, texts, on_usage)

    # builtin: deterministic offline hash vectors — no key needed, fine for
    # demos/small corpora, noticeably weaker than real embeddings.
    return hashvec.embed(texts)


def _api_embed(kb, texts, on_usage=None):
    from connectors.registry import get_provider

    cred = kb.credential
    if cred is None:
        raise RuntimeError("This knowledge base uses API embeddings but its "
                           "credential was removed. Pick one in KB settings.")
    provider = get_provider(cred.provider)
    if "embed" not in getattr(provider, "capabilities", []):
        raise RuntimeError(f"Provider “{cred.provider}” has no embedding support.")
    model = kb.embed_model or (provider.embed_models[0] if provider.embed_models else "")
    if not model:
        raise RuntimeError("Set an embedding model on this knowledge base.")

    result = provider.embed(cred.secret, cred.config or {}, model, list(texts))
    usage = result.get("usage") or {}
    if usage and on_usage is not None:  # inside a run: the engine attributes + gates it
        on_usage(cred.provider, model, usage, cred.id)
    elif usage:
        try:  # ingestion happens outside runs — record with run=None
            from usage.services import record_usage

            record_usage(kb.user, None, None, cred.id, cred.provider, model,
                         "kb_embed", usage)
        except Exception:  # noqa: BLE001 — tracking must never break ingestion
            pass
    matrix = np.asarray(result["vectors"], dtype=np.float32)
    if matrix.ndim != 2 or matrix.shape[0] != len(texts):
        raise RuntimeError("Provider returned a malformed embedding batch.")
    matrix = hashvec.normalise_rows(matrix)

    if kb.dim != matrix.shape[1]:
        kb.dim = int(matrix.shape[1])
        kb.save(update_fields=["dim"])
    return matrix
