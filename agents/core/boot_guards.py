"""
boot_guards.py — O26-P0.6 (finding F6): one set of fail-closed boot checks.

The repo documents two entry points: ``python serve.py`` and
``python -m uvicorn agents.web:app``. The guards below used to live only in
``serve.py``, so the raw-uvicorn path silently skipped both the
unauthenticated-external-bind refusal (AUD-4 analog) and the hardened-profile
precondition check (CDX-12) — a "hardened" box started with an unkeyed audit
chain and never knew. They now live here and run from the app lifespan too,
so every entry point enforces the same posture. ``serve.py`` re-exports them.

A third guard (H23.30 / DRA-07 / DRA-14) refuses to start when a *parse-critical*
posture flag is set to a value no spelling recognizes — the boolean flags below and
the ``JARVIS_TASK_MEDIATION`` mode enum. It runs first, before anything constructs a
memory graph or a task queue. ``POSTURE_FLAGS`` (H274) enumerates every boolean switch
that changes the safety posture, with its declared default and its safe position; each
one whose default is *not* its safe position is parse-critical, because an unreadable
value falls back to that default (``env_config.truthy``) and would leave the wider
posture. ``docs/FLAGS.md`` documents the risk of each, and
``tests/test_h274_posture_flags.py`` holds the list to the code's read sites.

A fourth guard (Hermes absorption 5b) is the front door: an inbound channel that is
configured must be *guarded* — the inbound pairing gate on (its default), or a
per-channel allowlist of the owner's own ids — or the operator must have written
down ``JARVIS_CHANNEL_OPEN=1``. Otherwise the box refuses to start rather than
answer any stranger who finds the bot. The lifespan and serve.py load the ``.env``
files before these guards run (H273, ``env_provenance.load_hub_env``), so a token
that lives only in ``.env`` is judged too. ``assert_front_door`` bundles that guard
with the parse check of its two flags for a caller holding a mapping of its own.

Residual (documented, not silently ignored): a bind host passed only as a raw
uvicorn CLI flag (``--host 0.0.0.0`` without ``JARVIS_HOST``) is invisible to
the app; the lifespan check covers the env-driven deployments (systemd/Docker
templates use ``JARVIS_HOST``), and ``serve.py`` remains the canonical entry.

uvicorn's own forwarding-header allowlist (H691) is read from every place it can
be: ``FORWARDED_ALLOW_IPS``, ``UVICORN_FORWARDED_ALLOW_IPS``, and — when the process
is uvicorn's CLI — ``--forwarded-allow-ips`` on its command line
(``proxy_trust.assert_server_proxy_layer_within_trust``). A launcher that embeds
uvicorn some other way (``uvicorn.run(app, forwarded_allow_ips=...)`` from a script,
a gunicorn worker class) passes its value out of the app's sight; ``serve.py``
switches the layer off.

RB-2 — every ``JARVIS_<X>`` named here is also accepted as ``NERVA_<X>`` (the preferred
spelling). The process environment and each ``.env`` layer are folded onto the
``JARVIS_`` name before these guards run (``env_alias``), so a typo in
``NERVA_CHANNEL_OPEN`` is refused by the same parse check, and the guards that take a
mapping of the caller's own read it under either spelling (``_get``). A variable set
under both spellings with different values is refused first, by name
(``env_alias.refuse_conflicts``). A path-typed variable written out as the filesystem root
is not refused: it gets one ``[SECURITY]`` line naming it. (A path a ``.env`` builds from a
``${...}`` reference that nothing sets is refused where the file is loaded,
``env_provenance.judge``.)
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from typing import NamedTuple

_LOOPBACK_HOSTS = {"", "127.0.0.1", "::1", "localhost", "::ffff:127.0.0.1"}

#: H089 — the refusal that stopped this start, kept so the entry point can leave with its
#: status even when uvicorn's lifespan swallowed the exception (``serve.run_server``).
_LAST_REFUSAL: list = []


def _refuse(message: str):
    """H089: a boot guard's refusal is a *permanent* configuration failure — exit 78 from
    ``serve.py`` (sysexits EX_CONFIG), which the shipped service units do not restart on:
    no restart cures a mistyped flag, an open bind without a token or an unguarded bot.
    A ``SystemExit`` subclass carrying the same text, so every caller that expected the
    old ``SystemExit(message)`` still gets it."""
    from agents.core.env_alias import ConfigurationRefused

    refused = ConfigurationRefused(str(message), permanent=True)
    _LAST_REFUSAL[:] = [refused]
    return refused


def last_refusal():
    """The configuration refusal that stopped this start, or None."""
    return _LAST_REFUSAL[0] if _LAST_REFUSAL else None


class PostureFlag(NamedTuple):
    """One boolean switch that changes the safety posture (H274)."""

    name: str      # the canonical spelling (a hub variable's JARVIS_ name; NERVA_X is the same one)
    default: bool  # what every read site answers when it is unset or unreadable
    safe: bool     # the position that keeps the narrower posture
    risk: str      # what the other position costs, in a few words


#: H274 — every boolean environment switch that changes what Nerva may do without asking,
#: who can reach it, what leaves the machine, or which protection applies. Data only: each
#: owner module keeps reading its own flag through ``env_config.env_flag``;
#: ``tests/test_h274_posture_flags.py`` checks that every read site passes the default
#: declared here, that every boolean flag the runtime reads is either listed here or
#: classified as not posture-changing, and that ``docs/FLAGS.md`` has a row for each.
POSTURE_FLAGS: tuple[PostureFlag, ...] = (
    # Protections you switch on: an unreadable value would leave them off.
    PostureFlag("JARVIS_HARDENED", False, True,
                "off runs without the hardened profile: no required audit key, and the strict-egress "
                "and mutating-MCP overrides lift"),
    PostureFlag("JARVIS_STRICT_LOCAL", False, True, "off lets requests reach cloud models"),
    PostureFlag("JARVIS_REQUIRE_SIGNED_SKILLS", False, True,
                "off accepts skills that carry no valid signature"),
    PostureFlag("JARVIS_REQUIRE_REVIEWED_SKILLS", False, True,
                "off installs marketplace skills nobody moderated"),
    PostureFlag("JARVIS_PLUGIN_LEAST_PRIVILEGE", False, True,
                "off lets external-write plugins act for every agent they declare, without your grant"),
    PostureFlag("JARVIS_SAFE_MODE", False, True,
                "off loads the added skills, MCP servers and extensions that safe mode leaves out"),
    PostureFlag("JARVIS_PERMISSION_LEDGER", False, True,
                "off lets a first contact with an app, site, device, file root or terminal target "
                "pass without asking"),
    PostureFlag("NERVA_PUBLIC_PROFILE", False, True,
                "off is the private install, which seeds the owner's personal knowledge graph"),
    # Protections that ship on.
    PostureFlag("JARVIS_CHANNEL_PAIRING", True, True, "off answers every sender who finds the chat bot"),
    PostureFlag("JARVIS_STRICT_EGRESS", True, True,
                "off relaxes the outbound host checks on plugin and model traffic"),
    PostureFlag("JARVIS_STRICT_MODELS", True, True,
                "off only warns when routing picks a model outside an agent's approved list"),
    PostureFlag("JARVIS_LOG_REDACTION", True, True, "off writes secrets that reach a log line unmasked"),
    PostureFlag("JARVIS_LSP_REQUIRE_SANDBOX", True, True, "off starts language servers without the sandbox"),
    PostureFlag("JARVIS_MCP_STDIO_ENV_BASELINE", True, True,
                "off hands every stdio MCP server the hub's whole environment, keys included"),
    # Kill switches that ship on: an unreadable value would leave them on.
    PostureFlag("JARVIS_HOOKS", True, False, "on runs the owner's event hooks, commands included"),
    PostureFlag("JARVIS_LSP", True, False,
                "on starts third-party language servers after file writes in trusted workspaces"),
    PostureFlag("JARVIS_BROWSER_BROKER_ALLOW_LOOPBACK_HTTP", True, False,
                "on accepts browser artifact transfers over plain HTTP from loopback"),
    # Capabilities you switch on: an unreadable value leaves them off.
    PostureFlag("DEV_MODE", False, False, "on serves developer-only routes"),
    PostureFlag("JARVIS_ALLOW_INSECURE_BIND", False, False, "on accepts a network bind with no token"),
    PostureFlag("JARVIS_ALLOW_INSECURE_SIGNIN", False, False,
                "on allows browser sign-in over plain HTTP from the network"),
    PostureFlag("JARVIS_DISABLE_CSP", False, False, "on serves the HUD without its Content-Security-Policy"),
    PostureFlag("JARVIS_METRICS_ALLOW_ANY_HOST", False, False, "on answers /metrics under any Host name"),
    PostureFlag("JARVIS_CHANNEL_OPEN", False, False,
                "on lets a chat bot with no allowlist and pairing off answer anyone"),
    PostureFlag("JARVIS_A2A_ENABLED", False, False, "on opens the agent-to-agent endpoint"),
    PostureFlag("JARVIS_ROOM_PEERS", False, False, "on accepts room members who live on other machines"),
    PostureFlag("JARVIS_ROOM_PEERS_ALLOW_HTTP", False, False, "on talks to room peers over plain HTTP"),
    PostureFlag("NERVA_WORKSPACE", False, False, "on serves the Nerva Workspace sign-in and API"),
    PostureFlag("JARVIS_ACTION_KERNEL", False, False,
                "on lets granted reversible actions run without waiting in the inbox"),
    PostureFlag("JARVIS_SMART_APPROVALS", False, False, "on lets a model reviewer approve calls for you"),
    PostureFlag("JARVIS_UNIFIED_ACTION_API", False, False, "on arms house, media and desktop actions"),
    PostureFlag("JARVIS_COMPANY_MODE", False, False, "on works an approved goal across turns and restarts"),
    PostureFlag("JARVIS_FILE_TOOLS", False, False,
                "on lets the model read your files and, after approval, change them inside the roots"),
    PostureFlag("JARVIS_TERMINAL_TARGETS", False, False, "on arms the terminal_run tool"),
    PostureFlag("JARVIS_TERMINAL_LOCAL_HOST", False, False, "on runs approved commands on this machine"),
    PostureFlag("JARVIS_TERMINAL_SSH_HOST", False, False, "on runs approved commands on SSH hosts"),
    PostureFlag("JARVIS_DESKTOP_HOST", False, False, "on lets the desktop operator drive this machine's desktop"),
    PostureFlag("JARVIS_DESKTOP_ISOLATED", False, False,
                "on declares the desktop isolated, the second key for host desktop control"),
    PostureFlag("JARVIS_PLAYWRIGHT_HOST", False, False, "on runs the browser operator on this machine"),
    PostureFlag("JARVIS_BROWSER_ALLOW_PRIVATE_URLS", False, False,
                "on lets governed browsing reach LAN and loopback addresses"),
    PostureFlag("JARVIS_VOICE_COMMANDS", False, False, "on runs owner-approved voice command programs"),
    PostureFlag("JARVIS_MEDIA_DIRECTOR", False, False,
                "on gives the model gated tools that play media or speak on house devices"),
    PostureFlag("JARVIS_MCP_AUTOCONNECT", False, False, "on starts every saved MCP server, at boot or at its first use"),
    PostureFlag("JARVIS_MCP_HTTP_CLIENT", False, False, "on connects to remote MCP endpoints over HTTP"),
    PostureFlag("JARVIS_MCP_ROUTE_TOOLS", False, False,
                "on lets MCP clients read hub state through its read-only routes"),
    PostureFlag("JARVIS_MCP_MUTATING_TOOLS", False, False,
                "on, with the route tools, lets MCP clients call hub routes that change things"),
    PostureFlag("JARVIS_HERMES_ENABLED", False, False, "on runs the Hermes agent runtime beside the hub"),
    PostureFlag("JARVIS_PROVIDER_PLUGINS", False, False, "on lets signed model-provider packages be installed"),
    PostureFlag("JARVIS_MODEL_PULL", False, False, "on lets onboarding download models"),
    PostureFlag("JARVIS_OS_ALLOW_HARDLINKS", False, False, "on lets the Jarvis OS vault reader open hard links"),
    PostureFlag("JARVIS_PASSIVE_CAPTURE", False, False,
                "on feeds clipboard, browser and file context into memory"),
    PostureFlag("JARVIS_FAULT_INJECT", False, False,
                "on lets the test harness patch network, disk and clock calls in the running hub"),
    PostureFlag("JARVIS_WRITEBACK_LIVE", False, False,
                "on performs real writes to Notion, GitHub, calendars and the like after approval"),
    PostureFlag("JARVIS_SOCIAL_LIVE", False, False, "on posts to social accounts after approval"),
    PostureFlag("JARVIS_CALL_LIVE", False, False, "on places real phone calls after approval"),
    PostureFlag("JARVIS_E2E_SYNC", False, False,
                "on syncs encrypted configuration and skills with your other devices"),
    PostureFlag("JARVIS_ORACLE_WATCH", False, False, "on polls a GitHub repository every 30 seconds"),
    PostureFlag("JARVIS_ROLE_APPROVAL_JUDGE_ALLOW_REMOTE", False, False,
                "on sends queued approvals to a remote judge model"),
    PostureFlag("JARVIS_ROLE_VIDEO_ALLOW_REMOTE", False, False, "on sends video to a remote model"),
    PostureFlag("NERVA_CODEX_IMAGE_OAUTH_ENABLED", False, False,
                "on sends image prompts to the Codex image service with your OAuth token"),
)

#: name -> its entry; the refusal text quotes the entry's risk.
_POSTURE_BY_NAME = {flag.name: flag for flag in POSTURE_FLAGS}

# Flags whose *unrecognized* spelling resolves to the UNSAFE direction. The AUD-14 rule
# (``env_config.truthy``) sends junk to the flag's declared default, which is right
# everywhere the default is the safe position. NERVA_PUBLIC_PROFILE is the inverse: it is a
# default-off opt-in whose "on" position is the safe one, so ``NERVA_PUBLIC_PROFILE=pubic``
# reads as *private* and a public demo box seeds the owner's family into a stranger's graph
# (H23.30; tests/test_public_profile_seed_gate.py). A typo there must stop the boot rather
# than resolve to the default.
#
# JARVIS_CHANNEL_PAIRING and JARVIS_CHANNEL_OPEN (Hermes absorption 5b) decide whether a
# stranger who messages the bot is held or answered. Their defaults are the closed
# position, but an operator who typed a value meant to change the posture must be told
# the spelling was not understood rather than have the box guess which way they meant.
#
# H274: the same holds for every enumerated flag whose default is not its safe position —
# the protections you switch on (JARVIS_HARDENED, JARVIS_STRICT_LOCAL, …) and the kill
# switches that ship on (JARVIS_HOOKS, JARVIS_LSP, …) — so they are added from the table.
_PARSE_CRITICAL_BOOL_FLAGS = (
    "NERVA_PUBLIC_PROFILE",
    "JARVIS_CHANNEL_PAIRING",
    "JARVIS_CHANNEL_OPEN",
)
_PARSE_CRITICAL_BOOL_FLAGS += tuple(
    flag.name for flag in POSTURE_FLAGS
    if flag.default != flag.safe and flag.name not in _PARSE_CRITICAL_BOOL_FLAGS
)


def _get(env: Mapping[str, str], name: str):
    """*name* from a caller's mapping under either spelling (RB-2, the one pair rule)."""
    from agents.core.env_config import resolve_spellings

    return resolve_spellings(env, name)[0]


