"""integrations_catalog.py — one list of what needs the owner's setup (HUD Integrations panel).

Before this, the capabilities that need a key or a choice were spread out: model
providers in a long settings select (``llm.compatible_provider``), search backends in the
environment (``JARVIS_WEB_BACKEND``), the Hermes skills catalog inside the Skills Import
panel. This module lists them in one place, as data the panel renders:

* **search** — the native Tavily backend and the three adopted from Hermes (Exa, Brave
  Search, Parallel; ``hermes_compat.plugin_ctx``);
* **model** — the native cloud providers that take a key (Gemini, Anthropic, OpenRouter,
  DeepInfra, xAI, OpenAI Responses) and the 24 adopted from Hermes
  (``hermes_provider_table``);
* **video** — the video providers adopted from Hermes (FAL, xAI Grok Imagine, DeepInfra;
  ``creative.video_providers``, G19): a key, then a consented choice
  (``JARVIS_VIDEO_PROVIDER``); each video is still one approval card with its cost;
* **image** and **voice** — the services that only take a key (Krea, the Codex image
  sign-in; ElevenLabs, Fish Audio). Where they are used is chosen elsewhere: per image
  request, per persona voice;
* the owner's own **apps** at the account providers (Google, Spotify, Nous): the client id
  and secret a sign-in needs first (``ACCOUNT_APPS``), next to the account rows;
* **skills** — the vendored Hermes skills catalog, as a summary that points at the Skills
  Import panel (installing stays there).

Each entry says where it comes from (``native`` / ``hermes``), its status (``not_set_up``,
``key_set``, ``active``, ``error``), and the facts the owner weighs before using it: the
host, the host country when Nerva's own data names one, the data policy and whether
Nerva knows a price. Never a key value: ``integration_keys.status`` gives "set", where it
was set and at most the last four characters.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from agents.core import integration_keys
from agents.core.env_config import env_str

logger = logging.getLogger("jarvis.integrations_catalog")

KIND_SEARCH = "search"
KIND_MODEL = "model"
KIND_SKILLS = "skills"
KIND_VIDEO = "video"
KIND_IMAGE = "image"
KIND_VOICE = "voice"
VIDEO_CHOICE = "JARVIS_VIDEO_PROVIDER"
ORIGIN_NATIVE = "native"
ORIGIN_HERMES = "hermes"
WEB_BACKEND = "JARVIS_WEB_BACKEND"


@dataclass(frozen=True)
class SearchRow:
    name: str          # the registry name JARVIS_WEB_BACKEND takes
    display: str
    keys: tuple[str, ...]
    host: str
    origin: str
    tier: str


#: The search backends that need a key. Hosts are the ``websearch`` manifest's allowlist.
SEARCH_ROWS: tuple[SearchRow, ...] = (
    SearchRow("tavily", "Tavily", ("TAVILY_API_KEY",), "api.tavily.com", ORIGIN_NATIVE, "paid"),
    SearchRow("exa", "Exa", ("EXA_API_KEY",), "api.exa.ai", ORIGIN_HERMES, "paid"),
    SearchRow("brave-free", "Brave Search", ("BRAVE_SEARCH_API_KEY",), "api.search.brave.com",
              ORIGIN_HERMES, "paid"),
    SearchRow("parallel", "Parallel", ("PARALLEL_API_KEY",), "api.parallel.ai", ORIGIN_HERMES, "paid"),
)

#: "Any OpenAI-compatible server" has no row: a server of the owner's own is added on the
#: own-endpoint card, and its key is the OpenAI row's (``KEY_ALSO_SERVES``).
OWN_SERVER = "openai-compatible"


@dataclass(frozen=True)
class KeyOnlyRow:
    kind: str
    name: str
    display: str
    key: str
    host: str
    receives: str
    used: str          # what makes Nerva use it, since there is no choice to make here
    key_label: str = "API key"


#: Services that take a key here and are chosen where they are used.
KEY_ONLY_ROWS: tuple[KeyOnlyRow, ...] = (
    KeyOnlyRow(KIND_IMAGE, "krea", "Krea", "KREA_API_KEY", "api.krea.ai",
               "the image prompts you send it",
               "used when you choose Krea for an image, once the plugin cloud-image-krea is on"),
    KeyOnlyRow(KIND_IMAGE, "codex", "Codex OAuth", "NERVA_CODEX_IMAGE_OAUTH_TOKEN", "chatgpt.com",
               "the image prompts you send it",
               "used when you choose Codex OAuth for an image, once the plugin cloud-image-codex is on. The "
               "sign-in is tokens.access_token in ~/.codex/auth.json after `codex login`; it runs out after a "
               "while, then paste a new one", key_label="Codex access token"),
    KeyOnlyRow(KIND_VOICE, "elevenlabs", "ElevenLabs", "ELEVENLABS_API_KEY", "api.elevenlabs.io",
               "the text it reads aloud", "used by a voice set to ElevenLabs"),
    KeyOnlyRow(KIND_VOICE, "fish-audio", "Fish Audio", "FISH_AUDIO_API_KEY", "api.fish.audio",
               "the text it reads aloud", "used by a voice set to Fish Audio"),
)

@dataclass(frozen=True)
class AccountApp:
    """The owner's own app at an account provider: a sign-in cannot start without it."""
    id: str
    display: str
    client_id: str
    client_secret: str     # "" for a public client
    page: str              # where the owner makes the app, "" when Nerva has no page on record


