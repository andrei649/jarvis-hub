"""
plugins.py — Plugin system for opt-in third-party integrations.

Each plugin declares a manifest with its network scope, data scope,
and which agents it serves. The core blocks any request outside the
declared permissions.
"""

import dataclasses
import logging
import time
from dataclasses import dataclass, field
from enum import Enum
from urllib.parse import urlparse

from agents.core.automation_contracts import ContractTemplate, predicate

logger = logging.getLogger("jarvis.plugins")


class NetworkAccess(Enum):
    NONE = "none"          # No network access (default for Frigga)
    LAN = "lan"            # Local network only (Pi, printer, homebridge)
    RESTRICTED = "restricted"  # Specific domains only
    FULL = "full"          # Any outbound (use with caution)


class DataScope(Enum):
    LOCAL_ONLY = "local_only"     # Data never leaves the machine
    PROCESSED = "processed"       # Data is processed locally, only metadata/results sent
    TRANSMITTED = "transmitted"   # Data is transmitted to third-party (e.g., cloud LLM)


@dataclass
class PluginManifest:
    id: str
    name: str
    version: str
    description: str
    network_access: NetworkAccess
    data_scope: DataScope
    allowed_domains: list[str] = field(default_factory=list)
    agents_served: list[str] = field(default_factory=list)
    enabled: bool = True
    #: H414: whether the plugin may make its own model calls through the plugin LLM
    #: facade (``PluginManager.llm_for``). Those calls run on the strict-local auxiliary
    #: rail whatever the plugin's network or data scope says; a plugin that does not
    #: declare this gets a refusal, not a route. No shipped plugin declares it yet.
    llm_access: bool = False
    #: H414: what the plugin hears of the answers in the chats (``stream_observers.py``): "" nothing,
    #: "counts" when they begin, go on and end, "text" the words too, for a plugin without a network.
    stream_access: str = ""


