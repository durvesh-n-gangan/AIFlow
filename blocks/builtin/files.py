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
        if not file_value:
            raise BlockError("Wire a file input (from an Input block file field) into this block.")
        from knowledge_base.extractors import extract_text

        path, name, _ = ctx.open_file(file_value)
        try:
            text = extract_text(path, filename=name)
        except Exception as exc:
            raise BlockError(f"Could not read “{name}”: {exc}")
        limit = int(ctx.config.get("max_chars") or 200000)
        truncated = len(text) > limit
        ctx.log(f"Extracted {len(text)} chars from {name}" + (" (truncated)" if truncated else ""))
        return {"text": text[:limit], "meta": {"name": name, "chars": len(text), "truncated": truncated}}