def _env_set(*names: str) -> Callable[[Mapping[str, str]], bool]:
    """A channel is configured when every one of *names* is non-empty after strip, or is
    bound to an external secret source (H254): that opens the same door, now or as soon as
    the source answers."""
    from agents.core.security.secret_sources import leases

    return lambda env: all(str(_get(env, n) or "").strip() or leases.LEASES.bound(n) for n in names)


class _InboundChannel(NamedTuple):
    name: str
    label: str                 # how the refusal names it ("telegram bot")
    configured: Callable[[Mapping[str, str]], bool]
    allowlist_env: str | None  # the owner's own sender ids, when the channel has such a knob


# Every inbound path the app wires that threads a ``sender`` into the gateway — that
# is, every door a stranger can knock on. Each entry mirrors the wiring condition in
# the app lifespan so the guard neither misses a wired door nor refuses one that is
# never wired. One door is outside this table on purpose: the admin-minted public
# widget (``routers/secrets.py``) is an intentionally anonymous door governed by its
# own token and the gateway rate limit, never by pairing.
# (Hermes absorption 5b)
_INBOUND_CHANNELS: tuple[_InboundChannel, ...] = (
    _InboundChannel("telegram", "telegram bot", _env_set("TELEGRAM_BOT_TOKEN"),
                    "TELEGRAM_ALLOWED_USER_IDS"),
)
#: An allowlist counts as a guard once it names at least this many ids.
_MIN_ALLOWLIST_IDS = 1


