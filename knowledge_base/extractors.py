"""Plain-text extraction. Deliberately dependency-light: pypdf for PDFs,
python-docx if installed, stdlib for everything else."""
from __future__ import annotations

import json
import re


def extract_text(path: str, filename: str | None = None) -> str:
    name = (filename or str(path)).lower()
    ext = name.rsplit(".", 1)[-1] if "." in name else ""

    if ext == "pdf":
        return _pdf(path)
    if ext == "docx":
        return _docx(path)
    if ext == "json":
        with open(path, "r", encoding="utf-8", errors="ignore") as fh:
            try:
                return json.dumps(json.load(fh), indent=2, ensure_ascii=False)
            except ValueError:
                fh.seek(0)
                return fh.read()
    # txt, md, csv, html, code, anything texty
    with open(path, "r", encoding="utf-8", errors="ignore") as fh:
        text = fh.read()
    if ext in ("html", "htm"):
        text = _strip_html(text)
    return text


def _pdf(path):
    from pypdf import PdfReader

    reader = PdfReader(path)
    pages = []
    for page in reader.pages:
        try:
            pages.append(page.extract_text() or "")
        except Exception:  # noqa: BLE001 — skip unreadable pages
            pages.append("")
    return "\n\n".join(pages)


def _docx(path):
    try:
        import docx  # python-docx, optional
    except ImportError as exc:
        raise RuntimeError(
            "Reading .docx requires python-docx — pip install python-docx") from exc
    document = docx.Document(path)
    return "\n".join(p.text for p in document.paragraphs)


def fetch_url(url: str) -> str:
    from config import outbound

    resp = outbound.request("GET", url, timeout=30, headers={"User-Agent": "aiflow/1.0"})
    resp.raise_for_status()
    ctype = resp.headers.get("content-type", "")
    if "html" in ctype or resp.text[:200].lstrip().startswith("<"):
        return _strip_html(resp.text)
    return resp.text


def _strip_html(html: str) -> str:
    html = re.sub(r"(?is)<(script|style|noscript|head)[^>]*>.*?</\1>", " ", html)
    html = re.sub(r"(?is)<br\s*/?>|</p>|</div>|</li>|</h[1-6]>", "\n", html)
    text = re.sub(r"(?s)<[^>]+>", " ", html)
    text = text.replace("&nbsp;", " ").replace("&amp;", "&") \
               .replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"') \
               .replace("&#39;", "'")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n\s*\n+", "\n\n", text)
    return text.strip()