ACCOUNT_APPS: tuple[AccountApp, ...] = (
    AccountApp("google", "Google", "GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET",
               "https://console.cloud.google.com/apis/credentials"),
    AccountApp("spotify", "Spotify", "SPOTIFY_CLIENT_ID", "SPOTIFY_CLIENT_SECRET",
               "https://developer.spotify.com/dashboard"),
    AccountApp("nous", "Nous", "JARVIS_NOUS_CLIENT_ID", "", ""),
)


#: H382: a local model server and the name of the key it may ask for; no row of its own here, it
#: is set beside the server's address (``llm.local_keys`` says where it may go).
LOCAL_SERVER_KEYS = {"lm-studio": "JARVIS_LM_STUDIO_API_KEY", "ollama": "JARVIS_OLLAMA_API_KEY"}


def app_names(app: AccountApp) -> tuple[str, ...]:
    return tuple(name for name in (app.client_id, app.client_secret) if name)


def account_apps(redirect_uri: str = "") -> dict[str, dict]:
    """Per account provider: which value of the owner's app is set, and where. No value.
    *redirect_uri* is the return address the owner's app has to name."""
    from agents.core.plugins.oauth import REDIRECT_URI

    out = {}
    for app in ACCOUNT_APPS:
        values = []
        for name in app_names(app):
            state = integration_keys.status(name)
            values.append({"name": name, "part": "client_id" if name == app.client_id else "client_secret",
                           "set": state["set"], "source": state["source"]})
        out[app.id] = {"name": app.display, "values": values, "page": app.page,
                       "redirect_uri": "" if app.id == "nous" else redirect_uri or REDIRECT_URI}
    return out


#: What else reads a row's key, for the choices of ``llm.compatible_provider`` with no row.
KEY_ALSO_SERVES = {"openai-responses": "also the key of \"Custom OpenAI-Compatible\" (the address in "
                                       "OPENAI_BASE_URL); a server of your own is better added as your own endpoint"}