def assert_safe_bind(host: str) -> None:
    """Fail-closed on an unauthenticated external bind (mirrors WorldView AUD-4).

    Binding to a non-loopback address exposes the unauthenticated public routes
    (``/status``, ``/dashboard``, …) on the network, so we refuse to start unless
    the deployment is either authenticated (a ``JARVIS_USER_TOKEN`` /
    ``JARVIS_ADMIN_TOKEN`` is configured) or the insecure posture is explicitly
    acknowledged with ``JARVIS_ALLOW_INSECURE_BIND=1``. Loopback always allowed.
    """
    if host.strip().lower() in _LOOPBACK_HOSTS:
        return
    has_token = bool((_get(os.environ, "JARVIS_USER_TOKEN") or "").strip()
                     or (_get(os.environ, "JARVIS_ADMIN_TOKEN") or "").strip())
    from agents.core.env_config import env_flag
    ack = env_flag("JARVIS_ALLOW_INSECURE_BIND")
    if has_token or ack:
        print(f"[SECURITY] binding to non-loopback host {host!r} — public routes are "
              f"reachable from the network ({'authenticated' if has_token else 'INSECURE, acknowledged'}).")
        return
    raise _refuse(
        f"Refusing to bind to non-loopback host {host!r} without authentication.\n"
        "Set JARVIS_USER_TOKEN (and/or JARVIS_ADMIN_TOKEN) to require a credential for "
        "remote access, or set JARVIS_ALLOW_INSECURE_BIND=1 to accept an open bind. "
        "The default 127.0.0.1 keeps the hub loopback-only."
    )


