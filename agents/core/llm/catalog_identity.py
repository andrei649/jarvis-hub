"""Which provider a name means, and where each one is in the public model catalog (H359, H680).

Pure tables, no I/O. Three things that were spread out or missing:

* :data:`CATALOG_KEYS`: the models.dev key of every provider Nerva declares. A provider's
  rows are joined only while the catalog still names the host written here (its own, unless
  a reviewed one is given), so a key that starts to mean another company joins nothing.
* :data:`PROVIDER_ALIASES`: the names people use for a provider ("claude", "glm", "kimi").
  They are kept out of ``ProviderRegistry``: a signed package may call itself by one of them.
* :data:`PROVIDER_GROUPS`: several routes to one vendor, for lists. Showing them together
  changes nothing else; each route is still named, keyed and chosen by itself.

:data:`PICKS` are the models a list shows before the owner searches. A pick that the catalog
does not have for that provider is not shown.
"""

from __future__ import annotations

from types import MappingProxyType

#: provider id → (models.dev key, the host the catalog must name for it). ``None``: the
#: provider's own host. ``""``: the catalog names none (it has its own client library there).
CATALOG_KEYS = MappingProxyType({
    "gemini": ("google", ""),
    "anthropic": ("anthropic", ""),
    "openrouter": ("openrouter", None),
    "deepinfra": ("deepinfra", ""),
    "xai": ("xai", ""),
    "openai-responses": ("openai", ""),
    "ai-gateway": ("vercel", ""),
    "alibaba": ("alibaba", None),
    "alibaba-cn": ("alibaba-cn", None),
    # The catalog lists the plan's newer address; the plan and its key are the same.
    "alibaba-token-plan": ("alibaba-token-plan", "token-plan.maas.qwencloudapi.com"),
    "alibaba-token-plan-cn": ("alibaba-token-plan-cn", "token-plan.maas.qianwenaiapi.com"),
    "alibaba-coding-plan": ("alibaba-coding-plan", None),
    "alibaba-coding-plan-cn": ("alibaba-coding-plan-cn", None),
    "arcee": ("arcee", None),
    "commandcode": ("commandcode", None),
    "deepseek": ("deepseek", None),
    "fireworks": ("fireworks-ai", None),
    "gmi": ("gmicloud", None),
    "huggingface": ("huggingface", None),
    "kilocode": ("kilo", None),
    "kimi-coding": ("moonshotai", None),
    "kimi-coding-cn": ("moonshotai-cn", None),
    "nebius-token-factory": ("nebius", None),
    "novita": ("novita-ai", None),
    "nvidia": ("nvidia", None),
    "ollama-cloud": ("ollama-cloud", None),
    # The catalog lists the plan at its other address (chat completions); the models are the plan's.
    "tencent-tokenplan": ("tencent-token-plan", "tokenhub.tencentmaas.com"),
    "stepfun": ("stepfun-ai-step-plan", None),
    "upstage": ("upstage", None),
    "xiaomi": ("xiaomi", None),
    "zai": ("zai", None),
})

_ALIASES = {
    "gemini": "google google-gemini",
    "anthropic": "claude claude-code",
    "openrouter": "open-router",
    "deepinfra": "deep-infra",
    "xai": "x-ai x.ai grok",
    "openai-responses": "openai openai-api",
    "chatgpt-plan": "chatgpt",
    "lm-studio": "lmstudio lm_studio",
    "ai-gateway": "vercel vercel-ai-gateway ai_gateway aigateway",
    "alibaba": "dashscope alibaba-cloud qwen-dashscope aliyun qwen",
    "alibaba-cn": "dashscope-cn alibaba-cloud-cn",
    "alibaba-token-plan": "dashscope-token-plan",
    "alibaba-token-plan-cn": "dashscope-token-plan-cn",
    "alibaba-coding-plan": "alibaba_coding alibaba-coding alibaba_coding_plan dashscope-coding",
    "alibaba-coding-plan-cn": "alibaba-coding-cn dashscope-coding-cn",
    "arcee": "arcee-ai arceeai",
    "commandcode": "commandcode-chat command-code",
    "deepseek": "deepseek-chat deep-seek",
    "fireworks": "fireworks-ai fw",
    "gmi": "gmi-cloud gmicloud",
    "huggingface": "hf hugging-face huggingface-hub",
    "kilocode": "kilo-code kilo kilo-gateway",
    "kimi-coding": "kimi moonshot moonshotai kimi-for-coding",
    "kimi-coding-cn": "kimi-cn moonshot-cn moonshotai-cn",
    "nebius-token-factory": "nebius nebius-tokenfactory nebius-tf token-factory tokenfactory",
    "novita": "novita-ai novitaai",
    "nvidia": "nvidia-nim nim build-nvidia nemotron",
    "ollama-cloud": "ollama_cloud",
    "router": "ramp-router ramp router.com",
    "tencent-tokenplan": "tokenplan tencent-lkeap tencent-token-plan",
    "stepfun": "step stepfun-coding-plan",
    "upstage": "solar",
    "xiaomi": "mimo xiaomi-mimo",
    "zai": "glm z-ai z.ai zhipu",
}
PROVIDER_ALIASES = MappingProxyType({
    alias: provider for provider, names in _ALIASES.items() for alias in names.split()})

#: (group id, what a list calls it, the routes in it, in the order they are shown).
PROVIDER_GROUPS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("openai", "OpenAI", ("openai-responses", "chatgpt-plan")),
    ("qwen", "Qwen (Alibaba Cloud)", (
        "alibaba", "alibaba-cn", "alibaba-token-plan", "alibaba-token-plan-cn",
        "alibaba-coding-plan", "alibaba-coding-plan-cn")),
    ("kimi", "Kimi (Moonshot)", ("kimi-coding", "kimi-coding-cn")),
)
_GROUP_OF = {member: (gid, label) for gid, label, members in PROVIDER_GROUPS for member in members}

_QWEN_CLOUD = ("qwen3.8-max", "qwen3.8-flash", "qwen3.6-flash", "glm-5.2", "deepseek-v4-pro", "deepseek-v4-flash-0731")
_HY4 = ("tencent/hy4-preview",)
PICKS = MappingProxyType({
    "openrouter": ("qwen/qwen3.8-flash", "qwen/qwen3.8-max", "z-ai/glm-5.2", "deepseek/deepseek-v4-pro", *_HY4),
    "tencent-tokenplan": ("hy4", "hy4-flash", "glm-5.2", "kimi-k3"),
    "alibaba": _QWEN_CLOUD,
    "alibaba-cn": _QWEN_CLOUD,
    "alibaba-token-plan": _QWEN_CLOUD,
    "alibaba-token-plan-cn": _QWEN_CLOUD,
    "ai-gateway": _HY4,
    "commandcode": _HY4,
    "kilocode": _HY4,
    "novita": _HY4,
})


def provider_id(name: object) -> str | None:
    """The declared provider *name* means: its id, one of its aliases, or None."""
    from .providers import DEFAULT_REGISTRY

    text = str(name or "").strip().lower()
    try:
        return DEFAULT_REGISTRY.canonical_id(text)
    except KeyError:
        target = PROVIDER_ALIASES.get(text)
    try:
        return DEFAULT_REGISTRY.canonical_id(target) if target else None
    except KeyError:
        return None


def group_of(provider: str) -> dict[str, str] | None:
    """The group a list shows *provider* in, or None for one that stands by itself."""
    found = _GROUP_OF.get(provider)
    return {"id": found[0], "label": found[1]} if found else None