#: Where a provider's owner makes a new key (an adopted profile that names its own page is not here).
KEY_PAGES: dict[str, str] = {
    "gemini": "https://aistudio.google.com/apikey",
    "anthropic": "https://console.anthropic.com/settings/keys",
    "openrouter": "https://openrouter.ai/settings/keys",
    "deepinfra": "https://deepinfra.com/dash/api_keys",
    "xai": "https://console.x.ai",
    "openai-responses": "https://platform.openai.com/api-keys",
    "ai-gateway": "https://vercel.com/ai-gateway",
    "alibaba": "https://modelstudio.console.alibabacloud.com/",
    "alibaba-cn": "https://bailian.console.aliyun.com/",
    "arcee": "https://chat.arcee.ai/",
    "kilocode": "https://app.kilo.ai",
    "kimi-coding": "https://platform.moonshot.ai/console/api-keys",
    "kimi-coding-cn": "https://platform.moonshot.cn/console/api-keys",
    "ollama-cloud": "https://ollama.com/settings/keys",
    "stepfun": "https://platform.stepfun.ai",
    "xiaomi": "https://platform.xiaomimimo.com",
    "tavily": "https://app.tavily.com",
    "exa": "https://dashboard.exa.ai/api-keys",
    "parallel": "https://platform.parallel.ai",
    "brave-free": "https://api-dashboard.search.brave.com",
    "fal": "https://fal.ai/dashboard/keys",
    "krea": "https://www.krea.ai/settings/api-tokens",
    "codex": "https://developers.openai.com/codex/auth",
    "elevenlabs": "https://elevenlabs.io/app/settings/api-keys",
    "fish-audio": "https://fish.audio/app/api-keys",
}


def key_page(entry: Entry) -> str:
    """The provider's own page for keys, or "" when Nerva has none on record."""
    page = KEY_PAGES.get(entry.name, "")
    if not page and entry.kind == KIND_MODEL:
        from agents.core.llm.providers import get_profile

        try:
            page = str(getattr(get_profile(entry.name), "signup_url", "") or "")
        except KeyError:
            page = ""
    return page if page.startswith("https://") else ""

#: Host countries Nerva's own data names (the profile's display name says "China"). No
#: other country is recorded anywhere in Nerva, so every other entry reads "not recorded".
_CHINA_IDS = frozenset({"tencent-tokenplan", "alibaba-cn", "alibaba-token-plan-cn", "alibaba-coding-plan-cn", "kimi-coding-cn"})


def entry_id(kind: str, name: str) -> str:
    return f"{kind}.{name}"


@dataclass
class Entry:
    id: str
    kind: str
    name: str
    display_name: str
    origin: str
    keys: tuple[str, ...]
    host: str
    host_country: str | None
    data_policy: str
    data_policy_note: str
    price_known: str            # "yes" | "some" | "no"
    price_note: str
    selectable: bool
    models: tuple[str, ...] = ()
    extra: dict = field(default_factory=dict)


def search_entries() -> list[Entry]:
    out = []
    for row in SEARCH_ROWS:
        out.append(Entry(
            id=entry_id(KIND_SEARCH, row.name), kind=KIND_SEARCH, name=row.name,
            display_name=row.display, origin=row.origin, keys=row.keys, host=row.host,
            host_country=None, data_policy="unknown",
            data_policy_note=("how this service handles your search queries has not been verified"),
            price_known="no",
            price_note=f"{row.tier} service; Nerva has no price for its searches",
            selectable=True))
    return out


def _model_entry(profile, origin: str, selectable: bool) -> Entry:
    from agents.core.llm.cost_estimator import price_row
    from agents.core.llm.model_facts import offered
    from agents.core.llm.model_facts import price as price_at

    models = offered(profile.id)
    # H369: by the same record that a call is counted with.
    priced = sum(1 for model in models if price_row(profile.id, model) or price_at(profile.id, model))
    if models and priced == len(models):
        known, note = "yes", "Nerva has a list price for each of its listed models"
    elif priced:
        known, note = "some", f"Nerva has a list price for {priced} of {len(models)} listed models"
    else:
        known, note = "no", "Nerva has no list price for its models"
    keys = tuple(profile.env_vars) or ((profile.auth_env,) if profile.auth_env else ())
    return Entry(
        id=entry_id(KIND_MODEL, profile.id), kind=KIND_MODEL, name=profile.id,
        display_name=profile.display_name, origin=origin, keys=keys,
        host=str(profile.get_hostname() or ""),
        host_country="China (mainland)" if profile.id in _CHINA_IDS else None,
        data_policy=profile.data_policy, data_policy_note=profile.data_policy_note,
        price_known=known, price_note=note, selectable=selectable, models=models,
        # What an empty model field means: the declaration's own first model. A list of several
        # vendors' models is a choice for the owner to make.
        extra={"default_model": next(iter(profile.fallback_models), "")})


