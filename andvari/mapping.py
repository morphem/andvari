"""Small lookup tables: model -> provider, (source, provider) -> billing mode.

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

# (source, provider) -> billing mode: api | subscription | free | credit | unknown.
# "*" as provider matches every provider of that source.
BILLING_MODE: dict[tuple[str, str], str] = {
    ("claude", "*"): "subscription",       # Claude Pro plan
    ("codex", "*"): "subscription",        # ChatGPT Plus plan
    ("opencode", "opencode-go"): "subscription",  # OpenCode Go plan
    ("opencode", "google"): "credit",      # Vertex AI free-trial credit
}

UNKNOWN = "unknown"


def provider_for(model: str) -> str:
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