def assert_hardened_posture() -> None:
    """Fail-closed on a mis-configured hardened profile (CDX-12).

    ``JARVIS_HARDENED=1`` requires its hard preconditions (today: a
    ``JARVIS_AUDIT_KEY`` so the audit log is HMAC-keyed). A hardened deployment
    that can't meet them is mis-configured, not merely suboptimal, so we refuse
    to start rather than run a weaker posture than the operator asked for.
    No-op when hardening is off.
    """
    from agents.core.security import hardened
    problems = hardened.enforce()
    if problems:
        raise _refuse(
            "Refusing to start with JARVIS_HARDENED=1:\n  - " + "\n  - ".join(problems)
        )


def _bool_flag_malformed(env: Mapping[str, str], name: str) -> bool:
    """``env_config.env_flag_is_malformed`` over an explicit mapping (Hermes absorption 5b).

    Same rule: unset, empty and whitespace-only are "use the default", not a mistake;
    only a deliberate value no spelling recognizes counts. The value never leaves here.
    """
    from agents.core.env_config import is_recognized_bool

    raw = _get(env, name)
    return raw is not None and str(raw).strip() != "" and not is_recognized_bool(raw)


def _unparseable_bool_flags(env: Mapping[str, str], names: tuple[str, ...]) -> None:
    """Raise the shared refusal for every flag in *names* that is set but unparseable."""
    from agents.core.env_alias import supplied_name
    from agents.core.env_config import resolve_spellings

    def spelled(name: str) -> str:
        # named as the operator spelled it (RB-2), so the line to fix can be found: the
        # NERVA_ key itself in a caller's mapping, else what the fold recorded
        used = resolve_spellings(env, name)[1] or name
        return used if used != name else supplied_name(name, env)

    bad = [name for name in names if _bool_flag_malformed(env, name)]
    if bad:
        # H274: one line per flag, saying what falling back to its default would have meant
        # (from POSTURE_FLAGS) — still the variable's name only, never the value.
        costs = []
        for name in bad:
            flag = _POSTURE_BY_NAME.get(name)
            if flag is not None:
                costs.append(f"  - {spelled(name)} (default {'on' if flag.default else 'off'}): "
                             f"{flag.risk}.")
        raise _refuse(
            "Refusing to start: unparseable value for " + ", ".join(spelled(name) for name in bad) + ".\n"
            "Use one of 1/true/yes/on or 0/false/no/off. An unrecognized spelling silently "
            "falls back to the flag's default, and for these flags that would decide a safety "
            "posture nobody chose — so this fails closed instead."
            + ("\n" + "\n".join(costs) if costs else "")
        )