def model_entries() -> list[Entry]:
    """Every declared provider that answers chats and takes a key. The owner chooses it in the
    compatible slot (``llm.compatible_provider``), or the router uses it as soon as its key is
    set (Gemini, Anthropic: a model setting of their own)."""
    from agents.core.llm.hermes_profiles import is_adopted_profile
    from agents.core.llm.providers import list_profiles

    return [_model_entry(profile, ORIGIN_HERMES if is_adopted_profile(profile) else ORIGIN_NATIVE,
                         profile.compatible_choice)
            for profile in list_profiles()
            if profile.answers_chats and profile.auth_env and profile.auth_type != "oauth"
            and profile.id != OWN_SERVER]


def video_entries() -> list[Entry]:
    """The adopted Hermes video providers (G19): a key, then the owner's consented choice."""
    from agents.core.creative import video_providers as vp

    out = []
    for name, row in vp.PROVIDERS.items():
        # Only the models Nerva has a verified price for are offered (others are refused).
        models = tuple({"fal": vp.FAL_PRICES, "xai": vp.XAI_PRICES,
                        "deepinfra": vp.DEEPINFRA_PRICES}[name])
        out.append(Entry(
            id=entry_id(KIND_VIDEO, name), kind=KIND_VIDEO, name=name, display_name=row.display,
            origin=ORIGIN_HERMES, keys=(row.key,), host=row.host, host_country=None,
            data_policy="unknown",
            data_policy_note="how this provider handles your video prompts and images has not been verified",
            price_known="some",
            price_note=(f"paid per second of video; Nerva knows the verified list price of {len(models)} "
                        "model(s) and refuses the others. Every video's approval card shows its upper-bound cost"),
            selectable=True, models=models))
    return out


def key_only_entries() -> list[Entry]:
    """The image and voice services that take a key and nothing else here."""
    return [Entry(
        id=entry_id(row.kind, row.name), kind=row.kind, name=row.name, display_name=row.display,
        origin=ORIGIN_NATIVE, keys=(row.key,), host=row.host, host_country=None, data_policy="unknown",
        data_policy_note="how this service handles what it receives has not been verified",
        price_known="no", price_note="a paid service; Nerva has no price for it here", selectable=False,
        extra={"receives": row.receives, "used": row.used, "key_label": row.key_label}) for row in KEY_ONLY_ROWS]


def entries() -> list[Entry]:
    return search_entries() + model_entries() + video_entries() + key_only_entries()


def find(eid: str) -> Entry | None:
    return next((e for e in entries() if e.id == eid), None)


# ── what a key or a choice must be told first (the panel, the owner edit path) ────

def key_consent(entry: Entry) -> dict | None:
    """A provider the router uses as soon as its key is set (Gemini, Anthropic) has no
    "use" step, so its data-policy consent is asked when the key is saved."""
    if entry.kind != KIND_MODEL or entry.selectable:
        return None
    if entry.data_policy not in ("unknown", "trains-on-inputs"):
        return None
    knowing = ("the vendor may train on your prompts" if entry.data_policy == "trains-on-inputs"
               else "how it handles your prompts has not been verified")
    return {"guard": "data_policy", "needs": "acknowledge_training", "setting": entry.keys[0],
            "provider": entry.name, "model": "",
            "message": f"{entry.display_name} answers as soon as this key is set; {knowing}"
                       + (f" — {entry.data_policy_note}" if entry.data_policy_note else ""),
            "detail": {"policy": entry.data_policy, "provider": entry.name}}


def search_guards(entry: Entry) -> list[dict]:
    """The acknowledgements an adopted search backend needs, in the selection-guard shape."""
    if entry.origin != ORIGIN_HERMES:
        return []
    base = {"setting": WEB_BACKEND, "provider": entry.name, "model": ""}
    return [
        {**base, "guard": "data_policy", "needs": "acknowledge_training",
         "message": f"{entry.display_name} ({entry.host}) receives your search queries; how it handles "
                    "them has not been verified", "detail": {"policy": "unknown", "provider": entry.name}},
        {**base, "guard": "cost", "needs": "confirm_expensive",
         "message": f"{entry.display_name} is a paid service and Nerva has no price for its searches",
         "detail": {"price": "unknown", "provider": entry.name}},
    ]


