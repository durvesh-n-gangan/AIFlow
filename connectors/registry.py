"""Plugin registry for provider connectors. Adding a provider = write one
module under connectors/providers/ and list its class here."""
from collections import OrderedDict

from .providers.anthropic import AnthropicProvider
from .providers.base import Provider, ProviderError  # noqa: F401 (re-export)
from .providers.gemini import CustomAPIProvider, GeminiProvider
from .providers.openai import (
    GroqProvider,
    HuggingFaceProvider,
    MistralProvider,
    OllamaProvider,
    OpenAICompatibleProvider,
    OpenAIProvider,
    OpenRouterProvider,
    TogetherProvider,
)

_PROVIDER_CLASSES = [
    OpenAIProvider,
    AnthropicProvider,
    GeminiProvider,
    GroqProvider,
    MistralProvider,
    OpenRouterProvider,
    TogetherProvider,
    HuggingFaceProvider,
    OllamaProvider,
    OpenAICompatibleProvider,
    CustomAPIProvider,
]

PROVIDERS = OrderedDict((cls.id, cls()) for cls in _PROVIDER_CLASSES)


def get_provider(provider_id) -> Provider:
    try:
        return PROVIDERS[provider_id]
    except KeyError:
        raise ProviderError(f"Unknown provider: {provider_id!r}")


def providers_meta():
    return [p.meta() for p in PROVIDERS.values()]