def assert_parseable_posture_flags(environ: Mapping[str, str] | None = None) -> None:
    """Fail-closed on a set-but-unparseable posture flag (H23.30 residual).

    This does **not** change the AUD-14 parse: ``env_config`` stays the one parse home and
    still never raises, so ``env_flag("NERVA_PUBLIC_PROFILE")`` keeps returning the declared
    default for a typo. What changes is that the box no longer *starts* with that typo, so
    the operator fixes the spelling instead of shipping the wrong posture silently. Unset,
    empty and whitespace-only mean "unset", exactly as ``env_flag`` treats them.

    The message names the variable and the accepted spellings, never the offending value —
    ``env_config``'s module contract is that nothing here logs values, and a future entry in
    ``_PARSE_CRITICAL_BOOL_FLAGS`` may well be sensitive.

    ``environ`` is the mapping the boolean flags are read from (``os.environ`` by
    default) so a caller holding a loaded ``.env`` gets the same verdict the process
    env would; the task-mediation mode has no mapping form and is read from
    ``os.environ`` by its own helper. (Hermes absorption 5b)
    """
    env = os.environ if environ is None else environ
    # RB-2 — before any flag is parsed: one variable set under both spellings, differently.
    from agents.core.env_alias import refuse_conflicts, root_paths
    from agents.core.env_provenance import warn_root_paths

    refuse_conflicts(env)
    # A path the operator wrote out as the filesystem root boots, as it always did — and
    # says so, by name and once per variable (the load has usually said it already).
    warn_root_paths(root_paths(env), "the environment the hub starts with")
    _unparseable_bool_flags(env, _PARSE_CRITICAL_BOOL_FLAGS)
    # Same rule, non-boolean flag: JARVIS_TASK_MEDIATION selects the B7 tamper-evidence
    # posture (off|hold|enforce) and its default, `off`, is the UNPROTECTED position — so
    # `JARVIS_TASK_MEDIATION=enfroce` must stop the boot, not quietly disable mediation.
    from agents.core.autonomy.mediation_head_store import (
        MALFORMED_MODE_MESSAGE,
        task_mediation_mode_is_malformed,
    )

    if task_mediation_mode_is_malformed():
        raise _refuse(MALFORMED_MODE_MESSAGE)