def video_guards(entry: Entry) -> list[dict]:
    base = {"setting": VIDEO_CHOICE, "provider": entry.name, "model": ""}
    return [
        {**base, "guard": "data_policy", "needs": "acknowledge_training",
         "message": f"{entry.display_name} ({entry.host}) receives your video prompts and the images you "
                    "animate; how it handles them has not been verified",
         "detail": {"policy": "unknown", "provider": entry.name}},
        {**base, "guard": "cost", "needs": "confirm_expensive",
         "message": f"{entry.display_name} is billed per second of video; each video asks your approval "
                    "with an upper-bound cost first",
         "detail": {"price": "per_second", "provider": entry.name}},
    ]


def env_file_hint(environ=None) -> tuple[str, str]:
    """(the .env file the owner edits, the command that names its path), for this profile."""
    from agents.core.paths import profile_name

    profile = profile_name(environ)
    if profile:
        return "profile .env", f"nerva -p {profile} config env-path"
    return "data-home .env", "nerva config env-path"


def managed_keys() -> frozenset[str]:
    """Every key name the panel may set (nothing else is accepted)."""
    return (frozenset(name for e in entries() for name in e.keys)
            | frozenset(name for app in ACCOUNT_APPS for name in app_names(app))
            | frozenset(LOCAL_SERVER_KEYS.values()))


# ── status ───────────────────────────────────────────────────────────────────────

#: The outcome of the last "Test" per entry in this process (no value, no body).
LAST_TEST: dict[str, dict] = {}


def _selected_compatible() -> str:
    try:
        from agents.core.settings_db import get_value

        return str(get_value("llm", "compatible_provider", "") or "").strip().lower()
    except Exception:  # noqa: BLE001
        return ""


def _search_primary() -> tuple[str, str]:
    """(the backend choice, the provider that answers now) — read as a search would."""
    from agents.core.plugins import web_providers

    backend = web_providers.configured_backend()
    try:
        plugin = _search_view()
        selection = web_providers.resolve(plugin)
        return backend, (selection.primary.name if selection.primary else "")
    except Exception:  # noqa: BLE001
        return backend, ""


def _search_view():
    from types import SimpleNamespace

    return SimpleNamespace(tavily_api_key=env_str("TAVILY_API_KEY"), searxng_url=env_str("SEARXNG_URL"))


def readers(all_entries: list[Entry] | None = None) -> dict[str, list[str]]:
    """Key name -> the ids of every entry that reads it."""
    out: dict[str, list[str]] = {}
    for e in (entries() if all_entries is None else all_entries):
        for name in e.keys:
            out.setdefault(name, []).append(e.id)
    return out


def _key_state(entry: Entry, by_name: dict[str, list[str]] | None = None) -> dict:
    """The key in effect for *entry*: the first of its names that is set, else its own
    primary name (``entry.keys[0]``), not set.

    ``shared_with``: the other entries that read the same name. ``own``: whether the key
    in effect was given for this entry — typed in the panel for it (or confirmed as the
    same key), or set in ``.env`` under a name no other entry reads. A key typed for a
    sibling is never this entry's: it shows as ``shared``, is not tested here and is not
    used by this entry's choice without its own consent."""
    if not entry.keys:
        return {"name": "", "primary": "", "set": False, "source": None, "hint": None,
                "shared_with": [], "own": False, "stored_copy": False}
    by_name = readers() if by_name is None else by_name
    from agents.core.security.secret_sources.leases import LEASES

    homes = LEASES.homes(entry.keys)
    name = next((n for n in homes if integration_keys.status(n)["set"]), homes[0])
    state = integration_keys.status(name)
    shared_with = [eid for eid in by_name.get(name, []) if eid != entry.id]
    if not state["set"]:
        own = False
    elif state["source"] == "hub":
        own = entry.id in integration_keys.owners(name)
    else:
        own = not shared_with
    stored = state["source"] in ("env", "managed", "external") and integration_keys.stored_copy(name)
    return {"name": name, "primary": entry.keys[0], **state, "shared_with": shared_with,
            "own": own, "stored_copy": stored}


