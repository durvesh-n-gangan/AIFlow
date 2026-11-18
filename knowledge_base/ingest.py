"""Document ingestion + retrieval."""
from __future__ import annotations

import numpy as np
from django.db import transaction

from core.textsplit import chunk_text

from .embedders import embed_texts
from .extractors import extract_text, fetch_url
from .models import Chunk, Document, bump_index_version

BATCH = 32


def process_document(doc_id: int):
    doc = Document.objects.select_related("kb", "kb__credential").filter(id=doc_id).first()
    if doc is None:
        return
    kb = doc.kb
    doc.status, doc.error = "processing", ""
    doc.save(update_fields=["status", "error"])
    try:
        if kb.embedder == "api":
            from usage.services import account_budget_exhausted

            if account_budget_exhausted(kb.user):
                raise ValueError("Monthly account budget exhausted — ingestion paused. Raise the budget "
                                 "under Usage, then re-index this document.")
        text = _load_text(doc)
        pieces = chunk_text(text, chunk_size=kb.chunk_size, overlap=kb.chunk_overlap)
        if not pieces:
            raise ValueError("No text could be extracted from this source.")

        # Embed everything first; only then swap the chunks atomically, so a
        # failed re-index keeps the previous chunks searchable.
        rows, index = [], 0
        for start in range(0, len(pieces), BATCH):
            batch = pieces[start:start + BATCH]
            matrix = embed_texts(kb, batch)
            for piece, vec in zip(batch, matrix):
                rows.append(Chunk(
                    kb=kb, document=doc, index=index, text=piece,
                    vector=np.asarray(vec, dtype=np.float32).tobytes(),
                    char_len=len(piece),
                ))
                index += 1
        with transaction.atomic():
            doc.chunks.all().delete()
            Chunk.objects.bulk_create(rows, batch_size=200)
            doc.status, doc.chunk_count = "ready", len(rows)
            doc.save(update_fields=["status", "chunk_count"])
            bump_index_version(kb.id)
    except Exception as exc:  # noqa: BLE001 — surface in UI rather than crash worker
        doc.status, doc.error = "error", str(exc)[:2000]
        doc.save(update_fields=["status", "error"])


def _load_text(doc: Document) -> str:
    if doc.source_type == "url":
        return fetch_url(doc.url)
    if doc.source_type == "text":
        return doc.text
    if not doc.file:
        raise ValueError("Document has no file attached.")
    return extract_text(doc.file.path, filename=doc.title or doc.file.name)


def search(kb, query: str, top_k: int = 4, min_score: float = 0.0, on_usage=None):
    """Cosine search over all chunks of one KB.

    Returns [{text, score, document, document_id, index}, ...] best-first.
    ``on_usage`` receives the query-embedding usage when it is a paid call.
    """
    from .vector_store import get_store

    qvec = embed_texts(kb, [query], on_usage=on_usage)[0]
    return get_store().search(kb, qvec, top_k=top_k, min_score=min_score)