def _count_allowlisted_ids(raw: str | None) -> int:
    """How many usable ids a comma-separated allowlist names.

    One parse, shared with the runtime gate (``pairing.parse_sender_allowlist``), so
    the guard cannot count an id the gate would not honour. Only the count leaves
    this function: the ids are the owner's, and nothing in a boot message should
    echo them. (Hermes absorption 5b)
    """
    from agents.core.channels.pairing import parse_sender_allowlist

    return len(parse_sender_allowlist(raw))


def _front_door_flags(env: Mapping[str, str]) -> tuple[bool, bool]:
    """``(pairing_on, open_acknowledged)`` read from one mapping (Hermes absorption 5b).

    The same defaults as ``pairing.pairing_enabled`` / ``channel_open_acknowledged``
    (on, off) through the same parse, so a caller handing in a captured environment
    gets the verdict that environment deserves — not a mix of its tokens with the
    process's flags. With ``os.environ`` the two agree by construction.
    """
    from agents.core.channels.pairing import CHANNEL_OPEN_ENV, PAIRING_ENV
    from agents.core.env_config import truthy

    return truthy(_get(env, PAIRING_ENV), True), truthy(_get(env, CHANNEL_OPEN_ENV), False)


def front_door_problem(environ: Mapping[str, str] | None = None, *, announce: bool = False) -> str | None:
    """The first of :func:`front_door_problems`, or None when every door is guarded."""
    problems = front_door_problems(environ, announce=announce)
    return problems[0] if problems else None