def _status(entry: Entry, key: dict, selected: str, primary: str) -> str:
    last = LAST_TEST.get(entry.id)
    if pool_of(entry):
        return "active"             # several keys from the environment answer, whatever is saved here
    if not key["set"]:
        return "not_set_up"
    if not key["own"]:
        return "shared"
    if last is not None and not last.get("ok") and last.get("verdict") not in ("not_proven", "listing_denied"):
        return "error"
    if _problem(entry):
        return "error"
    if entry.kind == KIND_SEARCH:
        return "active" if primary == entry.name else "key_set"
    if entry.kind == KIND_VIDEO:
        return "active" if _video_choice() == entry.name else "key_set"
    if entry.kind == KIND_MODEL:
        try:
            from agents.core.llm import provider_probe

            seen = provider_probe.last(entry.name)
        except Exception:  # noqa: BLE001
            seen = None
        if seen is not None and seen.get("verdict") not in (
                "ok", "no_listing", "not_proven", "listing_denied", "rate_limited"):
            return "error"
        if not entry.selectable or selected == entry.name:
            return "active"
    return "key_set"


def pool_of(entry: Entry) -> dict | None:
    """The ``*_API_KEYS`` pool of the hub's environment that chats use instead of this row's key."""
    if entry.kind != KIND_MODEL:
        return None
    from agents.core.llm.selection_proof import key_pool

    return key_pool(entry.name)


#: The Codex image sign-in: checked before it is stored, since it runs out.
CODEX_IMAGE = f"{KIND_IMAGE}.codex"


def _problem(entry: Entry) -> str:
    """What Nerva itself knows to be wrong with a set key (a sign-in that ran out), or ""."""
    from agents.core import credential_catalog, credential_states

    if entry.id == entry_id(KIND_IMAGE, "codex"):
        from agents.core.media_backends import codex_image

        if why := codex_image.problem():
            return why
    return credential_states.trouble_of(credential_catalog.of_service(entry))      # H290


def _video_choice() -> str:
    from agents.core.creative import video_providers as vp

    return vp.chosen()


def _receives(kind: str) -> str:
    if kind == KIND_SEARCH:
        return "your search queries"
    if kind == KIND_VIDEO:
        return "your video prompts and the images you ask it to animate"
    return "your conversations (the prompts and replies of the turns it answers)"


def as_dict(entry: Entry, *, selected: str, backend: str, primary: str,
            by_name: dict[str, list[str]] | None = None) -> dict:
    key = _key_state(entry, by_name)
    choice_env = (integration_keys.env_owned(WEB_BACKEND) if entry.kind == KIND_SEARCH
                  else integration_keys.env_owned(VIDEO_CHOICE) if entry.kind == KIND_VIDEO else False)
    primary_shared = [eid for eid in (by_name or readers()).get(key["primary"], []) if eid != entry.id]
    return {
        "id": entry.id, "kind": entry.kind, "name": entry.name, "display_name": entry.display_name,
        "origin": entry.origin, "status": _status(entry, key, selected, primary),
        "key": {"names": list(entry.keys), "name": key["name"], "primary": key["primary"],
                "set": key["set"], "source": key["source"], "hint": key["hint"],
                "own": key["own"], "shared_with": key["shared_with"],
                "primary_shared_with": primary_shared,
                "stored_copy": key["stored_copy"],
                "editable": not (integration_keys.env_owned(key["primary"])
                                 or integration_keys.externally_bound(key["primary"]))},
        "facts": {"host": entry.host, "host_country": entry.host_country,
                  "data_policy": entry.data_policy, "data_policy_note": entry.data_policy_note,
                  "price_known": entry.price_known, "price_note": entry.price_note,
                  "receives": entry.extra.get("receives") or _receives(entry.kind)},
        "problem": _problem(entry) if key["set"] else "",
        "pool": pool_of(entry),
        "key_label": entry.extra.get("key_label") or "API key",
        "key_page": key_page(entry), "used": entry.extra.get("used") or KEY_ALSO_SERVES.get(entry.name, ""),
        "selectable": entry.selectable,
        "selected": ((backend == entry.name) if entry.kind == KIND_SEARCH
                     else (_video_choice() == entry.name) if entry.kind == KIND_VIDEO
                     else False if entry.kind in (KIND_IMAGE, KIND_VOICE)
                     else (selected == entry.name if entry.selectable else (key["set"] and key["own"]) or bool(pool_of(entry)))),
        "choice_editable": not choice_env,
        "models": list(entry.models), "default_model": entry.extra.get("default_model", ""),
        **_model_choice(entry, selected),
        "last_test": LAST_TEST.get(entry.id),
    }


