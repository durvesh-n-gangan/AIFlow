import base64 as _b64

from .base import Provider, ProviderError, normalize_usage

BASE = "https://generativelanguage.googleapis.com/v1beta"


class GeminiProvider(Provider):
    id = "gemini"
    label = "Google Gemini"
    docs_url = "https://aistudio.google.com/apikey"
    capabilities = {"chat", "embed", "vision"}
    chat_models = ["gemini-2.5-flash", "gemini-2.5-pro", "gemini-2.0-flash"]
    embed_models = ["text-embedding-004", "gemini-embedding-001"]

    def api_base(self, config):
        return BASE

    @staticmethod
    def _parts(content):
        if isinstance(content, str):
            return [{"text": content}]
        parts = []
        for part in content:
            if part.get("type") == "text":
                parts.append({"text": part.get("text", "")})
            elif part.get("type") == "image":
                parts.append({"inline_data": {"mime_type": part.get("media_type", "image/png"),
                                              "data": part.get("data", "")}})
        return parts

    def chat(self, secret, config, model, messages, params):
        system_texts, contents = [], []
        for m in messages:
            if m["role"] == "system":
                c = m["content"]
                system_texts.append(c if isinstance(c, str) else " ".join(p.get("text", "") for p in c))
            else:
                contents.append({"role": "user" if m["role"] == "user" else "model",
                                 "parts": self._parts(m["content"])})
        gen_cfg = {}
        if params.get("temperature") is not None:
            gen_cfg["temperature"] = float(params["temperature"])
        if params.get("max_tokens"):
            gen_cfg["maxOutputTokens"] = int(params["max_tokens"])
        if params.get("top_p") is not None:
            gen_cfg["topP"] = float(params["top_p"])
        if params.get("json_mode"):
            gen_cfg["responseMimeType"] = "application/json"
        body = {"contents": contents or [{"role": "user", "parts": [{"text": " "}]}]}
        if system_texts:
            body["systemInstruction"] = {"parts": [{"text": "\n\n".join(system_texts)}]}
        if gen_cfg:
            body["generationConfig"] = gen_cfg
        data = self._request("POST", f"{BASE}/models/{model}:generateContent",
                             headers={"x-goog-api-key": secret, "Content-Type": "application/json"},
                             json_body=body)
        try:
            cand = data["candidates"][0]
            text = "".join(p.get("text", "") for p in cand.get("content", {}).get("parts", []))
        except (KeyError, IndexError) as exc:
            feedback = data.get("promptFeedback", {})
            raise ProviderError(f"{self.label}: no candidates returned"
                                + (f" (blockReason={feedback.get('blockReason')})" if feedback else "")) from exc
        meta = data.get("usageMetadata", {})
        return {
            "text": text,
            "usage": normalize_usage(meta.get("promptTokenCount"), meta.get("candidatesTokenCount")),
            "model": model,
        }

    def embed(self, secret, config, model, texts):
        body = {"requests": [{"model": f"models/{model}", "content": {"parts": [{"text": t}]}}
                             for t in texts]}
        data = self._request("POST", f"{BASE}/models/{model}:batchEmbedContents",
                             headers={"x-goog-api-key": secret, "Content-Type": "application/json"},
                             json_body=body)
        embeddings = data.get("embeddings", [])
        if len(embeddings) != len(texts):
            raise ProviderError(f"{self.label}: embedding count mismatch")
        return {"vectors": [e["values"] for e in embeddings],
                "usage": normalize_usage(0, 0)}

    def ping(self, secret, config):
        self._request("GET", f"{BASE}/models", headers={"x-goog-api-key": secret})
        return True


class CustomAPIProvider(Provider):
    """Generic credential for arbitrary REST services (Slack, Notion, internal
    APIs, ...). Used by the HTTP Request block and agent HTTP tools — applies
    the stored secret to outgoing requests without ever exposing it in configs."""
    id = "custom_api"
    label = "Custom API credential"
    capabilities = {"http"}
    credential_fields = [
        {"key": "api_key", "label": "Secret (token / key / password)", "secret": True},
        {"key": "auth_type", "label": "Auth type", "secret": False,
         "options": ["bearer", "header", "query", "basic"]},
        {"key": "header_name", "label": "Header / query-param name (for header/query types)",
         "secret": False},
        {"key": "basic_user", "label": "Username (for basic auth)", "secret": False},
        {"key": "allowed_hosts", "label": "Allowed hosts, comma-separated (api.example.com, *.example.com)",
         "secret": False, "list": True},
    ]

    def apply_auth(self, secret, config, headers, params):
        auth_type = (config.get("auth_type") or "bearer").lower()
        if auth_type == "bearer":
            headers["Authorization"] = f"Bearer {secret}"
        elif auth_type == "header":
            headers[config.get("header_name") or "X-API-Key"] = secret
        elif auth_type == "query":
            params[config.get("header_name") or "api_key"] = secret
        elif auth_type == "basic":
            token = _b64.b64encode(f"{config.get('basic_user', '')}:{secret}".encode()).decode()
            headers["Authorization"] = f"Basic {token}"
        return headers, params

    def ping(self, secret, config):
        return True  # nothing generic to call