# Built-in plugin manifests
BUILTIN_PLUGINS = {
    "weather": PluginManifest(
        id="weather",
        name="Weather (wttr.in)",
        version="0.1.0",
        description="Real-time weather data from wttr.in",
        network_access=NetworkAccess.RESTRICTED,
        data_scope=DataScope.PROCESSED,
        allowed_domains=["wttr.in"],
        agents_served=["all"],
    ),
    "news": PluginManifest(
        id="news",
        name="News (BBC RSS)",
        version="0.1.0",
        description="News headlines from BBC RSS feeds",
        network_access=NetworkAccess.RESTRICTED,
        data_scope=DataScope.PROCESSED,
        allowed_domains=["feeds.bbci.co.uk", "www.hotnews.ro", "www.stiripesurse.ro"],
        agents_served=["all"],
    ),
    "stock-quotes": PluginManifest(
        id="stock-quotes",
        name="Stock Quotes (Stooq)",
        version="0.1.0",
        description="Keyless delayed stock/ETF/index quotes from Stooq's public CSV feed",
        network_access=NetworkAccess.RESTRICTED,
        data_scope=DataScope.PROCESSED,
        allowed_domains=["stooq.com", "stooq.pl"],
        agents_served=["all"],
    ),
    "cloud-image": PluginManifest(
        id="cloud-image", name="Approved OpenAI image generation", version="0.1.0",
        description="One explicitly approved image POST; validated local artifact completion",
        network_access=NetworkAccess.RESTRICTED, data_scope=DataScope.TRANSMITTED,
        allowed_domains=["api.openai.com"], agents_served=["jarvis"],
    ),
    "cloud-image-fal": PluginManifest(
        id="cloud-image-fal", name="Approved FAL image generation", version="0.1.0",
        description="One explicitly approved FAL image POST and bounded media download",
        network_access=NetworkAccess.RESTRICTED, data_scope=DataScope.TRANSMITTED,
        allowed_domains=["fal.run", "fal.media"], agents_served=["jarvis"], enabled=False,
    ),
    "cloud-image-codex": PluginManifest(
        id="cloud-image-codex", name="Approved Codex OAuth image generation", version="0.1.0",
        description="One explicitly approved native Codex image POST; validated local artifact",
        network_access=NetworkAccess.RESTRICTED, data_scope=DataScope.TRANSMITTED,
        allowed_domains=["chatgpt.com"], agents_served=["jarvis"], enabled=False,
    ),
    "cloud-image-openrouter": PluginManifest(
        id="cloud-image-openrouter", name="Approved OpenRouter image generation", version="0.1.0",
        description="One selected-model image POST and admitted credential-free result download",
        network_access=NetworkAccess.RESTRICTED, data_scope=DataScope.TRANSMITTED,
        allowed_domains=["openrouter.ai"], agents_served=["jarvis"], enabled=False,
    ),
    "cloud-image-krea": PluginManifest(
        id="cloud-image-krea", name="Approved Krea image generation", version="0.1.0",
        description="One image POST, bounded job polling and admitted credential-free result download",
        network_access=NetworkAccess.RESTRICTED, data_scope=DataScope.TRANSMITTED,
        # Current Krea API examples return gen.krea.ai/images/...; never infer
        # additional CDN domains from a provider response or donor fixture.
        allowed_domains=["api.krea.ai", "gen.krea.ai"], agents_served=["jarvis"], enabled=False,
    ),
    "cloud-image-xai": PluginManifest(
        id="cloud-image-xai", name="Approved xAI image generation", version="0.1.0",
        description="One selected-model generation or owned-artifact edit and local completion",
        network_access=NetworkAccess.RESTRICTED, data_scope=DataScope.TRANSMITTED,
        # The provider REST reference documents imgen.x.ai generation/edit results.
        allowed_domains=["api.x.ai", "imgen.x.ai"], agents_served=["jarvis"], enabled=False,
    ),
    "cloud-image-deepinfra": PluginManifest(
        id="cloud-image-deepinfra", name="Approved DeepInfra image generation", version="0.1.0",
        description="Approved catalog GET and separate single-image generation POST",
        network_access=NetworkAccess.RESTRICTED, data_scope=DataScope.TRANSMITTED,
        allowed_domains=["api.deepinfra.com"], agents_served=["jarvis"], enabled=False,
    ),
    # G19 (H516): adopted Hermes video providers. Shipped disabled like the cloud-image
    # manifests; the video runtime treats one as on only while the owner has chosen that
    # provider with consent (JARVIS_VIDEO_PROVIDER). Each reaches its own hosts only.
    "cloud-video-fal": PluginManifest(
        id="cloud-video-fal", name="Approved FAL video generation", version="0.1.0",
        description="One approved FAL queue job (submit, status polls, result) and a capped video download",
        network_access=NetworkAccess.RESTRICTED, data_scope=DataScope.TRANSMITTED,
        allowed_domains=["queue.fal.run", "fal.media"], agents_served=["jarvis"], enabled=False,
    ),
    "cloud-video-xai": PluginManifest(
        id="cloud-video-xai", name="Approved xAI video generation", version="0.1.0",
        description="One approved xAI Imagine video job (generate, edit or extend) and a capped download",
        network_access=NetworkAccess.RESTRICTED, data_scope=DataScope.TRANSMITTED,
        # The REST reference serves finished videos from vidgen.x.ai.
        allowed_domains=["api.x.ai", "vidgen.x.ai"], agents_served=["jarvis"], enabled=False,
    ),
    "cloud-video-deepinfra": PluginManifest(
        id="cloud-video-deepinfra", name="Approved DeepInfra video generation", version="0.1.0",
        description="One approved DeepInfra video job and a capped download from api.deepinfra.com",
        network_access=NetworkAccess.RESTRICTED, data_scope=DataScope.TRANSMITTED,
        allowed_domains=["api.deepinfra.com"], agents_served=["jarvis"], enabled=False,
    ),
    # H517: the search and video programs the owner registered as data (media_backend_catalog). Its
    # hosts are those of the registered searches; a video goes to one exact loopback address.
    "own-media-backend": PluginManifest(
        id="own-media-backend", name="Your own media backends", version="0.1.0",
        description="Searches and videos asked of a backend the owner registered, at its own address only",
        network_access=NetworkAccess.RESTRICTED, data_scope=DataScope.PROCESSED,
        allowed_domains=[], agents_served=["all"],
    ),
    # H008: the owner's own "do my keys work?" (llm/key_checks.py). A separate identity, so
    # that a key check never needs a generating plugin switched on, and its failures never
    # open the breaker of the search a turn depends on.
    "provider-key-check": PluginManifest(
        id="provider-key-check", name="Provider key check", version="0.1.0",
        description="One free request per saved service key, only when the owner asks whether the keys work",
        network_access=NetworkAccess.RESTRICTED, data_scope=DataScope.PROCESSED,
        allowed_domains=["api.tavily.com", "api.exa.ai", "api.search.brave.com", "api.parallel.ai",
                         "api.fal.ai", "api.krea.ai", "api.elevenlabs.io", "api.fish.audio", "chatgpt.com"],
        agents_served=["jarvis"],
    ),
    "cloud-llm": PluginManifest(
        id="cloud-llm",
        name="Cloud LLM Fallback",
        version="0.1.0",
        description="Optional Anthropic/OpenAI fallback for heavy reasoning",
        network_access=NetworkAccess.RESTRICTED,
        data_scope=DataScope.TRANSMITTED,
        allowed_domains=["api.anthropic.com", "api.openai.com", "generativelanguage.googleapis.com"],
        agents_served=["jarvis", "athena", "stark", "vision", "veronica"],
    ),
    "telegram": PluginManifest(
        id="telegram",
        name="Telegram Bot",
        version="0.1.0",
        description="Telegram bot for agent communication",
        network_access=NetworkAccess.RESTRICTED,
        data_scope=DataScope.TRANSMITTED,
        allowed_domains=["api.telegram.org"],
        agents_served=["all"],
    ),
    "gmail": PluginManifest(
        id="gmail",
        name="Gmail API",
        version="0.1.0",
        description="Read and compose emails",
        network_access=NetworkAccess.RESTRICTED,
        data_scope=DataScope.PROCESSED,
        allowed_domains=["gmail.googleapis.com", "www.googleapis.com", "oauth2.googleapis.com"],
        agents_served=["stark", "pepper", "veronica"],
    ),
    "google-calendar": PluginManifest(
        id="google-calendar",
        name="Google Calendar API",
        version="0.1.0",
        description="Read and manage calendar events",
        network_access=NetworkAccess.RESTRICTED,
        data_scope=DataScope.PROCESSED,
        allowed_domains=["www.googleapis.com", "oauth2.googleapis.com"],
        agents_served=["pepper"],
    ),
    "spotify": PluginManifest(
        id="spotify",
        name="Spotify Control",
        version="0.1.0",
        description="Music playback control and playlist management",
        network_access=NetworkAccess.RESTRICTED,
        data_scope=DataScope.PROCESSED,
        allowed_domains=["api.spotify.com", "accounts.spotify.com"],
        agents_served=["jerome"],
    ),
    "apple-health": PluginManifest(
        id="apple-health",
        name="Apple Health Sync",
        version="0.1.0",
        description="Read sleep, HRV, and activity data",
        network_access=NetworkAccess.LAN,
        data_scope=DataScope.LOCAL_ONLY,
        allowed_domains=[],
        agents_served=["hercules"],
    ),
    "homebridge": PluginManifest(
        id="homebridge",
        name="Homebridge Smart Home",
        version="0.1.0",
        description="Smart home device control via Homebridge",
        network_access=NetworkAccess.LAN,
        data_scope=DataScope.LOCAL_ONLY,
        allowed_domains=[],
        agents_served=["jarvis", "ultron"],
    ),
    "oracle-bridge": PluginManifest(
        id="oracle-bridge",
        name="Oracle Pipeline Weaver",
        version="0.1.0",
        description="Monitors GitHub for Claude commits, auto-pulls, runs tests, detects conflicts",
        network_access=NetworkAccess.RESTRICTED,
        data_scope=DataScope.PROCESSED,
        allowed_domains=["api.github.com"],
        agents_served=["oracle"],
    ),
    "system-control": PluginManifest(
        id="system-control",
        name="System Control",
        version="0.1.0",
        description="Restart/recover local host services (allowlisted argv, local-only, no network)",
        network_access=NetworkAccess.NONE,
        data_scope=DataScope.LOCAL_ONLY,
        allowed_domains=[],
        agents_served=["steve", "ultron", "jarvis"],
    ),
    "crm-sync": PluginManifest(
        id="crm-sync",
        name="Notion CRM Sync",
        version="0.1.0",
        description="Notion CRM pipeline leads database ingestion synchronizer",
        network_access=NetworkAccess.RESTRICTED,
        data_scope=DataScope.PROCESSED,
        allowed_domains=["api.notion.com"],
        agents_served=["stark", "veronica", "hephaestus"],
    ),
    "iot-control": PluginManifest(
        id="iot-control",
        name="Tuya SmartHome IoT Controller",
        version="0.1.0",
        description="Smart switch and local LAN loop Tuya socket command toggles",
        network_access=NetworkAccess.RESTRICTED,
        data_scope=DataScope.LOCAL_ONLY,
        allowed_domains=["openapi.tuya.com"],
        agents_served=["jarvis", "ultron"],
    ),
    # ── SEC-5b: previously-unmanifested networked plugins ─────────────────────
    # These reached the network with no manifest (→ fail-open / unrestricted).
    # Now each is gated by the egress boundary. Config/env-driven hosts (n8n,
    # SearXNG) carry no static allowlist and are augmented at
    # init via register_dynamic_domain(); see the plugins' constructors.
    "balance": PluginManifest(
        id="balance",
        name="Bank Balance Reader",
        version="0.1.0",
        description="Read-only account balances from ING / Libra bank APIs",
        network_access=NetworkAccess.RESTRICTED,
        data_scope=DataScope.PROCESSED,
        allowed_domains=["api.ing.com", "api.libra.ro"],
        agents_served=["all"],
    ),
    "analytics": PluginManifest(
        id="analytics",
        name="Google Analytics (GA4)",
        version="0.1.0",
        description="GA4 KPI reporting via the Analytics Data API",
        network_access=NetworkAccess.RESTRICTED,
        data_scope=DataScope.PROCESSED,
        allowed_domains=["analyticsdata.googleapis.com", "oauth2.googleapis.com"],
        agents_served=["all"],
    ),
    "websearch": PluginManifest(
        id="websearch",
        name="Web Search",
        version="0.1.0",
        description="Web search via Tavily / DuckDuckGo / (optional) SearXNG, Exa, Brave, Parallel",
        network_access=NetworkAccess.RESTRICTED,
        data_scope=DataScope.PROCESSED,
        # SearXNG host is config-driven (SEARXNG_URL) → registered dynamically. The last
        # three are the adopted Hermes providers (agents/vendor/hermes, ADOPT_LANE.md).
        allowed_domains=["api.tavily.com", "html.duckduckgo.com",
                         "api.exa.ai", "api.search.brave.com", "api.parallel.ai"],
        agents_served=["all"],
    ),
    # H041: web search and page reading through the owner's Nous Portal account, each off until he
    # turns it on (llm/nous_gateway.py). An address of his own (JARVIS_NOUS_TOOL_GATEWAY_URL) is
    # registered dynamically.
    "nous-gateway": PluginManifest(
        id="nous-gateway", name="Nous Portal tool gateway", version="0.1.0",
        description="Web searches and page reading through the owner's Nous Portal account, only for a tool he turned on",
        network_access=NetworkAccess.RESTRICTED, data_scope=DataScope.PROCESSED,
        allowed_domains=["firecrawl-gateway.nousresearch.com"], agents_served=["all"],
    ),
    # Hermes absorption 5a: the page reader (``web_extract``) gets its own egress
    # identity. No allowlist can describe "the public web", so the declaration is
    # FULL and honest rather than a RESTRICTED manifest that would refuse every real
    # page under strict egress. What still guards every fetch: SSRF resolution plus
    # IP pinning on every redirect hop, the kernel's plugin.egress mediation (the
    # e-stop), the per-plugin circuit breaker and the egress ledger. The scope is
    # PROCESSED like the search it pairs with: a read, whose request carries the URL
    # the model chose and nothing else — the same class as a search query — and the
    # tools refuse a URL that carries a stored secret before it leaves. TRANSMITTED is
    # reserved for the external-write surfaces the least-privilege profile fences
    # (CDX-11); a reader is not one. Search keeps its narrow identity. The manifest is
    # an egress identity of ``WebSearchPlugin.fetch_page``, not a separately wired
    # plugin — the HUD resolves it through the search plugin (``plugins/honesty.py``).
    "webread": PluginManifest(
        id="webread",
        name="Web Page Reader",
        version="0.1.0",
        description="Read one public web page named by the model or a task (web_extract)",
        network_access=NetworkAccess.FULL,
        data_scope=DataScope.PROCESSED,
        agents_served=["all"],
    ),
    # H414 — how quickly each model answers: it hears when answers begin and end, never the words.
    "reply-pace": PluginManifest(
        id="reply-pace",
        name="Reply pace",
        version="0.1.0",
        description="How long each model takes to begin and how fast it writes, from the answers in your chats",
        network_access=NetworkAccess.NONE,
        data_scope=DataScope.LOCAL_ONLY,
        agents_served=["all"],
        stream_access="counts",
    ),
    # G14 — the adopted Hermes A2A client tools call the owner's configured peers. The
    # allowlist is empty here and filled at call time with the configured peers' hosts
    # (``set_dynamic_domains``); the outbound runtime then pins each request to the exact
    # origin of a peer the call targets. A message is the owner's text sent to another
    # agent, so the scope is TRANSMITTED.
    "a2a": PluginManifest(
        id="a2a",
        name="A2A Peers (outbound)",
        version="0.1.0",
        description="Call the owner's configured A2A peer agents (discover, call, fan out)",
        network_access=NetworkAccess.RESTRICTED,
        data_scope=DataScope.TRANSMITTED,
        allowed_domains=[],
        agents_served=["all"],
    ),
    # H658 — a member hub calls the target hubs of its room links. The allowlist is filled
    # at call time with each link's host (``register_dynamic_domain``); a LAN target is
    # reached by an IP literal only. What crosses is the member's own call and arguments.
    "room-peers": PluginManifest(
        id="room-peers",
        name="Room Peers (remote room members)",
        version="0.1.0",
        description="Call the target hubs of this hub's remote room memberships (signed, pinned keys)",
        network_access=NetworkAccess.RESTRICTED,
        data_scope=DataScope.TRANSMITTED,
        allowed_domains=[],
        agents_served=["all"],
    ),
    # H409 - lifecycle events to the webhooks the owner registered. Only the hosts of those
    # that are on are reachable; on the LAN by an address, not a name.
    "outbound-webhooks": PluginManifest(
        id="outbound-webhooks",
        name="Outbound webhooks",
        version="0.1.0",
        description="Send signed lifecycle events (names, states and ids) to the addresses the owner registered",
        network_access=NetworkAccess.RESTRICTED,
        data_scope=DataScope.TRANSMITTED,
        allowed_domains=[],
        agents_served=["all"],
    ),
    # H091 - the messengers of channel packages the owner turned on. Only their declared hosts are
    # reachable, and only while they are on (``channels/packages.py`` fills the list).
    "packaged-channels": PluginManifest(
        id="packaged-channels",
        name="Messengers added by packages",
        version="0.1.0",
        description="Fetch messages from, and send answers to, the messengers the owner added as packages",
        network_access=NetworkAccess.RESTRICTED,
        data_scope=DataScope.TRANSMITTED,
        allowed_domains=[],
        agents_served=["all"],
    ),
    # H345 - the owner's other hubs and an organisation's skill mirror. Only their hosts are
    # reachable (filled from the configured list); on the LAN by an address, not a name. What
    # crosses is ciphertext, plus that hub's own user token to that hub.
    "e2e-sync": PluginManifest(
        id="e2e-sync",
        name="Encrypted Sync (own hubs, skill mirror)",
        version="0.1.0",
        description="Exchange encrypted settings and shared skills with the hubs the owner configured",
        network_access=NetworkAccess.RESTRICTED,
        data_scope=DataScope.TRANSMITTED,
        allowed_domains=[],
        agents_served=["all"],
    ),
    "kanban-attachments": PluginManifest(
        id="kanban-attachments",
        name="Kanban URL Attachments",
        version="0.1.0",
        description="Fetch one separately approved public URL into a Kanban task attachment",
        network_access=NetworkAccess.FULL,
        data_scope=DataScope.PROCESSED,
        agents_served=["all"],
    ),
    "n8n": PluginManifest(
        id="n8n",
        name="n8n Workflow Designer",
        version="0.1.0",
        description="Create/list/activate n8n workflows via its REST API",
        network_access=NetworkAccess.RESTRICTED,
        data_scope=DataScope.PROCESSED,
        # Base URL is config-driven (N8N_BASE_URL) → registered dynamically.
        allowed_domains=[],
        agents_served=["all"],
    ),
    "digest": PluginManifest(
        id="digest",
        name="Topic Digest Aggregator",
        version="0.1.0",
        description="Aggregate public RSS/Atom feeds (HN, Reddit, arXiv, YouTube, Google News)",
        network_access=NetworkAccess.RESTRICTED,
        data_scope=DataScope.PROCESSED,
        allowed_domains=["hnrss.org", "www.reddit.com", "export.arxiv.org",
                         "news.google.com", "www.youtube.com"],
        agents_served=["all"],
    ),
    # ── Guide-gap wave: business/marketing connectors ─────────────────────────
    "revenuecat": PluginManifest(
        id="revenuecat",
        name="RevenueCat Revenue Metrics",
        version="0.1.0",
        description="Read-only subscription-revenue overview from the RevenueCat API v2",
        network_access=NetworkAccess.RESTRICTED,
        data_scope=DataScope.PROCESSED,
        allowed_domains=["api.revenuecat.com"],
        agents_served=["jarvis", "stark", "gecko"],
    ),
    "meta-ads": PluginManifest(
        id="meta-ads",
        name="Meta Ads Insights",
        version="0.1.0",
        description="Read-only ad-account insights/campaign status from the Meta Marketing API",
        network_access=NetworkAccess.RESTRICTED,
        data_scope=DataScope.PROCESSED,
        allowed_domains=["graph.facebook.com"],
        agents_served=["jarvis", "stark"],
    ),
    "postiz": PluginManifest(
        id="postiz",
        name="Postiz Social Scheduler",
        version="0.1.0",
        description="Self-hosted Postiz queue reads + draft-first post scheduling",
        network_access=NetworkAccess.RESTRICTED,
        data_scope=DataScope.TRANSMITTED,
        # Base URL is config-driven (POSTIZ_URL) → registered dynamically.
        allowed_domains=[],
        agents_served=["jarvis", "stark", "veronica"],
    ),
    # Governed social writes (social.py) — one id per platform: social_<platform>.
    "social_x": PluginManifest(
        id="social_x",
        name="Social: X/Twitter",
        version="0.1.0",
        description="Governed X/Twitter post/reply/DM",
        network_access=NetworkAccess.RESTRICTED,
        data_scope=DataScope.TRANSMITTED,
        allowed_domains=["api.twitter.com"],
        agents_served=["all"],
    ),
    # Governed write-back (writeback.py) — one id per target: writeback_<target>.
    "writeback_notion": PluginManifest(
        id="writeback_notion",
        name="Write-back: Notion",
        version="0.1.0",
        description="Governed Notion page/block write-back",
        network_access=NetworkAccess.RESTRICTED,
        data_scope=DataScope.TRANSMITTED,
        allowed_domains=["api.notion.com"],
        agents_served=["all"],
    ),
    "writeback_github": PluginManifest(
        id="writeback_github",
        name="Write-back: GitHub",
        version="0.1.0",
        description="Governed GitHub issue/comment write-back",
        network_access=NetworkAccess.RESTRICTED,
        data_scope=DataScope.TRANSMITTED,
        allowed_domains=["api.github.com"],
        agents_served=["all"],
    ),
    "writeback_google_calendar": PluginManifest(
        id="writeback_google_calendar",
        name="Write-back: Google Calendar",
        version="0.1.0",
        description="Governed Google Calendar event write-back",
        network_access=NetworkAccess.RESTRICTED,
        data_scope=DataScope.TRANSMITTED,
        allowed_domains=["www.googleapis.com"],
        agents_served=["all"],
    ),
    # Governed outbound calls (autonomy/call_broker.py) — id per provider.
    "call_twilio": PluginManifest(
        id="call_twilio",
        name="Call: Twilio",
        version="0.1.0",
        description="Governed outbound voice via Twilio",
        network_access=NetworkAccess.RESTRICTED,
        data_scope=DataScope.TRANSMITTED,
        allowed_domains=["api.twilio.com"],
        agents_served=["all"],
    ),
    "call_telnyx": PluginManifest(
        id="call_telnyx",
        name="Call: Telnyx",
        version="0.1.0",
        description="Governed outbound voice via Telnyx",
        network_access=NetworkAccess.RESTRICTED,
        data_scope=DataScope.TRANSMITTED,
        allowed_domains=["api.telnyx.com"],
        agents_served=["all"],
    ),
}


