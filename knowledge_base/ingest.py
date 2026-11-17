"""Document ingestion + retrieval."""
from __future__ import annotations

import numpy as np

from core.textsplit import chunk_text

from .embedders import embed_texts
from .extractors import extract_text, fetch_url
from .models import Chunk, Document

BATCH = 32


def process_document(doc_id: int):
    doc = Document.objects.select_related("kb", "kb__credential").filter(id=doc_id).first()
    if doc is None:
        return
    kb = doc.kb
    doc.status, doc.error = "processing", ""
    doc.save(update_fields=["status", "error"])
    try:
        text = _load_text(doc)
        pieces = chunk_text(text, chunk_size=kb.chunk_size, overlap=kb.chunk_overlap)
        if not pieces:
            raise ValueError("No text could be extracted from this source.")

        doc.chunks.all().delete()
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
        Chunk.objects.bulk_create(rows, batch_size=200)

        doc.status, doc.chunk_count = "ready", len(rows)
        doc.save(update_fields=["status", "chunk_count"])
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


def search(kb, query: str, top_k: int = 4, min_score: float = 0.0):
    """Cosine search over all chunks of one KB.

    Returns [{text, score, document, document_id, index}, ...] best-first.
    """
    from core.hashvec import cosine_top_k

    qvec = embed_texts(kb, [query])[0]
    expected = qvec.shape[0] * 4  # float32 bytes — skips stale-dim vectors

    rows = list(
        kb.chunks.select_related("document")
        .values_list("text", "vector", "document__title", "document_id", "index")
    )
    rows = [r for r in rows if len(r[1]) == expected]
    if not rows:
        return []

    matrix = np.vstack([np.frombuffer(r[1], dtype=np.float32) for r in rows])
    hits = []
    for i, score in cosine_top_k(qvec, matrix, k=max(1, int(top_k))):
        if score < min_score:
            continue
        text, _, title, doc_id, idx = rows[i]
        hits.append({
            "text": text,
            "score": round(score, 4),
            "document": title or f"Document {doc_id}",
            "document_id": doc_id,
            "index": idx,
        })
    return hits