def _model_choice(entry: Entry, selected: str) -> dict:
    """H377: what the owner reads before choosing a model of this provider, and which one is
    chosen there now. No provider is asked."""
    if entry.kind != KIND_MODEL:
        return {}
    from agents.core.llm import model_facts
    from agents.core.llm.providers import COMPATIBLE_MODEL, get_profile
    from agents.core.settings_db import get_value

    setting = get_profile(entry.name).model_setting
    chosen = str(get_value("llm", setting, "") or "") if setting != COMPATIBLE_MODEL or selected == entry.name else ""
    return {"model_facts": model_facts.rows(entry.name, model_facts.offered(entry.name, chosen)),
            "chosen_model": chosen, "any_model": model_facts.takes_any(entry.name)}


def skills_summary() -> dict:
    try:
        from agents.core.skills import hermes_catalog

        catalog = hermes_catalog.load()
        counts = dict(catalog.index.get("counts", {}))
        offered = sum(bool(row["installable"]) for row in hermes_catalog.listing()["skills"])
        return {"id": "skills.hermes-catalog", "kind": KIND_SKILLS, "origin": ORIGIN_HERMES,
                "display_name": "Hermes skills catalog", "available": True,
                "commit": str(catalog.commit or "")[:8], "counts": counts,
                "installable": offered,
                "status": "active", "where": "skills-import"}
    except Exception as exc:  # noqa: BLE001
        return {"id": "skills.hermes-catalog", "kind": KIND_SKILLS, "origin": ORIGIN_HERMES,
                "display_name": "Hermes skills catalog", "available": False,
                "error": type(exc).__name__, "status": "error", "where": "skills-import"}


def listing(redirect_uri: str = "") -> dict:
    selected = _selected_compatible()
    backend, primary = _search_primary()
    all_entries = entries()
    by_name = readers(all_entries)
    rows = [as_dict(e, selected=selected, backend=backend, primary=primary, by_name=by_name)
            for e in all_entries]
    return {"integrations": rows, "skills": skills_summary(), "apps": account_apps(redirect_uri),
            "search": {"backend": backend, "answers": primary,
                       "choice_source": ("managed" if integration_keys.admin_managed(WEB_BACKEND)   # G1
                                         else "env" if integration_keys.env_owned(WEB_BACKEND)
                                         else ("hub" if integration_keys.placed_here(WEB_BACKEND) else None))},
            "model": {"selected": selected},
            "video": {"provider": _video_choice() or None,
                      "choice_source": ("env" if integration_keys.env_owned(VIDEO_CHOICE)
                                        else ("hub" if integration_keys.placed_here(VIDEO_CHOICE) else None))},
            "precedence": "env"}


__all__ = ["ACCOUNT_APPS", "KEY_ONLY_ROWS", "KEY_PAGES", "KIND_IMAGE", "KIND_MODEL", "KIND_SEARCH", "KIND_SKILLS", "KIND_VIDEO", "KIND_VOICE", "LAST_TEST", "SEARCH_ROWS", "key_consent", "search_guards", "video_guards",
           "VIDEO_CHOICE", "WEB_BACKEND", "entries", "video_entries", "find", "listing", "managed_keys", "skills_summary"]