def host_in_allowlist(host: str, allowed_domains: list[str]) -> bool:
    """True if *host* exactly matches an allowed domain or is a sub-domain of one.

    F-07: replaces the old ``any(d in host)`` substring test, which let
    ``api.openai.com.evil.example`` slip past an allowlist of ``api.openai.com``.
    Matching is now anchored: ``host == d`` or ``host`` ends with ``." + d``.
    """
    host = (host or "").lower().strip().rstrip(".")
    if not host:
        return False
    for d in allowed_domains or []:
        d = (d or "").lower().strip().rstrip(".")
        if d and (host == d or host.endswith("." + d)):
            return True
    return False


# ── SEC-5b: runtime allowlist augmentation ───────────────────────────────────
# Some networked plugins take their egress host from config/env (n8n
# N8N_BASE_URL, websearch SEARXNG_URL), so it
# can't be a static ``allowed_domains`` entry. Such a plugin registers its
# configured host once at init; the egress gate unions these in with the
# manifest's static allowlist. This keeps the strict-by-default boundary on
# (unregistered hosts are still blocked) without a FULL/unmanifested escape.
_DYNAMIC_DOMAINS: "dict[str, set[str]]" = {}


def register_dynamic_domain(plugin_id: str, url_or_host: str) -> None:
    """Allow *plugin_id* to reach the host in *url_or_host*.

    Accepts a full URL (``https://host:port/path``) or a bare host (``host:port``
    / ``host``). No-op on empty/unparseable input. Idempotent.
    """
    if not plugin_id or not url_or_host:
        return
    raw = str(url_or_host).strip()
    parsed = urlparse(raw if "//" in raw else "//" + raw)
    host = (parsed.hostname or "").lower().strip().rstrip(".")
    if host:
        _DYNAMIC_DOMAINS.setdefault(plugin_id, set()).add(host)


