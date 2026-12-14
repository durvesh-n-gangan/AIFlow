from .base import Provider, ProviderError, normalize_usage

API_URL = "https://api.anthropic.com/v1/messages"
API_VERSION = "2023-06-01"


def _to_anthropic_content(content):
    if isinstance(content, str):
        return content
    parts = []
    for part in content:
        if part.get("type") == "text":
            parts.append({"type": "text", "text": part.get("text", "")})
        elif part.get("type") == "image":
            parts.append({
                "type": "image",
                "source": {"type": "base64",
                           "media_type": part.get("media_type", "image/png"),
                           "data": part.get("data", "")},
            })
    return parts


class AnthropicProvider(Provider):
    id = "anthropic"
    label = "Anthropic"
    docs_url = "https://console.anthropic.com/settings/keys"
    capabilities = {"chat", "vision"}
    chat_models = ["claude-sonnet-4-5", "claude-opus-4-1", "claude-haiku-4-5", "claude-3-5-haiku-latest"]

    def api_base(self, config):
        return API_URL

    def _headers(self, secret):
        return {
            "x-api-key": secret,
            "anthropic-version": API_VERSION,
            "Content-Type": "application/json",
        }

    def chat(self, secret, config, model, messages, params):
        system_parts, convo = [], []
        for m in messages:
            if m["role"] == "system":
                content = m["content"]
                system_parts.append(content if isinstance(content, str)
                                    else " ".join(p.get("text", "") for p in content))
            else:
                convo.append({"role": m["role"], "content": _to_anthropic_content(m["content"])})
        if not convo:
            convo = [{"role": "user", "content": " "}]
        body = {
            "model": model,
            "max_tokens": int(params.get("max_tokens") or 1024),
            "messages": convo,
        }
        if system_parts:
            body["system"] = "\n\n".join(system_parts)
        if params.get("temperature") is not None:
            body["temperature"] = float(params["temperature"])
        if params.get("top_p") is not None:
            body["top_p"] = float(params["top_p"])
        if params.get("stop"):
            body["stop_sequences"] = params["stop"] if isinstance(params["stop"], list) else [params["stop"]]
        data = self._request("POST", API_URL, headers=self._headers(secret), json_body=body)
        text = "".join(block.get("text", "") for block in data.get("content", [])
                       if block.get("type") == "text")
        usage = data.get("usage", {})
        return {
            "text": text,
            "usage": normalize_usage(usage.get("input_tokens"), usage.get("output_tokens")),
            "model": data.get("model", model),
        }

    def ping(self, secret, config):
        try:
            self._request("POST", API_URL, headers=self._headers(secret),
                          json_body={"model": self.chat_models[0], "max_tokens": 1,
                                     "messages": [{"role": "user", "content": "ping"}]})
        except ProviderError as exc:
            if exc.status in (401, 403):
                raise
            # Model-name errors etc. still prove the key authenticates.
            if exc.status and exc.status < 500 and exc.status != 429:
                return True
            raise
        return True
