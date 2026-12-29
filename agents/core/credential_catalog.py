"""credential_catalog.py — H269: every credential this build declares, and what stops without it.

``integrations_catalog`` lists the services the Integrations panel sets up. This is the wider
list an owner needs when something says a key is missing: those services, the account
sign-ins, the Telegram bot, the plugins' keys and tokens (in the environment or in the
settings store), the model roles' own keys and the keys of the hub itself. Each row
says in words what stops working, names the ToolRPC tools and the plugin that need it, and,
for a key the hub does well without, what holds while it is unset.

Data only: nothing here reads a value or decides anything. ``agents/cli/credential_readiness``
says which rows are set and from where; ``credential_states`` (H290) says what each tool's is worth
(missing, working, expired, revoked) and reads here whose requests carry it (``sent_by``). tests/test_h269_credential_catalog.py fails when a
declared credential has no row, or a row names a tool or a plugin that does not exist.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from agents.core import integrations_catalog as integrations
from agents.core.creative.video_providers import POOLED as _POOLED_VIDEO


@dataclass(frozen=True)
class Credential:
    id: str
    kind: str
    title: str
    #: The names that hold it: a variable, ``category.key`` for one in the settings store, or
    #: ``secret:name`` for one the owner stored by name (Console, Secrets).
    names: tuple[str, ...]
    #: What stops without it, in words.
    affects: tuple[str, ...]
    tools: tuple[str, ...] = ()
    plugin: str = ""
    #: Every name is needed (an app's id and its secret); else the first one that is set counts.
    every: bool = False
    #: The hub works without it: what holds then. "" for a credential the row's use depends on.
    unset: str = ""
    #: The switch that makes it needed after all, when it is on.
    needed_by: str = ""
    #: What the owner must know before setting one, for a key that data already depends on.
    caution: str = ""
    #: The saved sign-in (``<data root>/tokens``) that supplies it too, or "".
    sign_in: str = ""
    #: The model provider whose key pool supplies it too, or "".
    pool: str = ""
    #: H290: the egress identities (a plugin, a model provider, one of :data:`OWN_CLIENTS`) whose
    #: requests carry it, so what the service answers to them is about it.
    sent_by: tuple[str, ...] = ()
    #: Why no answer says anything about it, for one without ``sent_by``.
    not_read: str = ""
    #: Seconds it is good for, for a short-lived token; 0 for one that has no fixed end.
    lives: int = 0
    #: The service it is judged for: two rows of one service share what that service said.
    service: str = ""


#: Clients that are neither a plugin's nor a model provider's: the cloud voices.
OWN_CLIENTS = ("voice.elevenlabs", "voice.fish-audio", "voice.openai")
#: Kinds that are keys of the hub itself or of the network, not of a tool.
_NOT_A_TOOL = frozenset({"hub", "workspace", "network"})
_HOUR = 3600        # what Google and Spotify give an access token; X gives two


#: Model providers whose key also makes images (``cloud_image_runtime``).
_MAKES_IMAGES = frozenset({"openrouter", "deepinfra", "xai", "openai-responses"})


#: Who sends a model provider's key beside its own client: plugins, and OpenAI's voice.
_SENT_TOO = {"openai-responses": ("cloud-image", "cloud-llm", "voice.openai"), "anthropic": ("cloud-llm",), "gemini": ("cloud-llm",)}


def _senders(entry) -> tuple[str, ...]:
    from agents.core.plugin_gate import BUILTIN_PLUGINS

    if entry.kind == integrations.KIND_SEARCH:
        return ("websearch",)
    if entry.kind == integrations.KIND_VOICE:
        return (entry.id,)
    own = (entry.name,) if entry.kind == integrations.KIND_MODEL or entry.name in _POOLED_VIDEO else ()
    media = (f"cloud-image-{entry.name}", f"cloud-video-{entry.name}")
    return (*own, *(name for name in media if name in BUILTIN_PLUGINS), *_SENT_TOO.get(entry.name, ()))


def _service(entry) -> Credential:
    name = entry.display_name
    if entry.kind == integrations.KIND_SEARCH:
        affects, tools = f"web searches through {name}; the other search services still answer", ("web_search",)
    elif entry.kind == integrations.KIND_VIDEO:
        affects, tools = f"videos made by {name}", ("video_generate",)
        if entry.name == "fal":
            affects, tools = f"videos and images made by {name}", ("video_generate", "image_generate")
    elif entry.kind == integrations.KIND_IMAGE:
        affects, tools = f"images made by {name}", ("image_generate",)
    elif entry.kind == integrations.KIND_VOICE:
        affects, tools = f"speech in a voice set to {name}", ("speak", "text_to_speech")
    else:
        affects, tools = f"replies from {name} models, in chats, agents and jobs that use them", ()
        if entry.name in _MAKES_IMAGES:
            affects, tools = f"{affects}; images made by {name}", ("image_generate",)
        if entry.name == "openai-responses":
            affects += ("; replies from the server in OPENAI_BASE_URL, when it asks for this key"
                        "; speech in the voice openai, when voice.speech_server_url is OpenAI's own service")
            tools = (*tools, "text_to_speech")
    pooled = entry.kind == integrations.KIND_MODEL or (
        entry.kind == integrations.KIND_VIDEO and entry.name in _POOLED_VIDEO)
    return Credential(entry.id, entry.kind, name, tuple(entry.keys), (affects,), tools,
                      pool=entry.name if pooled else "", sent_by=_senders(entry), service=entry.name)


_ONLY_REMOTE = "only needed when {} is set to a service that asks for a key of its own"
_BEFORE_FIRST_START = "Set your own only before the hub's first start in a new data folder: {}"
_NO_READER = "nothing in this build reads it: the text-message plugin it belonged to was removed"

_NOT_SHOWN = "Nerva does not read what is said about it"
_SIGNS = "requests are signed with it and do not carry it"
_ROLES = "`nerva doctor --providers` asks about it at the role's own address"

#: H290: what the governed writes, posts and calls send, each once you approve it:
#: (the egress identities, title, stored names, what stops without it, seconds it is good for).
_CONNECTORS: tuple[tuple[tuple[str, ...], str, tuple[str, ...], str, int], ...] = (
    (("writeback_notion",), "Notion writes", ("notion_api_key",), "pages and notes written to Notion", 0),
    (("writeback_github", "skill-publish"), "GitHub writes", ("github_token",),
     "issues, comments and reviews written to GitHub, and publishing a skill there", 0),
    (("writeback_github_pr", "git-review"), "GitHub pull requests", ("github_pr_token",),
     "pull requests on GitHub, and pushing a branch there from Code Review", 0),
    (("writeback_google_calendar",), "Google Calendar writes", ("google_oauth_token",),
     "events written to Google Calendar from a transcript or a connector card", _HOUR),
    (("writeback_linear",), "Linear", ("linear_token",), "issues made in Linear", 0),
    (("writeback_asana",), "Asana", ("asana_token",), "tasks made in Asana", 0),
    (("writeback_trello",), "Trello", ("trello_token", "trello_api_key"), "cards made in Trello", 0),
    (("writeback_todoist",), "Todoist", ("todoist_token",), "tasks made in Todoist", 0),
    (("writeback_clickup",), "ClickUp", ("clickup_token",), "tasks made in ClickUp", 0),
    (("writeback_gsheets",), "Google Sheets", ("gsheets_token",), "rows added to Google Sheets", _HOUR),
    (("writeback_m365",), "Microsoft 365", ("m365_token",), "mail drafts made in Outlook", _HOUR),
    (("social_x",), "X", ("x_api_token",), "posts, replies and messages on X", 2 * _HOUR),
    (("call_twilio",), "Twilio calls", ("twilio_auth_token",), "phone calls through Twilio", 0),
    (("call_telnyx",), "Telnyx calls", ("telnyx_api_key",), "phone calls through Telnyx", 0),
)
#: How a credential stored by name is written in :attr:`Credential.names`.
NAMED = "secret:"


def _connector(senders: tuple[str, ...], title: str, names: tuple[str, ...], affects: str, lives: int) -> Credential:
    target = senders[0].partition("_")[2]
    return Credential(f"connector.{target.replace('_', '-')}", "connector", title, tuple(NAMED + name for name in names),
                      (affects,), every=len(names) > 1, sent_by=senders, lives=lives,
                      service="github" if target.startswith("github") else target)


#: The credentials no panel row of the Integrations catalog carries.
_REST: tuple[Credential, ...] = (
    Credential("app.google", "account", "Google app (client id and secret)",
               ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET"),
               ("signing in to Google, so Gmail and Google Calendar in chats and briefings, and renewing that "
                "sign-in",), every=True, sent_by=("google-calendar",)),
    Credential("account.gmail", "account", "Gmail access", ("GMAIL_ACCESS_TOKEN",),
               ("reading mail",), plugin="gmail", sign_in="google", lives=_HOUR),
    Credential("account.google-calendar", "account", "Google Calendar access", ("GOOGLE_CALENDAR_TOKEN",),
               ("reading and planning events",), plugin="google-calendar", sign_in="google", lives=_HOUR),
    Credential("app.spotify", "account", "Spotify app (client id and secret)",
               ("SPOTIFY_CLIENT_ID", "SPOTIFY_CLIENT_SECRET"),
               ("signing in to Spotify, and renewing that sign-in",), plugin="spotify", every=True),
    Credential("account.spotify", "account", "Spotify access", ("SPOTIFY_ACCESS_TOKEN",),
               ("music control through Spotify",), plugin="spotify", sign_in="spotify", lives=_HOUR),
    Credential("account.spotify-refresh", "account", "Spotify renewal", ("SPOTIFY_REFRESH_TOKEN",),
               ("music control once the Spotify access runs out; renewing needs the Spotify app too",),
               plugin="spotify", sign_in="spotify"),
    Credential("app.nous", "account", "Nous app (client id)", ("JARVIS_NOUS_CLIENT_ID",),
               ("signing in to Nous, and the models that sign-in opens",),
               not_read="it only names the app; what the sign-in is worth is on the Nous row of Integrations"),
    Credential("channel.telegram", "channel", "Telegram bot", ("TELEGRAM_BOT_TOKEN",),
               ("chatting with Nerva on Telegram, and the messages, approvals and alerts it sends you there",),
               ("channel_send",), plugin="telegram"),
    Credential("channel.telegram.proxy", "channel", "Proxy for the Telegram bot", ("TELEGRAM_PROXY",),
               ("reaching Telegram from a network that blocks it",), plugin="telegram",
               unset="the bot goes out like the rest of the hub", not_read=_NOT_SHOWN),
    Credential("network.proxy", "network", "Proxy for everything Nerva opens to the internet", ("JARVIS_PROXY",),
               ("reaching the internet from a network that lets nothing out by itself",),
               unset="what this computer declares applies (HTTPS_PROXY), else Nerva goes out directly"),
    *(Credential(f"local.{server}", "model", f"{label} on this computer or network", (name,),
                 (f"replies from {label}, when that server asks for a key",),
                 unset=f"only needed when {label} asks for one; it is sent to that server's address only",
                 not_read="a server that asks for no key answers with any")
      for (server, name), label in zip(integrations.LOCAL_SERVER_KEYS.items(), ("LM Studio", "Ollama"), strict=True)),
    Credential("plugin.n8n", "plugin", "n8n", ("N8N_API_KEY",), ("n8n workflows",), plugin="n8n"),
    Credential("plugin.postiz", "plugin", "Postiz", ("POSTIZ_API_KEY",), ("social posts through Postiz",),
               plugin="postiz"),
    Credential("plugin.revenuecat", "plugin", "RevenueCat", ("REVENUECAT_API_KEY",), ("revenue figures",),
               plugin="revenuecat"),
    Credential("plugin.meta-ads", "plugin", "Meta Ads", ("META_ADS_ACCESS_TOKEN",), ("ad campaign figures",),
               plugin="meta-ads"),
    Credential("plugin.oracle-bridge", "plugin", "GitHub (repository watch)", ("GITHUB_TOKEN",),
               ("pull requests and check results of the watched repository",), plugin="oracle-bridge", service="github",
               unset="a public repository's commits are read without it"),
    Credential("plugin.crm-sync", "plugin", "Notion", ("plugins.notion_integration_token",),
               ("the contact list kept in Notion",), plugin="crm-sync"),
    Credential("plugin.balance-ing", "plugin", "ING account",
               ("plugins.gecko_ing_client_id", "plugins.gecko_ing_client_secret"),
               ("bank balances read from ING",), plugin="balance", every=True,
               unset="balances can come from the bank's CSV export instead (plugins.gecko_csv_path)"),
    Credential("plugin.balance-libra", "plugin", "Libra Bank account", ("plugins.gecko_libra_token",),
               ("bank balances read from Libra Bank",), plugin="balance",
               unset="balances can come from the bank's CSV export instead (plugins.gecko_csv_path)"),
    Credential("plugin.analytics", "plugin", "Google Analytics 4", ("plugins.stark_ga4_service_account",),
               ("copying the local analytics to Google Analytics",), plugin="analytics",
               unset="the analytics on this computer work without it; it counts only with plugins.stark_ga4_enabled on",
               not_read=_SIGNS),
    Credential("plugin.homebridge", "plugin", "Homebridge", ("HOMEBRIDGE_TOKEN",),
               ("home devices behind Homebridge",), plugin="homebridge"),
    Credential("plugin.iot-control", "plugin", "Tuya", ("plugins.tuya_client_id", "plugins.tuya_secret"),
               ("home devices behind Tuya",), plugin="iot-control", every=True, not_read=_SIGNS),
    Credential("plugin.twilio", "plugin", "Twilio", ("plugins.twilio_auth_token",), ("nothing",), unset=_NO_READER, not_read=_NO_READER),
    *(_connector(*line) for line in _CONNECTORS),
    Credential("role.vision", "role", "Vision role", ("JARVIS_ROLE_VISION_KEY", "JARVIS_VLM_KEY"),
               ("describing pictures with a model behind its own address",),
               unset=_ONLY_REMOTE.format("the vision role"), not_read=_ROLES),
    Credential("role.video", "role", "Video role", ("JARVIS_ROLE_VIDEO_KEY",),
               ("describing videos with a model behind its own address",), ("video_analyze",),
               unset=_ONLY_REMOTE.format("the video role"), not_read=_ROLES),
    *(Credential(f"role.video-fallback-{slot}", "role", f"Video role, fallback {slot}",
                 (f"JARVIS_ROLE_VIDEO_FALLBACK_{slot}_KEY",), ("the next model asked to describe a video",),
                 ("video_analyze",), unset=_ONLY_REMOTE.format("that fallback"), not_read=_ROLES) for slot in range(1, 5)),
    Credential("role.approval-judge", "role", "Approval judge role", ("JARVIS_ROLE_APPROVAL_JUDGE_KEY",),
               ("the advice a second model gives on an approval",), unset=_ONLY_REMOTE.format("the approval judge"),
               not_read=_ROLES),
    Credential("memory.neo4j", "memory", "Neo4j", ("NEO4J_PASSWORD",),
               ("the knowledge graph kept in Neo4j",),
               unset="only needed when you keep the graph in Neo4j; the hub then tries Neo4j's own first password",
               not_read=_NOT_SHOWN),
    Credential("memory.copilot", "memory", "Memory copilot", ("NERVA_MEMORY_COPILOT_TOKEN",),
               ("recall through the memory copilot on this computer",),
               unset="only needed when that copilot asks for one", not_read=_NOT_SHOWN),
    Credential("workspace.sso", "workspace", "Nerva Workspace sign-in proxy", ("NERVA_WORKSPACE_SSO_SECRET",),
               ("signing in to Nerva Workspace through your company's sign-in proxy",),
               unset="only needed when such a proxy signs people in (NERVA_WORKSPACE_SSO_HEADER names its header)"),
    Credential("workspace.setup-code", "workspace", "Nerva Workspace setup code", ("NERVA_WORKSPACE_SETUP_CODE",),
               ("making the first Nerva Workspace account with a code you chose",),
               unset="the hub makes a code when one is first needed, in business/setup-code.txt in its data folder"),
    Credential("hub.admin-token", "hub", "Admin token", ("JARVIS_ADMIN_TOKEN",),
               ("settings and other admin pages from another device",),
               unset="those pages work on this computer, and with an admin token the hub issued"),
    Credential("hub.oidc-client", "hub", "Sign-in with an identity provider", ("JARVIS_OIDC_CLIENT_SECRET",),
               ("signing in as the owner with an account at your identity provider",),
               unset="only needed when the provider gave this hub a secret; a public client has none"),
    Credential("hub.user-token", "hub", "User token", ("JARVIS_USER_TOKEN",), ("chatting from another device",),
               unset="chats work on this computer, and with a user token the hub issued"),
    Credential("hub.audit-key", "hub", "Audit log key", ("JARVIS_AUDIT_KEY",),
               ("the hardened mode: the hub does not start in it without this key",),
               unset="the hub makes a key of its own; only the hardened mode (NERVA_HARDENED=1) asks for yours",
               caution="Entries written before with another key no longer verify", needed_by="JARVIS_HARDENED"),
    Credential("hub.secret-key", "hub", "Key of the encrypted store", ("JARVIS_SECRET_KEY",),
               ("reading the keys and tokens kept in the hub's store",),
               unset="the hub makes one on first use, in a file beside the store",
               caution=_BEFORE_FIRST_START.format("what the store already holds cannot be read with another key")),
    Credential("hub.token-key", "hub", "Key of the saved sign-ins", ("JARVIS_TOKEN_KEY",),
               ("reading the saved Google and Spotify sign-ins",),
               unset="the hub makes one on first use, in a file beside them",
               caution=_BEFORE_FIRST_START.format("sign-ins already saved cannot be read with another key")),
    Credential("hub.backup-key", "hub", "Backup key", ("JARVIS_BACKUP_KEY",),
               ("opening a backup on another computer",),
               unset="the hub uses NERVA_SECRET_KEY, or makes a key outside the data folder; keep a copy of that key",
               caution="Backups made before still need the earlier key"),
    Credential("hub.sync-key", "hub", "Device sync key", ("JARVIS_E2E_SYNC_KEY",),
               ("encrypted sync of settings and skills between your hubs",),
               unset="only needed once that sync is on (NERVA_E2E_SYNC)", needed_by="JARVIS_E2E_SYNC"),
    Credential("hub.a2a-key", "hub", "Agent card key", ("JARVIS_A2A_KEY",),
               ("the signature on the card this hub shows other agents",), unset="the card is shown unsigned"),
    Credential("hub.room-key", "hub", "Room handover key", ("JARVIS_ROOM_FENCING_SECRET",),
               ("the signature on a room handed from one hub to another",),
               unset="only needed when several hubs share rooms"),
    Credential("hub.skill-signing-key", "hub", "Skill signing key", ("JARVIS_SKILL_SIGNING_KEY",),
               ("the signature on a skill package",),
               unset="packages carry a plain content hash, which shows damage but not who made them"),
    Credential("hub.hermes-bridge-token", "hub", "Hermes bridge token", ("JARVIS_HERMES_BRIDGE_TOKEN",),
               ("the managed Hermes service",),
               unset="the hub makes a new one for each run of that service and hands it over; do not set it yourself"),
    Credential("hub.mcp-signing-key", "hub", "Signing key for MCP tokens", ("mcp.oauth_secret",),
               ("the tokens of programs that ask this hub over MCP",),
               unset="the hub makes one and keeps it",
               caution="Tokens already handed out stop working when the key changes"),
)


def entries() -> list[Credential]:
    """Every credential this build declares: the Integrations panel's services first."""
    return [*map(_service, integrations.entries()), *map(_carried, _REST)]


def _carried(row: Credential) -> Credential:
    """A plugin's credential goes out with that plugin's requests, unless the row says otherwise."""
    if row.sent_by or row.not_read or not row.plugin:
        return row
    return replace(row, sent_by=(row.plugin,))


def tools() -> list[Credential]:
    """H290: the credentials that open a tool, a service or an account, without the hub's own keys."""
    return [row for row in entries() if row.kind not in _NOT_A_TOOL and row.unset != _NO_READER]


def of_plugin(plugin_id: str) -> list[Credential]:
    """What one plugin declares that it needs."""
    return [row for row in map(_carried, _REST) if row.plugin == plugin_id and row.unset != _NO_READER]


def of_service(entry) -> Credential:
    """The row of one service of the Integrations panel."""
    return _service(entry)


def readers(rows: list[Credential]) -> dict[str, list[str]]:
    """Name -> the ids of every row that reads it."""
    out: dict[str, list[str]] = {}
    for row in rows:
        for name in row.names:
            out.setdefault(name, []).append(row.id)
    return out


__all__ = ["Credential", "entries", "readers"]