def front_door_problems(environ: Mapping[str, str] | None = None, *,
                        announce: bool = False) -> list[str]:
    """H088 — THE channel front-door predicate: why each inbound channel configured in
    *environ* would answer any sender, one refusal text per channel, in a fixed order;
    empty when every one is guarded. The boot (:func:`assert_guarded_channels`, over the
    environment it starts with) and the HUD Channels panel's pre-write check
    (``channel_config.front_door_check``, over the running process's environment with the
    change applied) both ask this one function. The panel's check is only as good as the
    running environment: a ``.env`` edited by hand since the start is not seen by it.

    A door is *guarded* when the inbound pairing gate is on (its default — strangers are
    held until the owner pairs them) or, for channels that have one, when an allowlist
    names at least one of the owner's own ids. ``JARVIS_CHANNEL_OPEN=1`` is the operator's
    written acknowledgement of an open door (*announce* prints the ``[SECURITY]`` line the
    boot shows). The text names the channel and the remedies — never a token, never an id.
    """
    env = os.environ if environ is None else environ
    pairing_on, acknowledged = _front_door_flags(env)
    found: list[str] = []
    for channel in _INBOUND_CHANNELS:
        if not channel.configured(env):
            continue
        allowlisted = (
            channel.allowlist_env is not None
            and _count_allowlisted_ids(_get(env, channel.allowlist_env)) >= _MIN_ALLOWLIST_IDS
        )
        if pairing_on or allowlisted:
            continue
        if acknowledged:
            if announce:
                print(f"[SECURITY] {channel.label} answers any sender (JARVIS_CHANNEL_OPEN acknowledged).")
            continue
        remedies = []
        if channel.allowlist_env is not None:
            remedies.append(f"set {channel.allowlist_env} to your own ids")
        remedies.append("leave JARVIS_CHANNEL_PAIRING on and pair from the HUD")
        remedies.append("acknowledge an open bot with JARVIS_CHANNEL_OPEN=1")
        found.append(
            f"Refusing to start: the {channel.label} would answer any sender.\n"
            "JARVIS_CHANNEL_PAIRING is off and nothing else guards the front door. "
            "Either " + ", or ".join(remedies) + "."
        )
    return found


def assert_guarded_channels(environ: Mapping[str, str] | None = None) -> None:
    """Fail-closed on an inbound channel that would answer any sender (Hermes absorption 5b).

    A bot token turns a public network into a front door:
    whoever finds it can type at the house. The verdict is :func:`front_door_problem`'s,
    over ``environ`` (``os.environ`` by default), so it belongs to one environment; an
    acknowledged open door is honoured with a ``[SECURITY]`` line on the console so the
    open posture is never silent.
    """
    problem = front_door_problem(environ, announce=True)
    if problem is not None:
        raise _refuse(problem)


#: The two flags the front door decides on; a typo in either must refuse, not guess.
_FRONT_DOOR_FLAGS = ("JARVIS_CHANNEL_PAIRING", "JARVIS_CHANNEL_OPEN")


