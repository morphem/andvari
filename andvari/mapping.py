"""Lookup tables for billing providers and modes.

Edit these tables, not the code that uses them.
"""

# Model-name prefix -> provider. The first match wins.
# glm-* models reach us through the OpenCode Go plan, so the provider is the
# route that bills them ("opencode-go"); the model maker is Zhipu.
PROVIDER_BY_PREFIX: list[tuple[str, str]] = [
    ("claude-", "anthropic"),
    ("gpt-", "openai"),
    ("glm-", "opencode-go"),
    ("gemini-", "google"),
]

# The billing provider can differ from the model maker.
PROVIDER_BY_SOURCE = {"antigravity": "google"}

# (source, provider) -> billing mode: api | subscription | free | credit | unknown.
# "*" as provider matches every provider of that source.
BILLING_MODE: dict[tuple[str, str], str] = {
    ("claude", "*"): "subscription",       # Claude Pro plan
    ("codex", "*"): "subscription",        # ChatGPT Plus plan
    ("opencode", "opencode-go"): "subscription",  # OpenCode Go plan
    ("opencode", "google"): "credit",      # Vertex AI free-trial credit
    ("antigravity", "google"): "subscription",  # Google AI Pro plan
}

UNKNOWN = "unknown"

# Provider -> (manual reset kind, weekly schedule kind).
RESET_BEHAVIOUR = {
    "openai": ("restart", "rolling_from_reset"),
    "anthropic": ("keep", "fixed"),
    "google": (None, "fixed"),
    "opencode-go": (None, "fixed"),
}


def provider_for(model: str, source: str | None = None) -> str:
    if source in PROVIDER_BY_SOURCE:
        return PROVIDER_BY_SOURCE[source]
    name = model.lower()
    for prefix, provider in PROVIDER_BY_PREFIX:
        if name.startswith(prefix):
            return provider
    return UNKNOWN


def billing_mode_for(source: str, provider: str) -> str:
    return (
        BILLING_MODE.get((source, provider))
        or BILLING_MODE.get((source, "*"))
        or UNKNOWN
    )