def set_dynamic_domains(plugin_id: str, urls_or_hosts) -> None:
    """Replace *plugin_id*'s runtime hosts with exactly these (an owner-edited list such as
    the A2A peers: a removed peer's host must stop being reachable)."""
    if not plugin_id:
        return
    hosts: set[str] = set()
    for raw in urls_or_hosts or ():
        raw = str(raw or "").strip()
        parsed = urlparse(raw if "//" in raw else "//" + raw)
        host = (parsed.hostname or "").lower().strip().rstrip(".")
        if host:
            hosts.add(host)
    _DYNAMIC_DOMAINS[plugin_id] = hosts


def dynamic_domains(plugin_id: str) -> list[str]:
    """Hosts registered at runtime for *plugin_id* (see register_dynamic_domain)."""
    return sorted(_DYNAMIC_DOMAINS.get(plugin_id, ()))


def _plugin_call_contract_template() -> ContractTemplate:
    """Contract form of the existing plugin permission gate."""
    def plugin_known(view, now):
        return view.get("manifest") is not None

    def plugin_enabled(view, now):
        return bool(view["manifest"].enabled)

    def agent_permitted(view, now):
        return bool(view["gate"]._agent_permitted(view["manifest"], view.get("agent_id", "")))

    def network_allowed(view, now):
        manifest = view["manifest"]
        target_domain = view.get("target_domain") or ""
        if manifest.network_access == NetworkAccess.NONE:
            # A no-network plugin making an HTTP call is unambiguously wrong —
            # mirror _enforce_egress instead of fail-open. With no target_domain
            # passed (the current production callers) this stays True, unchanged.
            return not target_domain
        if manifest.network_access == NetworkAccess.LAN:
            return True
        if manifest.network_access == NetworkAccess.RESTRICTED:
            if not target_domain:
                return True
            # Union the runtime-registered hosts (register_dynamic_domain), same
            # as egress enforcement — else config-driven hosts are falsely blocked.
            return host_in_allowlist(
                target_domain, manifest.allowed_domains + dynamic_domains(manifest.id)
            )
        if manifest.network_access == NetworkAccess.FULL:
            return True
        return False

    return ContractTemplate(kind="plugin_call", constraints=(
        predicate("plugin_known", plugin_known, reason="unknown_plugin"),
        predicate("plugin_enabled", plugin_enabled, reason="plugin_disabled"),
        predicate("agent_permitted", agent_permitted, reason="agent_not_served"),
        predicate("network_allowed", network_allowed, reason="network_not_allowed"),
    ), requires_approval=False)


