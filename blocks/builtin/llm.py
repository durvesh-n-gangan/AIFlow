import base64
import json
import uuid

from ..base import Block, cfg, inp, outp, register
from ..context import BlockError, PauseExecution


def _strip_fences(text):
    text = (text or "").strip()
    if text.startswith("```"):
        first_nl = text.find("\n")
        if first_nl != -1:
            text = text[first_nl + 1:]
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3]
    return text.strip()


def parse_json_loose(text):
    text = _strip_fences(text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except json.JSONDecodeError:
                pass
    return None


def _image_to_part(value):
    """Accepts a file dict ({path,name,mime}) or raw b64 string -> vision part."""
    if isinstance(value, dict) and value.get("path"):
        from django.conf import settings

        path = value["path"]
        full = path if path.startswith("/") else str(settings.MEDIA_ROOT / path)
        with open(full, "rb") as fh:
            data = base64.b64encode(fh.read()).decode()
        return {"type": "image", "media_type": value.get("mime") or "image/png", "data": data}
    if isinstance(value, str) and len(value) > 100:
        return {"type": "image", "media_type": "image/png", "data": value}
    raise BlockError("Image input must be a file or base64 string.")


@register
class LLMBlock(Block):
    key = "llm"
    label = "LLM"
    category = "AI"
    description = "Call any connected model with a prompt template. Supports vision input and JSON mode."
    icon = "✦"
    inputs = [
        inp("prompt", "text", required=False),
        inp("context", "any", required=False, many=True),
        inp("image", "file", required=False),
    ]
    outputs = [outp("text", "text"), outp("json", "json")]
    config = [
        cfg("credential", "credential", "Credential", required=True, capability="chat"),
        cfg("model", "model", "Model", required=False, capability="chat",
            help="Leave blank to use your default model from Settings."),
        cfg("system", "textarea", "System prompt", rows=3),
        cfg("prompt", "textarea", "Prompt", rows=6, required=False,
            placeholder="Summarize: {{input.prompt}}",
            help="Use {{input.<port>}}, {{trigger.<key>}} and {{variable}} references. "
                 "If blank, the wired-in prompt is used directly."),
        cfg("temperature", "number", "Temperature", default=0.7, min=0, max=2, step=0.1),
        cfg("max_tokens", "number", "Max tokens", default=1024, min=1),
        cfg("json_mode", "checkbox", "JSON mode", default=False,
            help="Ask the model for JSON and parse it into the json output."),
    ]

    def run(self, ctx):
        prompt = ctx.conf("prompt") or ctx.inputs.get("prompt")
        if not prompt:
            raise BlockError("No prompt: set one in the block or wire one into the prompt port.")
        contexts = ctx.inputs.get("context")
        if contexts:
            if not isinstance(contexts, list):
                contexts = [contexts]
            joined = "\n\n".join(_stringify(c) for c in contexts if c is not None)
            if joined:
                prompt = f"{prompt}\n\nContext:\n{joined}"

        content = prompt
        image = ctx.inputs.get("image")
        if image:
            content = [{"type": "text", "text": prompt}, _image_to_part(image)]

        messages = []
        system = ctx.conf("system")
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": content})

        params = {
            "temperature": _num(ctx.config.get("temperature"), 0.7),
            "max_tokens": int(_num(ctx.config.get("max_tokens"), 1024)),
        }
        if ctx.config.get("json_mode"):
            params["json_mode"] = True

        result = ctx.llm(ctx.config.get("credential"), ctx.config.get("model"), messages, params)
        text = result.get("text") or ""
        parsed = parse_json_loose(text) if ctx.config.get("json_mode") else None
        return {"text": text, "json": parsed}


@register
class PromptTemplateBlock(Block):
    key = "prompt_template"
    label = "Prompt Template"
    category = "AI"
    description = "Build a reusable prompt with {{variable}} interpolation; feed it into LLM/Agent blocks."
    icon = "“"
    inputs = [inp("value", "any", required=False, many=True)]
    outputs = [outp("text", "text")]
    config = [
        cfg("template", "textarea", "Template", required=True, rows=8,
            placeholder="You are…\n\nTask: {{input.value}}\nTone: {{tone}}"),
    ]

    def run(self, ctx):
        return {"text": ctx.render(ctx.require("template"))}


@register
class ModelCompareBlock(Block):
    key = "model_compare"
    label = "Model Compare"
    category = "AI"
    description = "Send one prompt to several models side-by-side — handy for evals and picking a model."
    icon = "⇄"
    inputs = [inp("prompt", "text", required=False)]
    outputs = [outp("results", "json"), outp("texts", "list")]
    config = [
        cfg("prompt", "textarea", "Prompt", rows=4),
        cfg("system", "textarea", "System prompt", rows=2),
        cfg("models", "json", "Models", default=[{"credential": None, "model": "", "label": ""}],
            help='List of {"credential": id, "model": "name", "label": "optional"} entries.'),
        cfg("temperature", "number", "Temperature", default=0.7, min=0, max=2, step=0.1),
        cfg("max_tokens", "number", "Max tokens", default=1024, min=1),
    ]

    def run(self, ctx):
        prompt = ctx.conf("prompt") or ctx.inputs.get("prompt")
        if not prompt:
            raise BlockError("No prompt provided.")
        entries = ctx.config.get("models") or []
        entries = [e for e in entries if e.get("credential") and e.get("model")]
        if not entries:
            raise BlockError("Add at least one {credential, model} entry to compare.")
        messages = []
        system = ctx.conf("system")
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        params = {
            "temperature": _num(ctx.config.get("temperature"), 0.7),
            "max_tokens": int(_num(ctx.config.get("max_tokens"), 1024)),
        }
        results = []
        for entry in entries:
            label = entry.get("label") or entry.get("model")
            try:
                res = ctx.llm(entry["credential"], entry["model"], messages, dict(params))
                results.append({
                    "label": label,
                    "provider": res.get("provider"),
                    "model": res.get("model"),
                    "text": res.get("text") or "",
                    "usage": res.get("usage") or {},
                })
            except PauseExecution:
                raise  # budget gate: pause the run instead of recording an "error"
            except Exception as exc:  # keep comparing the rest
                ctx.log(f"{label}: {exc}")
                results.append({"label": label, "error": str(exc)})
        return {"results": results, "texts": [r.get("text", "") for r in results]}


@register
class ImageGenerateBlock(Block):
    key = "image_generate"
    label = "Generate Image"
    category = "AI"
    description = "Generate an image from a prompt (providers with image support, e.g. OpenAI)."
    icon = "◫"
    inputs = [inp("prompt", "text", required=False)]
    outputs = [outp("image", "file"), outp("url", "text")]
    config = [
        cfg("credential", "credential", "Credential", required=True, capability="image"),
        cfg("model", "model", "Model", capability="image", placeholder="gpt-image-1"),
        cfg("prompt", "textarea", "Prompt", rows=4),
        cfg("size", "select", "Size", default="1024x1024",
            options=[{"value": s, "label": s} for s in ("1024x1024", "1536x1024", "1024x1536")]),
    ]

    def run(self, ctx):
        prompt = ctx.conf("prompt") or ctx.inputs.get("prompt")
        if not prompt:
            raise BlockError("No prompt provided.")
        result = ctx.image(ctx.config.get("credential"), ctx.config.get("model") or "gpt-image-1",
                           prompt, {"size": ctx.config.get("size") or "1024x1024"})
        b64 = result.get("b64")
        if not b64:
            return {"image": None, "url": result.get("url")}
        from django.conf import settings

        rel = f"generated/{uuid.uuid4().hex}.png"
        full = settings.MEDIA_ROOT / rel
        full.parent.mkdir(parents=True, exist_ok=True)
        with open(full, "wb") as fh:
            fh.write(base64.b64decode(b64))
        file_value = {"path": rel, "name": rel.split("/")[-1], "mime": "image/png",
                      "url": settings.MEDIA_URL + rel}
        return {"image": file_value, "url": file_value["url"]}


def _stringify(value):
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except Exception:
        return str(value)


def _num(value, default):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default
