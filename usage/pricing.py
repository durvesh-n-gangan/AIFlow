"""Cost estimation. EDIT ME.

Prices are USD per **million** tokens (input, output) and go stale fast —
they're estimates for budgeting, not billing. Longest matching prefix wins,
case-insensitive, so "gpt-4o-mini" beats "gpt-4o" for gpt-4o-mini-2024…
Unknown models cost ``None`` (tracked tokens, no dollar figure).
"""
from __future__ import annotations

PRICING: dict[str, tuple[float, float]] = {
    # OpenAI
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
    "gpt-4.1-nano": (0.10, 0.40),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4.1": (2.00, 8.00),
    "o4-mini": (1.10, 4.40),
    "o3": (2.00, 8.00),
    # Anthropic
    "claude-opus": (15.00, 75.00),
    "claude-sonnet": (3.00, 15.00),
    "claude-haiku": (0.80, 4.00),
    "claude-3-5-haiku": (0.80, 4.00),
    "claude-3-7-sonnet": (3.00, 15.00),
    # Google
    "gemini-2.5-pro": (1.25, 10.00),
    "gemini-2.5-flash-lite": (0.10, 0.40),
    "gemini-2.5-flash": (0.30, 2.50),
    "gemini-2.0-flash": (0.10, 0.40),
    # Open-weights hosts (rough blended rates)
    "llama-3.3": (0.50, 0.80),
    "llama": (0.40, 0.60),
    "mixtral": (0.50, 0.70),
    "mistral-large": (2.00, 6.00),
    "mistral": (0.40, 2.00),
    "qwen": (0.40, 1.20),
    "deepseek": (0.30, 1.20),
    # Embeddings (output price unused)
    "text-embedding-3-small": (0.02, 0.0),
    "text-embedding-3-large": (0.13, 0.0),
    "voyage": (0.10, 0.0),
}


def estimate(model: str, prompt_tokens: int, completion_tokens: int):
    """USD cost for a call, or None if the model isn't in the table."""
    if not model:
        return None
    needle = model.lower()
    best = None
    for prefix in PRICING:
        if needle.startswith(prefix) and (best is None or len(prefix) > len(best)):
            best = prefix
    if best is None:
        return None
    rate_in, rate_out = PRICING[best]
    return (prompt_tokens * rate_in + completion_tokens * rate_out) / 1_000_000.0
