"""Vector search backends.

``NumpyStore`` (default) keeps each knowledge base's chunk matrix in a small
per-process LRU cache keyed by ``(kb_id, created_at, index_version, dim)``, so
repeated searches skip the chunk read and the ``np.vstack``. ``index_version``
is bumped on every ingest and document delete, which changes the key. Swap in another backend (e.g. pgvector) by
implementing ``search(kb, query_vec, top_k, min_score)`` and pointing
``AIFLOW["VECTOR_STORE"]`` at it.
"""
from __future__ import annotations

from collections import OrderedDict
from threading import Lock

import numpy as np

from core.hashvec import cosine_top_k

_CACHE: "OrderedDict[tuple, tuple]" = OrderedDict()
_LOCK = Lock()
MAX_ENTRIES = 16


def clear_cache():
    with _LOCK:
        _CACHE.clear()


class NumpyStore:
    def _key(self, kb, dim):
        # index_version changes on every ingest/delete; created_at guards against
        # SQLite reusing the id of a deleted knowledge base.
        version = type(kb).objects.filter(pk=kb.pk).values_list("index_version", flat=True).first()
        return (kb.id, kb.created_at, version, dim)

    def _build(self, kb):
        return list(kb.chunks.values_list("text", "vector", "document__title", "document_id", "index"))

    def _matrix(self, kb, dim):
        key = self._key(kb, dim)
        with _LOCK:
            if key in _CACHE:
                _CACHE.move_to_end(key)
                return _CACHE[key]
        expected = dim * 4  # float32 bytes — skips stale-dimension vectors
        rows = [r for r in self._build(kb) if len(r[1]) == expected]
        matrix = (np.vstack([np.frombuffer(r[1], dtype=np.float32) for r in rows])
                  if rows else np.zeros((0, dim), dtype=np.float32))
        meta = [(text, title, doc_id, idx) for text, _, title, doc_id, idx in rows]
        with _LOCK:
            _CACHE[key] = (matrix, meta)
            while len(_CACHE) > MAX_ENTRIES:
                _CACHE.popitem(last=False)
        return matrix, meta

    def search(self, kb, query_vec, top_k=4, min_score=0.0):
        matrix, meta = self._matrix(kb, int(query_vec.shape[0]))
        hits = []
        for i, score in cosine_top_k(query_vec, matrix, k=max(1, int(top_k))):
            if score < min_score:
                continue
            text, title, doc_id, idx = meta[i]
            hits.append({"text": text, "score": round(score, 4), "document": title or f"Document {doc_id}",
                         "document_id": doc_id, "index": idx})
        return hits


_DEFAULT = NumpyStore()


def get_store():
    """The configured backend: ``AIFLOW["VECTOR_STORE"]`` is a dotted path to a
    class with ``search(kb, query_vec, top_k, min_score)``; unset = NumpyStore."""
    from django.conf import settings
    from django.utils.module_loading import import_string

    path = settings.AIFLOW.get("VECTOR_STORE")
    return import_string(path)() if path else _DEFAULT
