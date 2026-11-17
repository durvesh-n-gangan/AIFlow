"""Paragraph-aware character chunker with overlap, used by the knowledge base."""


def chunk_text(text, chunk_size=1200, overlap=150):
    text = (text or "").strip()
    if not text:
        return []
    if chunk_size < 100:
        chunk_size = 100
    overlap = max(0, min(overlap, chunk_size // 2))

    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    chunks, buf = [], ""
    for para in paragraphs:
        if len(para) > chunk_size:  # hard-split oversized paragraphs
            if buf:
                chunks.append(buf)
                buf = ""
            start = 0
            while start < len(para):
                end = min(start + chunk_size, len(para))
                if end < len(para):  # try to break at a sentence/space
                    window = para[start:end]
                    cut = max(window.rfind(". "), window.rfind("\n"), window.rfind(" "))
                    if cut > chunk_size // 2:
                        end = start + cut + 1
                chunks.append(para[start:end].strip())
                start = max(end - overlap, start + 1)
            continue
        candidate = (buf + "\n\n" + para).strip() if buf else para
        if len(candidate) <= chunk_size:
            buf = candidate
        else:
            chunks.append(buf)
            tail = buf[-overlap:] if overlap else ""
            buf = (tail + "\n\n" + para).strip() if tail else para
    if buf:
        chunks.append(buf)
    return [c for c in chunks if c]