PLUGIN_CALL_CONTRACT = _plugin_call_contract_template()


# ── CDX-11: least-privilege plugin posture ───────────────────────────────────
# By default a plugin that serves ``agents_served=["all"]`` is callable by every
# agent. For the hardened / design-partner profile that wildcard is too broad on
# **external-write** surfaces: 11 TRANSMITTED plugins (social_x, writeback_*,
# call_*, channel_*) serve "all", so any agent persona — incl. one steered by an
# injected prompt — can reach a third-party write. Under least-privilege
# hardening the "all" wildcard is NOT honored for TRANSMITTED plugins; such a
# plugin admits only an explicitly-served agent or an owner-declared grant
# (JARVIS_PLUGIN_GRANTS / add_grant). Read/LAN/local plugins keep their wildcard.
# Default is OFF — current behavior is unchanged unless the owner opts in.

def least_privilege_from_env() -> bool:
    """True when plugin least-privilege hardening is enabled via the environment.

    Honors ``JARVIS_PLUGIN_LEAST_PRIVILEGE`` (this feature's own switch) and the
    broader ``JARVIS_HARDENED`` preset (CDX-12), so the hardened profile flips
    this on without a separate flag.
    """
    from agents.core.env_config import env_flag
    return any(env_flag(var) for var in ("JARVIS_PLUGIN_LEAST_PRIVILEGE", "JARVIS_HARDENED"))


