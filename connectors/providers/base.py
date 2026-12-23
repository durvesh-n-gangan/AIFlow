"""Connector plugin base. New providers = one self-contained module that
subclasses Provider and registers itself in connectors/registry.py."""
import json
from urllib.parse import urlsplit

from config import outbound


class ProviderError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def _excerpt(resp):
    try:
        body = resp.json()
        msg = (
            body.get("error", {}).get("message")
            if isinstance(body.get("error"), dict)
            else body.get("error") or body.get("message")
        )
        if msg:
            return str(msg)[:500]
        return json.dumps(body)[:500]
    except Exception:
        return (resp.text or "")[:500]


class Provider:
    id = ""
    label = ""
    docs_url = ""
    # Form fields shown when adding a credential. `secret=True` -> encrypted.
    credential_fields = [{"key": "api_key", "label": "API key", "secret": True}]
    secret_required = True  # False: works without a key, e.g. a server on this machine
    capabilities = set()  # subset of {"chat", "embed", "vision", "image", "http"}
    chat_models = []
    embed_models = []
    image_models = []
    timeout = 90

    def api_base(self, config):
        """Base URL of this provider's API; "" when there isn't a single one."""
        return ""

    def auth_hosts(self, config):
        """Hosts that may receive this credential from HTTP blocks and agent tools:
        the user's list, else the provider's own API host. Empty means none."""
        if config.get("allowed_hosts"):
            return list(config["allowed_hosts"])
        host = urlsplit(self.api_base(config)).hostname
        return [host] if host else []

    # --- interface -----------------------------------------------------
    def chat(self, secret, config, model, messages, params):
        """messages: [{"role": "system|user|assistant", "content": str | [parts]}]
        where parts are {"type": "text", "text"} or
        {"type": "image", "media_type", "data"} (base64).
        Returns {"text": str, "usage": {"prompt_tokens", "completion_tokens"}}.
        """
        raise ProviderError(f"{self.label} does not support chat")

    def embed(self, secret, config, model, texts):
        raise ProviderError(f"{self.label} does not support embeddings")

    def generate_image(self, secret, config, model, prompt, params):
        raise ProviderError(f"{self.label} does not support image generation")

    def ping(self, secret, config):
        """Cheap connectivity/auth check. Raises ProviderError on failure."""
        raise ProviderError("ping not implemented")

    # --- helpers --------------------------------------------------------
    def _request(self, method, url, *, headers=None, json_body=None, params=None):
        try:
            resp = outbound.request(
                method, url, headers=headers, json=json_body, params=params, timeout=self.timeout,
                allowed_hosts=[urlsplit(url).hostname],  # a redirect must not carry the key elsewhere
            )
        except outbound.BlockedRequest as exc:
            raise ProviderError(f"{self.label}: {exc}") from exc
        except (outbound.RequestException, ValueError) as exc:  # ValueError: malformed base_url
            raise ProviderError(f"{self.label}: network error — {exc.__class__.__name__}") from exc
        if resp.status_code >= 400:
            raise ProviderError(f"{self.label} API error ({resp.status_code}): {_excerpt(resp)}",
                                status=resp.status_code)
        try:
            return resp.json()
        except ValueError as exc:
            raise ProviderError(f"{self.label}: non-JSON response") from exc

    def meta(self):
        return {
            "id": self.id,
            "label": self.label,
            "docs_url": self.docs_url,
            "capabilities": sorted(self.capabilities),
            "credential_fields": self.credential_fields,
            "chat_models": self.chat_models,
            "embed_models": self.embed_models,
            "image_models": self.image_models,
        }


def normalize_usage(prompt_tokens, completion_tokens):
    return {
        "prompt_tokens": int(prompt_tokens or 0),
        "completion_tokens": int(completion_tokens or 0),
    }
