from .base import Provider, ProviderError, normalize_usage


def _to_openai_content(content):
    if isinstance(content, str):
        return content
    parts = []
    for part in content:
        if part.get("type") == "text":
            parts.append({"type": "text", "text": part.get("text", "")})
        elif part.get("type") == "image":
            parts.append({
                "type": "image_url",
                "image_url": {"url": f"data:{part.get('media_type', 'image/png')};base64,{part.get('data', '')}"},
            })
    return parts


class OpenAIProvider(Provider):
    id = "openai"
    label = "OpenAI"
    docs_url = "https://platform.openai.com/api-keys"
    capabilities = {"chat", "embed", "vision", "image"}
    chat_models = ["gpt-4.1", "gpt-4.1-mini", "gpt-4o", "gpt-4o-mini", "o4-mini"]
    embed_models = ["text-embedding-3-small", "text-embedding-3-large"]
    image_models = ["gpt-image-1", "dall-e-3"]
    default_base_url = "https://api.openai.com/v1"
    credential_fields = [{"key": "api_key", "label": "API key", "secret": True}]

    def _base(self, config):
        return (config.get("base_url") or self.default_base_url).rstrip("/")

    def api_base(self, config):
        return config.get("base_url") or self.default_base_url

    def _headers(self, secret, config):
        headers = {"Content-Type": "application/json"}
        if secret:
            headers["Authorization"] = f"Bearer {secret}"
        if config.get("organization"):
            headers["OpenAI-Organization"] = config["organization"]
        return headers

    def chat(self, secret, config, model, messages, params):
        body = {
            "model": model,
            "messages": [{"role": m["role"], "content": _to_openai_content(m["content"])} for m in messages],
        }
        if params.get("temperature") is not None:
            body["temperature"] = float(params["temperature"])
        if params.get("max_tokens"):
            body["max_tokens"] = int(params["max_tokens"])
        if params.get("top_p") is not None:
            body["top_p"] = float(params["top_p"])
        if params.get("stop"):
            body["stop"] = params["stop"]
        if params.get("json_mode"):
            body["response_format"] = {"type": "json_object"}
        data = self._request("POST", f"{self._base(config)}/chat/completions",
                             headers=self._headers(secret, config), json_body=body)
        try:
            text = data["choices"][0]["message"].get("content") or ""
        except (KeyError, IndexError) as exc:
            raise ProviderError(f"{self.label}: unexpected response shape") from exc
        usage = data.get("usage", {})
        return {
            "text": text,
            "usage": normalize_usage(usage.get("prompt_tokens"), usage.get("completion_tokens")),
            "model": data.get("model", model),
        }

    def embed(self, secret, config, model, texts):
        data = self._request("POST", f"{self._base(config)}/embeddings",
                             headers=self._headers(secret, config),
                             json_body={"model": model, "input": texts})
        rows = sorted(data.get("data", []), key=lambda r: r.get("index", 0))
        if len(rows) != len(texts):
            raise ProviderError(f"{self.label}: embedding count mismatch")
        usage = data.get("usage", {})
        return {
            "vectors": [r["embedding"] for r in rows],
            "usage": normalize_usage(usage.get("prompt_tokens"), 0),
        }

    def generate_image(self, secret, config, model, prompt, params):
        body = {"model": model, "prompt": prompt, "n": 1,
                "size": params.get("size") or "1024x1024"}
        # gpt-image-1 returns b64 by default; dall-e needs the flag.
        if model.startswith("dall-e"):
            body["response_format"] = "b64_json"
        data = self._request("POST", f"{self._base(config)}/images/generations",
                             headers=self._headers(secret, config), json_body=body)
        try:
            item = data["data"][0]
        except (KeyError, IndexError) as exc:
            raise ProviderError(f"{self.label}: unexpected image response") from exc
        if "b64_json" not in item:
            raise ProviderError(f"{self.label}: image response missing b64 data")
        return {"b64": item["b64_json"], "mime": "image/png"}

    def ping(self, secret, config):
        self._request("GET", f"{self._base(config)}/models", headers=self._headers(secret, config))
        return True


class OpenAICompatibleProvider(OpenAIProvider):
    """Any OpenAI-compatible endpoint: vLLM, LM Studio, LiteLLM proxies, etc."""
    id = "openai_compatible"
    label = "OpenAI-compatible"
    docs_url = ""
    capabilities = {"chat", "embed"}
    chat_models = []
    embed_models = []
    image_models = []
    credential_fields = [
        {"key": "api_key", "label": "API key (use 'none' if the server needs none)", "secret": True},
        {"key": "base_url", "label": "Base URL (e.g. http://localhost:11434/v1)", "secret": False},
    ]

    def api_base(self, config):
        return config.get("base_url") or ""

    def _base(self, config):
        base = config.get("base_url")
        if not base:
            raise ProviderError(f"{self.label}: base_url is required on the credential")
        return base.rstrip("/")


def _preset(pid, plabel, base, chat, embed=None, caps=None, docs="", secret_required=True):
    key_label = "API key" if secret_required else "API key (optional)"
    return type(
        f"{pid.title()}Provider",
        (OpenAIProvider,),
        {
            "id": pid,
            "label": plabel,
            "docs_url": docs,
            "default_base_url": base,
            "capabilities": caps or {"chat"},
            "chat_models": chat,
            "embed_models": embed or [],
            "image_models": [],
            "secret_required": secret_required,
            "credential_fields": [{"key": "api_key", "label": key_label, "secret": True}],
        },
    )


GroqProvider = _preset("groq", "Groq", "https://api.groq.com/openai/v1",
                       ["llama-3.3-70b-versatile", "llama-3.1-8b-instant", "mixtral-8x7b-32768"],
                       docs="https://console.groq.com/keys")
MistralProvider = _preset("mistral", "Mistral", "https://api.mistral.ai/v1",
                          ["mistral-large-latest", "mistral-small-latest", "open-mistral-nemo"],
                          embed=["mistral-embed"], caps={"chat", "embed"},
                          docs="https://console.mistral.ai/api-keys/")
OpenRouterProvider = _preset("openrouter", "OpenRouter", "https://openrouter.ai/api/v1",
                             ["openrouter/auto", "anthropic/claude-sonnet-4", "openai/gpt-4o",
                              "google/gemini-2.5-flash", "meta-llama/llama-3.3-70b-instruct"],
                             docs="https://openrouter.ai/keys")
TogetherProvider = _preset("together", "Together AI", "https://api.together.xyz/v1",
                           ["meta-llama/Llama-3.3-70B-Instruct-Turbo", "Qwen/Qwen2.5-72B-Instruct-Turbo"],
                           docs="https://api.together.ai/settings/api-keys")
HuggingFaceProvider = _preset("huggingface", "Hugging Face (Inference)", "https://router.huggingface.co/v1",
                              ["meta-llama/Llama-3.3-70B-Instruct", "Qwen/Qwen2.5-72B-Instruct"],
                              docs="https://huggingface.co/settings/tokens")
OllamaProvider = _preset("ollama", "Ollama (local)", "http://localhost:11434/v1",
                         ["llama3.2", "qwen2.5", "mistral"], caps={"chat", "embed"},
                         secret_required=False)