def grants_from_env() -> "dict[str, set[str]]":
    """Parse ``JARVIS_PLUGIN_GRANTS`` — a comma list of ``plugin_id:agent_id``
    pairs the owner declares to keep external-write plugins usable under
    hardening (e.g. ``social_x:veronica,writeback_github:stark``)."""
    from agents.core import safe_mode
    from agents.core.env_config import env_list

    out: dict[str, set[str]] = {}
    if safe_mode.enabled():
        # H275: a grant only widens access; safe mode keeps none of the owner's.
        if env_list("JARVIS_PLUGIN_GRANTS"):
            safe_mode.note("plugin_grants")
        return out
    for pair in env_list("JARVIS_PLUGIN_GRANTS"):
        pid, sep, agent = pair.strip().partition(":")
        if sep and pid.strip() and agent.strip():
            out.setdefault(pid.strip(), set()).add(agent.strip())
    return out


class PermissionGate:
    """
    Central gate that all agent-to-plugin calls pass through.
    Blocks any call that exceeds the plugin's declared permissions.
    """

    def __init__(self, least_privilege: "bool | None" = None):
        self.plugins: dict[str, PluginManifest] = {}
        # CDX-11 — resolve from env unless the caller pins it explicitly (tests).
        self.least_privilege = (
            least_privilege_from_env() if least_privilege is None else bool(least_privilege)
        )
        self._grants: dict[str, set[str]] = grants_from_env()
        # H610: what an update added and the owner has not reviewed (``plugin_permissions``), by plugin,
        # and the manifests as they came, for the plugins of which less is in force.
        self.waiting: dict = {}
        self._as_shipped: dict[str, PluginManifest] = {}
        #: "" when the record of the reviews is fine, else "unreadable" or "unwritable".
        self.review_store = ""
        self._load_builtins()
        self.apply_load_set()

    def _load_builtins(self):
        # H285: each gate holds its own copies, so switching a plugin off here (the
        # load set, a toggle) never reaches the module table or another gate.
        for plugin_id, manifest in BUILTIN_PLUGINS.items():
            self.register(dataclasses.replace(manifest))

    def apply_load_set(self) -> None:
        """H285: switch off the plugins the owner's load set names (``loadset.plugins_*``
        and the ``plugins.<id>`` switches). It only disables: a name that is not a
        registered plugin is reported, and nothing is enabled or registered here."""
        from agents.core import load_set, safe_mode

        if safe_mode.enabled():
            # H490: no plugin is built in safe mode; the gate refuses every one as well.
            for manifest in self.plugins.values():
                manifest.enabled = False
            safe_mode.note("plugins")
        lists = load_set.declared("plugins")
        load_set.begin("plugins")
        for plugin_id, manifest in self.plugins.items():
            if not load_set.permits("plugins", plugin_id, lists=lists):
                manifest.enabled = False
                load_set.note_skipped("plugins", plugin_id)
        load_set.finish("plugins", set(self.plugins), lists=lists)

    def register(self, manifest: PluginManifest):
        self.plugins[manifest.id] = manifest
        logger.info(f"Registered plugin: {manifest.id} ({manifest.network_access.value})")

    # ── H610: what an update added waits for the owner ────────────────────────
    def hold(self, plugin_id: str, waiting, narrowed: PluginManifest) -> None:
        """Put *narrowed* in force in place of the plugin's manifest until :meth:`release`."""
        self._as_shipped[plugin_id] = self.plugins[plugin_id]
        self.waiting[plugin_id] = waiting
        self.plugins[plugin_id] = narrowed

    def release(self, plugin_id: str) -> None:
        """The owner reviewed all that the plugin asks for. One he switched off stays off."""
        if plugin_id not in self.waiting:
            return
        enabled = self.wanted(plugin_id)
        del self.waiting[plugin_id]
        self.plugins[plugin_id] = dataclasses.replace(self._as_shipped.pop(plugin_id), enabled=enabled)

    def declared(self, plugin_id: str) -> "PluginManifest | None":
        """The manifest as it came with this version, with what still waits."""
        return self._as_shipped.get(plugin_id) or self.plugins.get(plugin_id)

    def held(self, plugin_id: str) -> bool:
        """Whether nothing of the plugin is in force until the owner has reviewed it."""
        return bool(getattr(self.waiting.get(plugin_id), "whole", False))

    def wanted(self, plugin_id: str) -> bool:
        """Whether the plugin is on as far as the owner is concerned, whatever waits for his review."""
        from agents.core import load_set, safe_mode

        if not self.held(plugin_id):
            return bool(getattr(self.plugins.get(plugin_id), "enabled", False))
        shipped = BUILTIN_PLUGINS.get(plugin_id) or self._as_shipped[plugin_id]
        return shipped.enabled and not safe_mode.enabled() and load_set.permits("plugins", plugin_id)

    def refusal(self, plugin_id: str) -> str:
        """Why nothing of the plugin may reach the network now, and what to do; "" when it may."""
        from agents.core import safe_mode

        manifest = self.plugins.get(plugin_id)
        if manifest is None or manifest.enabled:
            return ""
        if safe_mode.enabled():
            return f"the plugin '{plugin_id}' is off, as all plugins are in safe mode"
        if self.held(plugin_id):
            return (f"the plugin '{plugin_id}' asks for permissions that you have not reviewed; look at them "
                    f"under Build, Extensions, or with: nerva plugins review {plugin_id}")
        return f"the plugin '{plugin_id}' is switched off; see Build, Extensions, or: nerva plugins on {plugin_id}"

    def waits_note(self, plugin_id: str) -> str:
        """What to add to a refusal of a plugin that asks for more than is in force."""
        return ("" if plugin_id not in self.waiting else
                f"; an update gave it more, which waits for your review: nerva plugins review {plugin_id}")

    # ── CDX-11: per-agent grants + least-privilege identity check ─────────────
    def add_grant(self, plugin_id: str, agent_id: str) -> None:
        """Owner-declared grant: let *agent_id* use *plugin_id* even when
        least-privilege hardening withholds the ``"all"`` wildcard for it."""
        if plugin_id and agent_id:
            self._grants.setdefault(plugin_id, set()).add(agent_id)

    def grants(self, plugin_id: str) -> list[str]:
        """Agents the owner has explicitly granted for *plugin_id* (CDX-11)."""
        return sorted(self._grants.get(plugin_id, ()))

    def wildcard_restricted(self, plugin_id: str) -> bool:
        """True when hardening is active AND this plugin's ``"all"`` wildcard is an
        external-transmit surface that is therefore NOT honored — only explicitly
        served or owner-granted agents may call it. (Surfaces the posture for the
        HUD / `/plugins` listing.)"""
        manifest = self.plugins.get(plugin_id)
        return bool(
            manifest is not None
            and self.least_privilege
            and manifest.data_scope == DataScope.TRANSMITTED
            and "all" in manifest.agents_served
        )

    def _agent_permitted(self, manifest: PluginManifest, agent_id: str) -> bool:
        """Identity check with the CDX-11 least-privilege overlay.

        Served if explicitly listed or owner-granted. The ``"all"`` wildcard is
        honored too — EXCEPT under least-privilege hardening for TRANSMITTED
        (external-write) plugins, where the wildcard is withheld and only an
        explicit grant admits the agent. Read/LAN/local plugins keep the wildcard.
        """
        if agent_id in manifest.agents_served:
            return True
        if agent_id in self._grants.get(manifest.id, set()):
            return True
        if "all" in manifest.agents_served:
            if self.least_privilege and manifest.data_scope == DataScope.TRANSMITTED:
                return False  # wildcard withheld for external-transmit; needs a grant
            return True
        return False

    def check_call(self, plugin_id: str, agent_id: str, target_domain: str = "") -> bool:
        """
        Check if an agent is allowed to call a plugin.
        Returns True if allowed, False if blocked.
        """
        manifest = self.plugins.get(plugin_id)
        decision = PLUGIN_CALL_CONTRACT.evaluate({
            "gate": self,
            "plugin_id": plugin_id,
            "agent_id": agent_id,
            "target_domain": target_domain,
            "manifest": manifest,
        }, now=time.time())
        if decision.admissible:
            return True

        if decision.reason == "unknown_plugin":
            logger.warning(f"Plugin {plugin_id} not found — blocked")
            return False

        if decision.reason == "plugin_disabled":
            logger.warning(f"Plugin {plugin_id} is disabled — blocked")
            return False

        if decision.reason == "agent_not_served":
            logger.warning(f"Agent {agent_id} not served by plugin {plugin_id} — blocked")
            return False

        if decision.reason == "network_not_allowed":
            logger.warning(f"Domain {target_domain} not allowed by plugin {plugin_id} — blocked")
            return False

        logger.warning(f"Plugin call {plugin_id} denied by contract ({decision.reason})")
        return False

    def enable(self, plugin_id: str):
        manifest = self.plugins.get(plugin_id)
        if manifest and not self.held(plugin_id):      # H610
            manifest.enabled = True

    def disable(self, plugin_id: str):
        manifest = self.plugins.get(plugin_id)
        if manifest:
            manifest.enabled = False
            logger.info(f"Plugin {plugin_id} disabled")