def assert_front_door(environ: Mapping[str, str] | None = None) -> None:
    """The front-door checks over a mapping the caller holds.

    The same checks ``enforce_boot_posture`` makes — a typo in either front-door
    flag refuses, a malformed trusted-proxy or allowed-host list refuses, then the
    channel guard — over *environ* (``os.environ`` by default). The web lifespan
    used to call it after ``load_agents``, because its early pass ran before the
    ``.env`` files were read; the files now load first (H273), so the early pass
    sees them. (Hermes absorption 5b)
    """
    env = os.environ if environ is None else environ
    from agents.core.env_alias import normalized, refuse_conflicts

    refuse_conflicts(env)                      # RB-2: both spellings, different values
    if environ is not None:
        # a mapping of the caller's own may still spell a variable NERVA_<X>: the checks
        # below read the JARVIS_ name, so they are given the folded copy
        env = normalized(env)
    _unparseable_bool_flags(env, _FRONT_DOOR_FLAGS)
    # The two network-edge lists live in ``.env`` too (that is where .env.example
    # puts them), so a caller's mapping is parse-checked for them as well.
    from agents.core.host_policy import assert_parseable_allowed_hosts
    from agents.core.proxy_trust import (
        assert_parseable_trusted_proxies,
        assert_server_proxy_layer_within_trust,
    )

    assert_parseable_trusted_proxies(env)
    assert_server_proxy_layer_within_trust(env)
    assert_parseable_allowed_hosts(env)
    assert_guarded_channels(env)


def _permanent_refusals(guards):
    """H089: *guards* with every refusal made a permanent configuration refusal. A guard
    elsewhere in the tree (the proxy and host lists) still raises a plain
    ``SystemExit(message)``; it is converted here and recorded, so the start ends with 78
    even when uvicorn's lifespan catches it (``serve.run_server``)."""
    import functools

    @functools.wraps(guards)
    def run() -> None:
        from agents.core.env_alias import ConfigurationRefused

        try:
            guards()
        except ConfigurationRefused as refused:
            _LAST_REFUSAL[:] = [refused]
            raise
        except SystemExit as stopped:
            if stopped.code is None or isinstance(stopped.code, int):
                raise
            raise _refuse(str(stopped.code)) from None

    return run


@_permanent_refusals
def enforce_boot_posture() -> None:
    """Run every boot guard from the app itself (called by the web lifespan).

    The order is part of the contract: the parse checks come first — the posture
    flags, then the two network-edge lists (Hermes absorption 5b) — so a value the
    box cannot read is refused before any guard reasons about the posture that
    value was meant to set. Then the bind, then the front door, then the hardened
    profile. The bind host is read from ``JARVIS_HOST`` (the knob the deploy
    templates and ``serve.py`` use); see the module docstring for the raw-CLI
    residual.
    """
    # First: a mistyped posture flag must be refused before anything constructs a
    # MemoryManager or touches the graph.
    assert_parseable_posture_flags()
    # A trust-widening list (which peers may name the real client) or a
    # host-accepting list (which names this box answers to) that cannot be parsed
    # must stop the boot, not degrade: the runtime parse fails closed on its own,
    # but an operator who believes the proxy is trusted or the tailnet name is
    # allowed would otherwise debug a box that silently ignores what they wrote —
    # and the likely next move is a wildcard. (Hermes absorption 5b)
    from agents.core.host_policy import assert_parseable_allowed_hosts
    from agents.core.proxy_trust import (
        assert_parseable_trusted_proxies,
        assert_server_proxy_layer_within_trust,
    )

    assert_parseable_trusted_proxies()
    # uvicorn's own forwarding-header allowlist must not trust more than that list
    # (H691): it rewrites the client address before the app ever consults it.
    assert_server_proxy_layer_within_trust()
    assert_parseable_allowed_hosts()
    assert_safe_bind(_get(os.environ, "JARVIS_HOST") or "127.0.0.1")
    # The front door (Hermes absorption 5b): a configured inbound channel must be
    # guarded. The .env files are loaded before this runs, so a token there counts.
    assert_guarded_channels()
    assert_hardened_posture()
