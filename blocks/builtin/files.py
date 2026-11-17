from ..base import Block, cfg, inp, outp, register
from ..context import BlockError


@register
class FileTextBlock(Block):
    key = "file_text"
    label = "File → Text"
    category = "Data"
    description = "Extract plain text from an uploaded file (PDF, DOCX, TXT, MD, CSV, JSON)."
    icon = "⎘"
    inputs = [inp("file", "file")]
    outputs = [outp("text", "text"), outp("meta", "json")]
    config = [
        cfg("max_chars", "number", "Max characters", default=200000, min=1000),
    ]

    def run(self, ctx):
        file_value = ctx.inputs.get("file")
        if not isinstance(file_value, dict) or not file_value.get("path"):
            raise BlockError("Wire a file input (from an Input block file field) into this block.")
        from django.conf import settings

        from knowledge_base.extractors import extract_text

        path = file_value["path"]
        full = path if str(path).startswith("/") else str(settings.MEDIA_ROOT / path)
        name = file_value.get("name") or str(path).rsplit("/", 1)[-1]
        try:
            text = extract_text(full, filename=name)
        except Exception as exc:
            raise BlockError(f"Could not read “{name}”: {exc}")
        limit = int(ctx.config.get("max_chars") or 200000)
        truncated = len(text) > limit
        ctx.log(f"Extracted {len(text)} chars from {name}" + (" (truncated)" if truncated else ""))
        return {"text": text[:limit], "meta": {"name": name, "chars": len(text), "truncated": truncated}}
