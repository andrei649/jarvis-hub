"""SEC-2 — route-auth matrix gate (F-03 from docs/SECURITY_ROUTE_AUDIT_2026-06-17.md).

A green test suite must not be able to hide a newly-unguarded state-changing
endpoint. This reads each route's *resolved dependency graph* from the live app
(ground truth, not AST) and:

1. pins every route's guard against tests/_snapshots/route_auth.json — any new,
   removed, or drifted guard fails CI until the snapshot is consciously updated;
2. fails if any OPEN *mutating* route isn't explicitly classified as either
   INTENTIONALLY_OPEN (self-authenticating / public by design) or PENDING_GUARD
   (SEC-3 backlog);
3. keeps PENDING_GUARD honest — it may only list routes that are still open;
4. (H511) enumerates every WebSocket upgrade route too and pins each one to a
   dependency guard or a WS_GUARDED_IN_HANDLER entry, and splits the open
   allowlists into IN_HANDLER_GUARDED (a credential checked in the handler body,
   proved route by route in tests/test_route_inhandler_guards.py) and
   PUBLIC_BY_DESIGN (no credential exists to check);
5. (H511 review) AST-scans agents/ for every in-body guard call or reference and
   every in-body credential decision (`_web_principal`, `_admin_credential_ok`,
   `_request_is_authed`, `_user_credential_required`, the MCP identity checks, ...),
   pins each site with the probe(s) that prove it, and flags calls that cannot take
   effect; and pins every mounted or host-dispatched sub-app (`Mount`/`Host`, at any
   depth) by its served path and type.

The autouse user-guard override in conftest is irrelevant here: dependency
overrides apply at request time and do not change route.dependant, which is what
we introspect.

Nerva Workspace (docs/business/WORKSPACE_PILOT_SPEC.md) adds two tiers of its own:
``ws_user`` (a workspace session cookie + CSRF on writes, ``ws_user_guard``) and
``ws_admin`` (``ws_admin_guard``, an admin of the company). They are read before the
hub tiers, admin first because ``ws_admin_guard`` itself depends on ``ws_user_guard``.
The hub tokens never open a workspace route, and a workspace session never opens a hub
route. The workspace's public routes are classified below like any other open route.
"""
import json
import re
import sys
import unicodedata
from pathlib import Path

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

SNAPSHOT = repo_root / "tests" / "_snapshots" / "route_auth.json"
MUTATING = {"POST", "PUT", "DELETE", "PATCH"}

# Mutating routes that are open *by design* — each authenticates itself or is a
# public ingress that mints nothing. Verified in the 2026-06-17 audit.
INTENTIONALLY_OPEN = {
    "POST /api/webhooks/{hook_id}",        # per-webhook token or HMAC over the body
    "POST /api/a2a/task",                   # peer HMAC signature; off unless a2a enabled
    "POST /api/a2a/task/state",             # the same, with timestamp and nonce
    "POST /api/a2a/task/cancel",            # the same
    "POST /api/a2a/task/answer",            # the same, with the secret of a peer this hub gave a task
    "POST /api/mcp/server/rpc",             # disabled by default; optional OAuth bearer
    "POST /api/oauth/callback",             # a sign-in's return; its state and binding gate it
    "POST /api/widget/{token}/message",     # widget capability token in the path
    "POST /api/media/screen/pair",          # H535: a code of ten minutes that the owner's request made, once
    "POST /api/media/screen/status",        # H535: the key of one paired screen
    "POST /api/channels/pairing/request",   # inbound pairing; lands in approval, mints nothing
    "POST /api/analytics/event",            # H22 public privacy-first beacon; bounded INSERT, mints nothing
    # G12 (H560/H614) OpenAI-compatible API: 404 unless openai_api.enabled, then a bearer key
    # the owner issued (routers/openai_compat.py:_admit); a guest key's turns are inbound.
    "POST /v1/chat/completions",
    "POST /v1/nous/chat/completions",       # H041: the same key, an owner's one only, from this computer
    "POST /v1/responses",
    "DELETE /v1/responses/{response_id}",
    # H658: remote room members' peer transport. 404 unless JARVIS_ROOM_PEERS; a pinned
    # Ed25519 signature plus the invitation code proof (accept) or the NervaRoom grant this
    # hub issued (call/renew), with nonce/timestamp replay protection.
    "POST /api/room-peers/peer/accept",
    "POST /api/room-peers/peer/call",
    "POST /api/room-peers/peer/renew",
    # Nerva Workspace public entry points (spec §6/§7). Each answers 404 while
    # NERVA_WORKSPACE is off, requires a same-origin Origin/Sec-Fetch-Site and a JSON
    # body (check_public_origin), and is throttled by the workspace itself.
    "POST /api/workspace/setup",            # one-time first-admin setup; setup code (10/h/IP, 50/h), 409 once done
    "POST /api/workspace/login",            # password sign-in; per-email + per-IP failure throttle, no enumeration
    "POST /api/workspace/login/sso",        # trusted-proxy peer + shared secret (compare_digest) + active user only
    "POST /api/workspace/invites/lookup",   # 32-byte single-use token authenticates; 30 tries/h/IP
    "POST /api/workspace/invites/accept",   # same token; consumes it, sets the password, mints the session
    # H162: a one-use ticket (32 random bytes, 60 s) an owner request has just been given for
    # one archive; not from another site, and only while the sign-in it was issued to holds.
    "POST /api/backup/download",
    # H509 owner browser sign-in (routers/browser_auth.py): same-origin + JSON only, the
    # owner secret checked in constant time after a per-IP and global failure throttle;
    # sign-out can only revoke the session cookie it is shown, same-origin only.
    "POST /api/auth/login",
    "POST /api/auth/logout",
    # H159: asks the identity provider the owner set up for a page to sign in on. It opens
    # nothing (tests/test_h159_identity_provider.py proves what the way back takes).
    "POST /api/auth/oidc/start",
}

# Open mutating routes still awaiting a guard — SEC-3 backlog. Listed explicitly
# so the debt is bounded and visible; this set shrinks (never grows) as SEC-3
# lands guards and the snapshot flips those routes to user/admin.
PENDING_GUARD = set()  # SEC-3 COMPLETE — every open mutator is now guarded or in INTENTIONALLY_OPEN.

# ── SEC-B6: the read half of the matrix ──────────────────────────────────────
# The 2026-07-25 audit's theme B: mutators had a forcing function (above) while
# reads had none, so a personal-content GET could ship open silently. From here
# on every OPEN GET must be classified by the *substance of its handler* (what
# the response body contains), never by its URL shape:
#   INTENTIONALLY_OPEN_READS — PUBLIC_READS (verified to expose no personal
#                              content) | the in-handler-credentialed GETs (H511);
#   PENDING_READ_GUARD       — touches personal data, guard still owed (debt,
#                              shrink-only, same contract as PENDING_GUARD).
PUBLIC_READS = {
    # App shell + static assets (serve markup/bytes, never user data).
    "GET /",
    "GET /v1",
    "GET /v2",
    "GET /v2/{path:path}",
    # ANDREI OS interface shell + its static assets (apps/jarvis-os/public); the vault
    # routes behind it (/api/os/*) are user-guarded.
    "GET /os",
    "GET /os/{path:path}",
    "GET /admin",            # page shell only; every admin API behind it is admin-guarded
    "GET /favicon.ico",
    "GET /sw.js",
    # FastAPI scaffolding (route schema, no stored data).
    "GET /docs",
    "GET /docs/oauth2-redirect",
    "GET /redoc",
    "GET /openapi.json",
    # Public protocol surfaces / self-authenticating token in the path.
    "GET /.well-known/agent-card",
    "GET /.well-known/agent-card.json",
    "GET /.well-known/oauth-protected-resource",
    "GET /api/mcp/server",               # status of a disabled-by-default surface
    # Liveness / ops meters (aggregate counters, degradation flags).
    "GET /healthz",
    "GET /readyz",
    "GET /metrics",
    "GET /api/resilience",
    "GET /api/health/components",
    "GET /api/status",
    "GET /status",
    # Catalogs shipped in code (templates, specs, synthetic fixtures).
    "GET /api/agent-templates",
    "GET /api/design-manifest",          # HUD design tokens parsed from the shipped stylesheet
    # T-0.29 PWA: the browser fetches both WITHOUT app auth headers (an install
    # prompt and a service-worker registration are unauthenticated by spec), and
    # neither carries user data — the manifest is static branding, the worker is
    # static code that itself refuses to cache any /api/ response.
    "GET /manifest.webmanifest",
    "GET /v2/manifest.webmanifest",
    "GET /sw-v2.js",
    "GET /v2/sw-v2.js",

    "GET /api/memory/tool-spec",
    "GET /api/memory/eval/corpus",       # owned synthetic corpus, not user memory
    "GET /api/voice/capabilities",
    "GET /api/voice/wyoming",
    "GET /plugins",                      # config presence booleans, never key values
    # Aggregate observability (counts/rates/percentiles — no message content).
    "GET /api/analytics/cost",
    "GET /api/analytics/locality",
    "GET /api/analytics/model-tiers",
    "GET /api/metrics/north-star",
    "GET /api/quality",                  # rolling average + alert flag; scores are guarded
    "GET /api/review/stats",
    "GET /bench",
    "GET /bench/stats",
    "GET /memory/stats",
    "GET /heartbeat/status",
    "GET /api/autonomy/escalation/targets",
    # Deliberate transparency: the trust surface is readable by design (H18.18
    # reads it from mobile without tokens; writes stay admin-guarded).
    "GET /api/security/capabilities/check",
    "GET /api/security/governance",
    "GET /api/security/kill-switch",
    "GET /api/security/loop-breaker",
    "GET /api/trust/status",
    "GET /security",
    "GET /security/status",
    # OAuth connect flow (pre-auth by nature: presence booleans + public URLs).
    "GET /api/oauth/status",
    "GET /api/oauth/start",      # the owner's one-use ticket; marks the browser and sends it to the provider
    "GET /api/oauth/callback",   # provider redirect; state plus this browser's cookie gate the exchange, page shows only the service name
    # Nerva Workspace (spec §7). The SPA shell serves the built markup with no user data
    # (404 while NERVA_WORKSPACE is off); the session probe tells an anonymous caller
    # only the setup/SSO booleans — the user, org and CSRF token come back solely for a
    # valid session cookie, which the handler resolves itself (auth.resolve_session).
    "GET /screen",               # H535: the page a TV opens before it is paired; it holds nothing of the owner's
    "GET /workspace",
    "GET /workspace/",
    "GET /workspace/{path:path}",
    "GET /api/workspace/session",
    # H509: signed_in false + whether an owner credential exists for an anonymous caller;
    # the CSRF token only for a live same-origin owner session cookie.
    "GET /api/auth/session",
    # H159: the names of the ways to sign in, which the sign-in screen shows; and the way back
    # from the identity provider, which opens a session only for the owner's account in the
    # browser that asked (tests/test_h159_identity_provider.py).
    "GET /api/auth/providers",
    "GET /api/auth/oidc/callback",
}
# (The widget capability-token reads are open too, but their handler checks a
# credential, so they are listed in IN_HANDLER_GUARDED below and folded in there.)

# Personal-data reads still open — SEC-B6 debt. Shrink-only.
PENDING_READ_GUARD = set()  # Known content reads are guarded; substance evidence is reviewed separately.


# ── H511: credentials checked in the handler body ────────────────────────────
# The dependant graph cannot see a check made inside a handler, so these routes
# classify as "open". Each entry names the credential the handler demands, and
# tests/test_route_inhandler_guards.py holds one probe per entry that calls the
# route without it (asserting the refusal) and with it (asserting the refusal
# came from that check) — a listed-but-unproved entry fails there.
IN_HANDLER_GUARDED = {
    "POST /api/webhooks/{hook_id}": "x-webhook-token, or HMAC x-signature-256 for a signed hook",
    "POST /api/a2a/task": "allowlisted peer's HMAC x-signature-256",
    "POST /api/a2a/task/state": "allowlisted peer's HMAC x-signature-256 over the moment and the body",
    "POST /api/a2a/task/cancel": "allowlisted peer's HMAC x-signature-256 over the moment and the body",
    "POST /api/a2a/task/answer": "the HMAC of a peer this hub gave a task, over the moment and the body",
    "POST /api/mcp/server/rpc": "OAuth bearer, or the HF-1 user/admin token posture",
    "POST /api/oauth/callback": "a waiting sign-in's state plus the binding its start gave the owner's client",
    # G9 / H692: a browser redirect carries no admin token; the start's binding cookie and
    # a waiting flow's state, both compared in constant time and redeemed once.
    "GET /api/oauth/mcp/callback": "a waiting MCP sign-in's state plus its owner-binding cookie",
    "GET /api/oauth/chatgpt/callback": "an owner-started, unexpired ChatGPT sign-in and its local browser cookie",
    "POST /api/widget/{token}/message": "widget capability token in the path",
    "POST /api/backup/download": "one-use download ticket issued to the owner, in the form body",
    # H535: 404 unless the Media Director runs with the browser_tab driver.
    "POST /api/media/screen/pair": "a one-use pairing code the owner asked for, in the body",
    "POST /api/media/screen/status": "x-nerva-screen: the key of one paired screen",
    "GET /api/media/screen/next": "x-nerva-screen: the key of one paired screen",
    "GET /api/media/screen/clip/{ticket}": "a ticket for the one file that a paired screen should play now, in the path",
    "GET /api/widget/{token}": "widget capability token in the path",
    "GET /api/widget/{token}/config": "widget capability token in the path",
    # H211: a frame of nobody's origin sends no sign-in; the owner's opening gave it this ticket.
    "GET /ui-plugins/frame/{ticket}/{what:path}": "a ticket of minutes for the reviewed files of one UI plugin, in the path",
    # G12: an OpenAI-compatible API key (Authorization: Bearer), never the hub tokens.
    "POST /v1/chat/completions": "OpenAI-compatible API key (bearer), API switched on",
    "POST /v1/responses": "OpenAI-compatible API key (bearer), API switched on",
    "GET /v1/responses/{response_id}": "OpenAI-compatible API key (bearer), the key that stored it",
    "DELETE /v1/responses/{response_id}": "OpenAI-compatible API key (bearer), the key that stored it",
    "GET /v1/models": "OpenAI-compatible API key (bearer), API switched on",
    # H477: a bearer key is judged alone; without one the hub's user guard decides.
    "GET /v1/toolsets": "OpenAI-compatible API key (bearer), API switched on; else the hub's user guard",
    "GET /v1/skills": "OpenAI-compatible API key (bearer), API switched on; else the hub's user guard",
    "GET /v1/nous/models": "an owner's OpenAI-compatible API key (bearer), from this computer, proxy turned on",
    "POST /v1/nous/chat/completions": "an owner's OpenAI-compatible API key (bearer), from this computer, proxy turned on",
    # H658: remote room members (a pinned Ed25519 key signs every request).
    "POST /api/room-peers/peer/accept": "invitation code proof + the member key's Ed25519 signature",
    "POST /api/room-peers/peer/call": "NervaRoom grant this hub issued + the pinned member key's signature",
    "POST /api/room-peers/peer/renew": "NervaRoom grant this hub issued + the pinned member key's signature",
}

# H511 review: the read half is partitioned exactly like the mutators — an open GET
# is either public by design (PUBLIC_READS) or credentialed in its handler (and then
# proved by a probe); there is no third, say-so-only bucket.
INTENTIONALLY_OPEN_READS = PUBLIC_READS | {k for k in IN_HANDLER_GUARDED if k.startswith("GET ")}

# Open mutators with no credential to check — public ingress by design.
PUBLIC_BY_DESIGN = {
    "POST /api/channels/pairing/request",   # lands in owner approval, mints nothing
    "POST /api/analytics/event",            # bounded anonymous beacon
    # Nerva Workspace entry points (#1256): how a company's people get a session at all.
    # Each checks its own credential (first-run setup token, password, SSO assertion,
    # invite token) and mints only a workspace session — never a hub tier; the set is
    # pinned again by test_workspace_routes_use_only_workspace_tiers (WORKSPACE_PUBLIC).
    "POST /api/workspace/setup",
    "POST /api/workspace/login",
    "POST /api/workspace/login/sso",
    "POST /api/workspace/invites/lookup",
    "POST /api/workspace/invites/accept",
    # H509: the owner's browser sign-in and sign-out. Login checks the owner secret (an
    # admin credential only; a guest token is refused), logout revokes only the presented
    # cookie's session — both proved in tests/test_g13_browser_signin.py.
    "POST /api/auth/login",
    "POST /api/auth/logout",
    # H159: asks the identity provider the owner set up for a page to sign in on. It opens
    # nothing (tests/test_h159_identity_provider.py proves what the way back takes).
    "POST /api/auth/oidc/start",
}

# WebSocket upgrades whose guard runs in the handler body (an upgrade has no
# Request for a dependency to receive, so each builds one and calls its guard
# before accept()). Value = the tier the in-handler check enforces; each is
# connected to unauthenticated by tests/test_route_inhandler_guards.py.
WS_GUARDED_IN_HANDLER = {
    "WS /api/kanban/events": "admin",
    "WS /api/hermes/ws": "admin",
    "WS /api/terminal/sessions/{session_id}/ws": "admin",
    # H177: the credential arrives inside a single-use ticket, so the probe asks for one first.
    "WS /chat/wire": "user",
}

# H511 review: a step-up — a route the dependant graph classifies as "user" whose
# handler demands the admin credential for part of its input. The matrix records
# these as "user"; each is proved by a probe in test_route_inhandler_guards.py
# (user-tier caller refused, owner admitted).
IN_HANDLER_STEP_UP = {
    "POST /api/memory/consolidate/apply": "admin for SQLite writes",
    "POST /api/vlm/composer/prepare": "admin when selected_turn=true",
    "POST /api/vlm/composer/describe-prepared": "admin when selected_turn=true",
    "POST /api/vlm/composer/chat-prepared": "admin when selected_turn=true",
}

# H511 review: every function in agents/ that *calls* a guard in its body (not as a
# Depends) — found by an AST scan, pinned here. Each site names the probe(s) that
# prove that very call behaviourally, as "tests/<file>.py::<test>[<param>]";
# tests/test_route_inhandler_guards.py::test_every_pinned_site_names_a_live_probe
# fails when a named probe does not exist. A new in-body guard call fails CI until
# it is pinned here with a probe.
_INH = "tests/test_route_inhandler_guards.py::"
IN_HANDLER_GUARD_SITES = {
    "agents/core/routers/memory_kg.py:memory_consolidate_apply": (
        _INH + "test_step_up_refuses_a_user_tier_caller[POST /api/memory/consolidate/apply]",),
    "agents/core/routers/sessions.py:get_session_presence": (
        "tests/test_session_presence.py::test_auth_validation_identity_and_read_only",
        "tests/test_session_presence.py::test_wait_rechecks_admin_and_reconnected_store"),
    "agents/core/routers/dashboard.py:dashboard_today_entries": (
        "tests/test_finish_line_memory_source.py::test_source_references_require_admin_even_when_user_can_read_entries",),
    "agents/core/routers/dashboard.py:dashboard_today_entry": (
        "tests/test_finish_line_memory_source.py::test_source_references_require_admin_even_when_user_can_read_entries",),
    "agents/core/routers/kanban.py:events": (
        _INH + "test_websocket_in_handler_guard_refuses_unauthenticated[WS /api/kanban/events]",
        _INH + "test_websocket_closes_when_credential_is_revoked_mid_stream[WS /api/kanban/events]"),
    "agents/core/routers/hermes_runtime.py:websocket_rpc": (
        _INH + "test_websocket_in_handler_guard_refuses_unauthenticated[WS /api/hermes/ws]",
        _INH + "test_websocket_closes_when_credential_is_revoked_mid_stream[WS /api/hermes/ws]"),
    # H138: when it opens, once a second while it shows, and before anything the page asks for.
    "agents/core/routers/terminal.py:terminal_socket": (
        _INH + "test_websocket_in_handler_guard_refuses_unauthenticated[WS /api/terminal/sessions/{session_id}/ws]",
        "tests/test_h138_browser_terminal.py::test_a_terminal_is_the_owners_alone"),
    "agents/core/routers/terminal.py:_show": (
        "tests/test_h138_browser_terminal.py::test_a_page_whose_sign_in_ends_is_shut_out_also_when_it_asks_for_nothing",),
    "agents/core/routers/terminal.py:_hear": (
        _INH + "test_websocket_closes_when_credential_is_revoked_mid_stream[WS /api/terminal/sessions/{session_id}/ws]",
        "tests/test_h138_browser_terminal.py::test_what_is_typed_after_the_sign_in_ended_reaches_no_program"),
    # H177: the guard judges the sign-in a ticket stands for, at the moment its socket opens.
    "agents/core/chat_wire.py:_ticketed_request": (
        _INH + "test_websocket_in_handler_guard_refuses_unauthenticated[WS /chat/wire]",
        "tests/test_h177_reconnect_replay.py::"
        "test_the_sign_in_audit_says_why_a_socket_was_let_in_or_refused"),
    # The per-event re-check on the push path (not the receive loop's).
    "agents/core/routers/hermes_runtime.py:_send_events": (
        _INH + "test_hermes_event_push_stops_when_credential_is_revoked",),
    "agents/core/routers/client_discovery.py:_caller": (
        _INH + "test_in_handler_guard_refuses_without_credential[GET /v1/toolsets]",
        _INH + "test_in_handler_guard_refuses_without_credential[GET /v1/toolsets [hub sign-in]]",
        "tests/test_h477_toolset_discovery.py::test_each_door_judges_its_own_credential"),
    "agents/core/routers/composer_vision.py:_selected_owner_scope": tuple(
        _INH + f"test_step_up_refuses_a_user_tier_caller[{route}]" for route in sorted(IN_HANDLER_STEP_UP)
        if route.startswith("POST /api/vlm/composer/")),
}
_GUARD_CALLS = {"admin_guard", "user_guard", "_admin_guard", "_user_guard"}

# H511 review: the tier decision made in a body from the credential primitives —
# `_web_principal(...).admin`, `owner_web_principal`, `_admin_credential_ok`,
# `_user_credential_ok` (incl. a `getattr(web, "<name>")` lookup). The dependency
# graph sees only the route's dependency tier; these sites branch on admin vs user
# (or valid vs invalid) inside it. Each names the test that fails when its decision
# is forced (mutation-checked: replacing the call with an always-admin / always-valid
# value fails the named test).
_TIER_CALLS = {"_web_principal", "owner_web_principal", "_admin_credential_ok", "_user_credential_ok",
               # Round 3: the other credential decisions — "is this request authed",
               # "is a credential required at all", and the MCP identity re-checks.
               "_request_is_authed", "_user_credential_required",
               "_mcp_identity_check", "_mcp_agent_identity_check"}
_DEPENDENCY_WRAPPERS = {"Depends", "Security"}
_H441 = "tests/test_h441_foreign_access_review.py::"
_H060 = ("tests/test_h060_hold_after_stop.py::"
         "test_another_sign_in_neither_sees_sends_nor_drops_it_and_is_not_paused")
IN_HANDLER_TIER_SITES = {
    # The primitives themselves (agents/web.py).
    "agents/web.py:_admin_guard": ("tests/test_admin_guard_hf7.py::test_admin_guard_token_path_unaffected",),
    "agents/web.py:_user_credential_ok": ("tests/test_user_guard_hf1.py::test_user_guard_admin_token_is_superset",),
    # H435: which side a signed-in request is recorded on; ``_authorize_user`` let it in.
    "agents/web.py:_user_guard": (
        "tests/test_h435_transcript_surfaces.py::"
        "test_a_message_through_every_door_is_kept_with_who_said_it_and_only_the_owner_finds_it",),
    "agents/core/routers/memory_hud.py:_own_current": (
        "tests/test_h435_transcript_surfaces.py::"
        "test_the_memory_figures_name_the_callers_own_conversation",),
    "agents/web.py:_authorize_user": ("tests/test_user_guard_hf1.py::test_user_guard_token",),
    # H435: decides nothing about entry, only that a guest reads no conversation of the owner's.
    "agents/web.py:_separated_guest": (
        "tests/test_h435_transcript_surfaces.py::"
        "test_a_guest_cannot_open_continue_name_clear_or_speak_in_the_owners_conversation",),
    "agents/web.py:_web_principal": (
        "tests/test_commands_catalog.py::test_bad_owner_token_and_query_flag_cannot_reveal_owner_commands",),
    # H522: a message that names files the owner attached is refused for a guest.
    "agents/web.py:_attach_chat_files": (
        "tests/test_h139_h522_composer_attachments.py::"
        "test_a_guest_neither_keeps_nor_lists_nor_names_nor_sends_a_file",),
    "agents/web.py:_message_model": (
        "tests/test_h364_message_model.py::"
        "test_a_message_that_cannot_have_its_model_is_refused_before_anything_is_kept_or_sent",),
    # H412: a guest's message names neither a page to read nor a file of the owner's.
    "agents/web.py:_expand_references": (
        "tests/test_h412_page_refs.py::"
        "test_a_guest_makes_the_hub_read_neither_an_address_nor_the_owners_file",),
    "agents/web.py:_history_source": (
        "tests/test_session_transcript.py::test_history_reference_owner_cloud_command_and_stale_refusals_before_model",),
    "agents/web.py:_pin_sourced_destination": (
        "tests/test_board_chat_reference_api.py::test_source_denials_and_digest_race_never_start_a_turn",),
    "agents/web.py:_request_is_authed": ("tests/test_rate_limit_hf2.py::test_request_is_authed_requires_valid_token",),
    # H512: which header secret of a request is wrong; decides the audit row and, for an owner
    # secret, that a valid guest token beside it does not exempt the caller from the limiter.
    "agents/web.py:_wrong_header": (
        "tests/test_h512_wrong_secrets_at_the_default_limit.py::"
        "test_a_guest_who_guesses_the_owner_secret_is_counted_and_the_right_one_still_passes",),
    "agents/web.py:_mcp_identity_check": (
        "tests/test_h273e_provenance_review.py::"
        "test_the_mcp_identity_check_refuses_a_revoked_credential_as_the_guard_does",),
    # Step-ups inside user-tier routes.
    # H203: every user sees which profile the hub runs, only the owner the names of the others.
    "agents/core/routers/profile_bundles.py:profile_scope_view": (
        "tests/test_h203_profile_scope.py::"
        "test_whoever_may_write_here_learns_which_profile_that_is_and_a_stranger_does_not",),
    "agents/core/routers/memory_kg.py:_is_owner": (
        "tests/test_h447_fact_memory.py::test_a_user_token_is_not_the_owner_even_on_the_open_write_route",),
    "agents/web.py:chat": (
        "tests/test_chat_cloud_history.py::test_cloud_sees_only_this_send_or_confirmed_same_chat",),
    "agents/web.py:_chat_with_usage": (
        "tests/test_h011_preappend_commands.py::test_cli_web_owner_registry_contract_preserves_history_and_exit_status",
        _H441 + "test_explicit_and_effective_default_chat_stream_and_active_memory_are_private"),
    "agents/web.py:_stream_turn": (
        _INH + "test_chat_stream_binds_the_credentialed_principal",
        "tests/test_chat_cloud_history.py::test_cloud_sees_only_this_send_or_confirmed_same_chat"),
    # H058: the web door's busy path judges a command as the credentialed principal.
    "agents/web.py:_busy_command_refusal": (
        "tests/test_h058_slash_access.py::test_the_web_door_refuses_a_command_at_once_while_its_session_runs_a_turn",),
    # H060: whose waiting messages, and whose pause, a request is about. A look at the list, the
    # sending of one, and an image question in a paused chat: each is the signed-in person's own.
    "agents/core/routers/chat_pending.py:_held_scope": (_H060,),
    "agents/web.py:_held_request": (_H060,),
    "agents/web.py:_held_entry": (_H060,),
    "agents/core/image_reply.py:_paused": (
        "tests/test_h060_hold_after_stop.py::"
        "test_an_image_question_is_refused_to_the_one_who_paused_the_chat_and_to_nobody_else",),
    # H441 foreign-history fences: an imported (tainted) session is owner-only.
    "agents/core/foreign_history.py:http_owner_guard": (
        _H441 + "test_explicit_and_effective_default_chat_stream_and_active_memory_are_private",),
    "agents/core/routers/sessions.py:get_sessions": (
        _H441 + "test_import_and_resolve_are_owner_only_and_guest_cannot_enumerate_title",
        _H441 + "test_guest_list_is_not_emptied_by_twenty_newer_foreign_sessions"),
    # H440: resume by title resolves among native sessions only for anyone but the owner.
    "agents/core/routers/sessions.py:resume_session": (
        "tests/test_h440_title_lineage.py::test_a_guest_cannot_resume_an_imported_session_by_its_title",
        "tests/test_session_transcript.py::test_board_receipt_only_in_owner_resume_projection"),
    # H194: the route is the owner's; the principal only names whose paused chat goes on in the copy.
    "agents/core/routers/sessions.py:revise_session": (
        "tests/test_h194_turn_events.py::test_what_cannot_be_revised_is_refused_and_nothing_is_made",
        "tests/test_h194_turn_events.py::test_a_chat_that_stop_paused_goes_on_with_the_revised_message"),
    "agents/core/routers/sessions.py:view_session": (
        "tests/test_session_view.py::test_view_user_access_and_owner_only_board_sources",),
    "agents/core/routers/memory_hud.py:memory": (
        "tests/test_session_transcript.py::test_board_receipt_only_in_owner_resume_projection",),
    "agents/core/routers/sessions.py:get_recent_plans": (
        _H441 + "test_recent_todo_omits_foreign_plans_and_native_stamps_remain_usable",),
    "agents/core/routers/canvas.py:canvas_post": (
        "tests/test_h309_pointer.py::test_a_tip_through_the_http_route_is_marked_unless_the_owner_sent_it",),
    "agents/core/routers/actions.py:actions_request": (
        "tests/test_h487_approval_groups.py::test_owner_http_producer_and_optional_projection_with_legacy_complete_actions",),
    # H226: a secret prompt is offered to, and answered by, the owner only.
    "agents/core/routers/chat_pending.py:http_owner": (
        "tests/test_h226_cli_governance_prompts.py::test_non_owner_turn_is_never_asked_for_a_secret",
        "tests/test_h226_cli_governance_prompts.py::test_secret_prompt_answer_requires_owner_and_a_stored_value"),
    "agents/core/routers/commands.py:command_catalog": (
        "tests/test_commands_catalog.py::test_user_catalog_contains_only_commands_visible_to_that_chat_principal",),
    "agents/core/routers/commands.py:command_completions": (
        "tests/test_h243_command_completion.py::test_a_guest_completes_only_what_they_may_run",),
    "agents/core/routers/quickbar.py:quickbar_resolve": (
        "tests/test_h231_shared_resolution.py::test_a_guest_learns_no_owner_command_in_either",
        "tests/test_h231_shared_resolution.py::test_an_owner_command_a_guest_names_is_refused_in_the_chats_words"),
    "agents/core/routers/skills.py:_request_principal": (_INH + "test_sandbox_principal_follows_the_credential",),
    "agents/core/routers/chat_pending.py:http_actor": (
        "tests/test_pending_input_http_poll.py::test_revocation_retires_polled_or_unpolled_wait",
        _INH + "test_pending_input_actor_follows_the_credential"),
    "agents/core/routers/autonomy.py:_consent_admin_current": (_INH + "test_consent_recheck_follows_the_credential",),
    # H162: which sign-in a backup download ticket belongs to (it ends with that sign-in).
    "agents/core/routers/backup.py:_ticket_holder": (
        "tests/test_h162_backup_auth_modes.py::test_a_session_ticket_works_only_in_that_signed_in_browser",
        "tests/test_h162_backup_auth_modes.py::"
        "test_a_ticket_from_a_hub_without_a_credential_stays_on_the_hub_machine"),
    # H509: the owner browser sign-in opens a session only for an admin credential.
    "agents/core/routers/browser_auth.py:auth_login": (
        "tests/test_g13_browser_signin.py::test_wrong_secret_is_refused_and_opens_nothing",
        "tests/test_g13_browser_signin.py::test_guest_token_cannot_sign_in_or_escalate"),
    # Round 3: `_request_is_authed` / `_user_credential_required` / the MCP identity
    # checks are credential decisions too.
    "agents/web.py:_rate_limit": (
        "tests/test_rate_limit_hf2.py::test_middleware_returns_429_for_unauthed",
        "tests/test_rate_limit_hf2.py::test_valid_token_is_exempt_from_limit"),
    # H559: the RPC route asks this before it answers, and once more after a call that waited.
    "agents/core/routers/mcp.py:_mcp_caller": (
        _INH + "test_in_handler_guard_refuses_without_credential[POST /api/mcp/server/rpc]",
        _INH + "test_in_handler_guard_refuses_without_credential[POST /api/mcp/server/rpc [oauth]]",
        "tests/test_h559_owner_events.py::test_a_client_shut_out_while_it_waits_is_told_nothing_more"),
    "agents/web.py:_mcp_agent_identity_check": (
        "tests/test_h10_5_mcp_server.py::test_production_agent_guard_requires_owner_identity_for_model_lifecycle",),
    # H155: admits nobody; tells a direct local caller which kind of key this hub takes.
    "agents/web.py:_no_store_for_polling": (
        "tests/test_h155_profile_screen.py::test_a_hub_says_which_kind_of_key_it_takes_and_accepts_that_one",
        "tests/test_h155_profile_screen.py::test_only_this_computer_is_told_which_kind_of_key_a_hub_takes"),
    "agents/web.py:_mcp_agent_request_guard": (
        "tests/test_h10_5_mcp_server.py::test_production_agent_guard_requires_owner_identity_for_model_lifecycle",),
    "agents/web.py:_build_mcp_mutating_route_tools": (
        _INH + "test_mcp_mutating_tools_are_bound_to_the_identity_check",),
}

# H511 review: mounted ASGI sub-apps, keyed by the path each is *served* under
# (iter_mounts walks included routers and nested mounts). The route matrices cannot
# see inside a mount, so every mount must be listed here with the class its app must
# be an instance of. StaticFiles serves GET/HEAD bytes only and refuses WebSocket
# scopes.
ALLOWED_MOUNTS = {
    "/static": "starlette.staticfiles.StaticFiles",
    "/v2/assets": "starlette.staticfiles.StaticFiles",
    # Nerva Workspace's hashed bundle (#1256): a StaticFiles subclass that answers the
    # same plain 404 as its pages while the workspace is disabled.
    "/workspace/assets": "agents.core.routers.workspace_ui.WorkspaceAssets",
}

WS_SNAPSHOT = repo_root / "tests" / "_snapshots" / "ws_route_auth.json"


def _guard_of(dep) -> str:
    """Classify a resolved dependant graph as "open|user|admin|ws_user|ws_admin"."""
    names = set()
    if dep:
        stack = list(getattr(dep, "dependencies", []))
        while stack:
            d = stack.pop()
            call = getattr(d, "call", None)
            if call is not None:
                names.add(getattr(call, "__name__", ""))
            stack.extend(getattr(d, "dependencies", []))
    # Workspace tiers first (admin before user: ws_admin_guard depends on
    # ws_user_guard), then the hub's own.
    if "ws_admin_guard" in names:
        return "ws_admin"
    if "ws_user_guard" in names:
        return "ws_user"
    if {"_admin_guard", "admin_guard"} & names:
        return "admin"
    if {"_user_guard", "user_guard"} & names:
        return "user"
    return "open"


def _ws_guards(app=None):
    """Map "WS /path" -> "open|user|admin" for every WebSocket route (H511)."""
    from tests._route_introspect import iter_websocket_routes

    if app is None:
        from agents.web import app
    return {f"WS {r.path}": _guard_of(getattr(r, "dependant", None)) for r in iter_websocket_routes(app)}


def _runtime_guards():
    """Map "METHOD /path" -> "open|user|admin|ws_user|ws_admin" from the live dependant graph."""
    from agents.web import app
    from tests._route_introspect import iter_effective_routes

    out = {}
    # iter_effective_routes flattens fastapi 0.137 _IncludedRouter wrappers and
    # exposes each route's *merged* dependant (include-time guards folded in), so
    # routers mounted with `dependencies=[Depends(_user_guard)]` classify correctly.
    for r in iter_effective_routes(app):
        if not getattr(r, "methods", None):
            continue
        guard = _guard_of(getattr(r, "dependant", None))
        for meth in sorted((r.methods or set()) - {"HEAD", "OPTIONS"}):
            out[f"{meth} {r.path}"] = guard
    return out


def test_route_guards_match_snapshot():
    runtime = _runtime_guards()
    snap = json.loads(SNAPSHOT.read_text())
    new = sorted(set(runtime) - set(snap))
    gone = sorted(set(snap) - set(runtime))
    drift = sorted(k for k in runtime if k in snap and runtime[k] != snap[k])
    problems = []
    if new:
        problems.append(f"NEW routes (classify + add to snapshot): {new}")
    if gone:
        problems.append(f"REMOVED routes (drop from snapshot): {gone}")
    if drift:
        problems.append("GUARD DRIFT: " + ", ".join(f"{k}: {snap[k]}->{runtime[k]}" for k in drift))
    assert not problems, (
        "Route auth changed. If intended, regenerate tests/_snapshots/route_auth.json and "
        "update INTENTIONALLY_OPEN / PENDING_GUARD.\n" + "\n".join(problems)
    )


def test_no_unclassified_open_mutator():
    runtime = _runtime_guards()
    open_mut = {k for k, g in runtime.items() if g == "open" and k.split()[0] in MUTATING}
    unclassified = sorted(open_mut - INTENTIONALLY_OPEN - PENDING_GUARD)
    assert not unclassified, (
        "OPEN mutating route(s) with no classification. Add a guard, or list under "
        "INTENTIONALLY_OPEN (with a reason) / PENDING_GUARD:\n" + "\n".join(unclassified)
    )


def test_pending_guard_is_honest():
    runtime = _runtime_guards()
    stale = sorted(k for k in PENDING_GUARD if runtime.get(k) != "open")
    assert not stale, (
        "PENDING_GUARD lists routes that are no longer open (guarded or removed) — "
        "remove them from the set:\n" + "\n".join(stale)
    )


def test_no_unclassified_open_read():
    """SEC-B6: an open GET is a decision, not a default — classify it or guard it."""
    runtime = _runtime_guards()
    open_reads = {k for k, g in runtime.items() if g == "open" and k.startswith("GET ")}
    unclassified = sorted(open_reads - INTENTIONALLY_OPEN_READS - PENDING_READ_GUARD)
    assert not unclassified, (
        "OPEN read route(s) with no classification. Add user_guard, or list under "
        "INTENTIONALLY_OPEN_READS (with the substance-of-handler reason) / "
        "PENDING_READ_GUARD:\n" + "\n".join(unclassified)
    )


def test_read_classifications_are_honest():
    """SEC-B6: both read sets may only name routes that are actually open GETs —
    a guarded or removed entry is stale and must be dropped, so the debt list
    can only shrink and the allowlist can't mask a later guard."""
    runtime = _runtime_guards()
    stale_pending = sorted(k for k in PENDING_READ_GUARD if runtime.get(k) != "open")
    stale_allow = sorted(k for k in INTENTIONALLY_OPEN_READS if runtime.get(k) != "open")
    problems = []
    if stale_pending:
        problems.append("PENDING_READ_GUARD lists non-open routes: " + ", ".join(stale_pending))
    if stale_allow:
        problems.append("INTENTIONALLY_OPEN_READS lists non-open routes: " + ", ".join(stale_allow))
    assert not problems, "\n".join(problems)


def test_every_websocket_route_is_pinned():
    """H511: an upgrade route is a route — a new one, guarded or not, fails until classified."""
    ws = _ws_guards()
    assert ws, "no WebSocket routes enumerated — the introspection lost them"
    unclassified = sorted(k for k, g in ws.items() if g == "open" and k not in WS_GUARDED_IN_HANDLER)
    stale = sorted(k for k in WS_GUARDED_IN_HANDLER if ws.get(k) != "open")
    problems = []
    if unclassified:
        problems.append("OPEN WebSocket route(s) with no classification — add a guard, or list under "
                        "WS_GUARDED_IN_HANDLER and prove it in test_route_inhandler_guards.py: "
                        + ", ".join(unclassified))
    if stale:
        problems.append("WS_GUARDED_IN_HANDLER lists routes that are gone or now dependency-guarded: "
                        + ", ".join(stale))
    assert not problems, "\n".join(problems)


def test_websocket_classifier_sees_included_and_guarded_upgrades():
    """The enumeration itself: an included router's upgrade route is found under its
    real prefix, a dependency guard is read, and an unguarded one reads "open"."""
    from fastapi import APIRouter, Depends, FastAPI, WebSocket

    async def admin_guard():
        return None

    router = APIRouter(prefix="/x")

    @router.websocket("/open")
    async def _open(ws: WebSocket):
        await ws.close()

    @router.websocket("/guarded", dependencies=[Depends(admin_guard)])
    async def _guarded(ws: WebSocket):
        await ws.close()

    app = FastAPI()
    app.include_router(router)

    @app.websocket("/top")
    async def _top(ws: WebSocket):
        await ws.close()

    assert _ws_guards(app) == {"WS /x/open": "open", "WS /x/guarded": "admin", "WS /top": "open"}


def test_open_allowlists_split_into_in_handler_and_public():
    """H511: every open mutator is either credentialed in its handler (and proved) or
    public by design; nothing sits in INTENTIONALLY_OPEN on say-so alone."""
    runtime = _runtime_guards()
    mutators = {k for k in IN_HANDLER_GUARDED if k.split()[0] in MUTATING}
    problems = []
    if mutators | PUBLIC_BY_DESIGN != INTENTIONALLY_OPEN:
        problems.append("INTENTIONALLY_OPEN must equal IN_HANDLER_GUARDED mutators | PUBLIC_BY_DESIGN; "
                        f"diff: {sorted(INTENTIONALLY_OPEN ^ (mutators | PUBLIC_BY_DESIGN))}")
    if mutators & PUBLIC_BY_DESIGN:
        problems.append(f"both in-handler and public: {sorted(mutators & PUBLIC_BY_DESIGN)}")
    reads = {k for k in IN_HANDLER_GUARDED if k.startswith("GET ")}
    if reads & PUBLIC_READS:
        problems.append(f"both in-handler and public: {sorted(reads & PUBLIC_READS)}")
    if PUBLIC_READS | reads != INTENTIONALLY_OPEN_READS:
        problems.append("INTENTIONALLY_OPEN_READS must equal IN_HANDLER_GUARDED reads | PUBLIC_READS")
    not_open = sorted(k for k in IN_HANDLER_GUARDED if runtime.get(k) != "open")
    if not_open:
        problems.append(f"IN_HANDLER_GUARDED lists routes that are gone or dependency-guarded: {not_open}")
    assert not problems, "\n".join(problems)


def test_websocket_guards_match_snapshot():
    """H511 review: WebSocket tiers are pinned exactly like HTTP guards — a new
    upgrade route, a removed one, or a tier change (admin -> user, a dependency
    guard dropped) fails until tests/_snapshots/ws_route_auth.json is updated."""
    runtime = _ws_guards()
    snap = json.loads(WS_SNAPSHOT.read_text())
    assert runtime == snap, (
        "WebSocket route auth changed. If intended, update tests/_snapshots/ws_route_auth.json.\n"
        f"runtime={runtime}\nsnapshot={snap}")


def _mount_violations(app) -> dict:
    """Every mount (at any depth, by served path) that is not an allowlisted instance."""
    import importlib

    from tests._route_introspect import iter_mounts

    def allowed(path, mounted):
        dotted = ALLOWED_MOUNTS.get(path)
        if not dotted:
            return False
        module, _, cls = dotted.rpartition(".")
        return isinstance(mounted, getattr(importlib.import_module(module), cls))

    return {m.path: type(m.app).__name__ for m in iter_mounts(app) if not allowed(m.path, m.app)}


def test_every_mount_is_pinned():
    """H511 review: a mounted ASGI app is invisible to the HTTP route matrix, so every
    mount — top-level, inside an included router, or nested in a sub-app — must be an
    allowlisted instance at the path it is served under."""
    from agents.web import app
    from tests._route_introspect import iter_mounts

    assert {m.path for m in iter_mounts(app)} >= set(ALLOWED_MOUNTS), "a pinned mount is gone — drop it"
    unexpected = _mount_violations(app)
    assert not unexpected, (
        "Unclassified mounted sub-app(s) — guard it, or list it in ALLOWED_MOUNTS with "
        f"the reason it serves nothing credentialed: {unexpected}")


def test_mount_check_and_ws_walk_see_mounted_sub_apps():
    """The synthetic case: a WebSocket route on a mounted sub-app is enumerated under
    its mount prefix (so the WS pin catches it), and the mount itself is flagged."""
    from fastapi import FastAPI, WebSocket

    sub = FastAPI()

    @sub.websocket("/sock")
    async def _sock(ws: WebSocket):
        await ws.close()

    app = FastAPI()
    app.mount("/sub", sub)
    assert _ws_guards(app) == {"WS /sub/sock": "open"}

    from tests._route_introspect import iter_mounts
    assert [(m.path, type(m.app).__name__) for m in iter_mounts(app)] == [("/sub", "FastAPI")]
    assert _mount_violations(app) == {"/sub": "FastAPI"}


def test_mount_check_sees_a_mount_inside_an_included_router():
    """H511 review (round 2): `router.mount()` on an included APIRouter is served, with
    no guard, but sits behind fastapi's opaque `_IncludedRouter` — a top-level-only
    scan missed it. It is reported under the path that actually answers, and a
    StaticFiles-named impostor class at an allowlisted path is still refused."""
    from fastapi import APIRouter, FastAPI
    from fastapi.testclient import TestClient

    async def raw(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"unguarded"})

    router = APIRouter(prefix="/api")
    router.mount("/inner", raw)
    outer = APIRouter(prefix="/outer")
    outer.include_router(router)
    app = FastAPI()
    app.include_router(router)
    app.include_router(outer)

    from tests._route_introspect import iter_mounts
    served = {m.path for m in iter_mounts(app)}
    client = TestClient(app)
    for path in served:   # each reported path is the one that serves the mounted app
        assert client.get(path + "/x").text == "unguarded", path
    assert len(served) == 2 and "/inner" in served
    assert set(_mount_violations(app)) == served

    class StaticFiles:   # same class name as the allowlisted type, not the type
        async def __call__(self, scope, receive, send):
            await raw(scope, receive, send)

    impostor = FastAPI()
    impostor.mount("/static", StaticFiles())
    assert _mount_violations(impostor) == {"/static": "StaticFiles"}


def test_host_sub_apps_are_walked_like_mounts():
    """H511 review (round 3): starlette's `Host` route is a sibling of `Mount`, not a
    subclass — a host-dispatched sub-app was invisible to both walks. Its upgrade routes
    are enumerated under `//<host><path>` and the Host itself is a pinned mount, whether
    its app has a route table or is an opaque ASGI callable."""
    from fastapi import APIRouter, FastAPI, WebSocket
    from starlette.routing import Host, Mount

    sub = FastAPI()

    @sub.websocket("/s")
    async def _s(ws: WebSocket):
        await ws.close()

    async def raw(scope, receive, send):
        return None

    app = FastAPI()
    app.router.routes.append(Host("evil.example", app=sub))
    assert _ws_guards(app) == {"WS //evil.example/s": "open"}
    assert _mount_violations(app) == {"//evil.example": "FastAPI"}

    # A Host behind a Mount and inside an included router, and an opaque Host app.
    deep = FastAPI()
    deep.router.routes.append(Host("in.example", app=sub))
    router = APIRouter()
    router.routes.append(Host("raw.example", app=raw))
    app2 = FastAPI()
    app2.router.routes.append(Mount("/m", app=deep))
    app2.include_router(router)
    assert _ws_guards(app2) == {"WS /m//in.example/s": "open"}
    assert _mount_violations(app2) == {"/m": "FastAPI", "/m//in.example": "FastAPI",
                                       "//raw.example": "function"}


def _scan_in_body_guard_calls(root=None, rel_to=None):
    """AST-scan agents/ for every function whose body calls a guard or a tier primitive.

    Returns (guard_sites, tier_sites, suspicious). A site is "file:function", or
    "file:<module>" for a reference at module/class scope. Calls are matched by name,
    by an import alias of a name (`from ._deps import admin_guard as ag`), by a
    rebinding anywhere in the file (`ADMIN = web._admin_guard` at module scope, a
    class attribute, `g = ADMIN` in a body — resolved to a fixed point), and by a
    string lookup (`getattr(web, "_web_principal")`); a bare reference (a guard handed
    over as a callback, or the rebinding itself) is a site too. A reference inside
    `Depends(...)`/`Security(...)` is a declared dependency, not an in-body call, and
    is skipped. `suspicious` lists calls that cannot be doing their job: an async
    guard that is not awaited, a call under a constant-false `if`/`while`, or one
    inside a `try` with a broad handler (bare / `Exception` / `BaseException` /
    `HTTPException`, incl. an import alias or rebinding of those) through which some
    path neither raises nor returns. Round 4: that is judged per path (a conditional
    `return` followed by logging is a swallow) and wherever the try sits — a helper
    whose try is its last statement returns None to a caller that carries on, and a
    `finally:` runs after the swallow — so a refusing WebSocket handler must leave
    explicitly (`await ws.close(code=1008); return`). What a handler does before it
    leaves (closing the socket, logging) is not judged, except that a broad handler
    returning awaited work (`return await act(r)`) is a swallow. Round 5: a name bound
    to several watched names means all of them (the scan always terminates), and
    `with contextlib.suppress(<broad>)` (or an alias of `suppress`) around a guard is
    a swallow just like the try form."""
    import ast

    root = root or repo_root / "agents"
    rel_to = rel_to or repo_root
    watched = _GUARD_CALLS | _TIER_CALLS
    awaited_only = _GUARD_CALLS | {"owner_web_principal"}
    guard_sites, tier_sites, suspicious = set(), set(), []
    callee_funcs = set()   # ids of Call.func nodes, so a call is not also counted as a reference
    file_state = {"suppressors": set()}   # per-file: names that mean contextlib.suppress
    module = "<module>"
    base_refusals = {"Exception", "BaseException", "HTTPException"}   # what a guard raises

    def ref_name(node):
        return node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else ""

    # The ways a string constant can equal a watched name without showing it in the source: an
    # escape that stands for one of its characters (they are all lower-case letters and "_"), or
    # the name's first part before a line continuation, or in one literal and the rest in the next.
    assert all(re.fullmatch(r"[a-z_]+", name) for name in watched)
    firsts = tuple({name[:i] for name in watched for i in range(1, len(name))})
    char = "(?:5[fF]|[67][0-9a-fA-F])"
    escape = re.compile(rf"""\\(?:x{char}|u00{char}|U000000{char}|1[3-7][0-7]|N\{{|(\r?\n))""")
    two_literals = re.compile(rf"""["'](?:{"|".join(sorted(firsts, reverse=True))})["']"""
                              r"""\s*(?:#[^\n]*\n\s*)*[rRbBuUfF]{0,2}["']""")

    def may_be_spelled_apart(text):
        return any(not m[1] or text.endswith(firsts, 0, m.start()) for m in escape.finditer(text)) \
            or bool(two_literals.search(text))

    def tree_with_a_site(text):
        """The parsed file, or None for one no site can be in: every call, reference and alias
        spells a watched name (compared after NFKC, as Python does), and so does a lookup
        string, unless it is spelled apart; those files are checked constant by constant.
        Most files are neither, and parsing the whole tree is most of what this scan costs."""
        spelled = text if text.isascii() else unicodedata.normalize("NFKC", text)
        named = any(name in spelled for name in watched)
        if not named and not may_be_spelled_apart(text):
            return None
        tree = ast.parse(text)
        if named or any(isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value in watched
                        for n in ast.walk(tree)):
            return tree
        return None

    def bindings(tree):
        """Every import alias and every (target, value) assignment of the file, in one walk."""
        imported, pairs = [], []
        for n in ast.walk(tree):
            if isinstance(n, ast.ImportFrom):
                imported += [(a.asname, a.name) for a in n.names if a.asname]
            elif isinstance(n, ast.Assign):
                pairs += [(ref_name(t), ref_name(n.value)) for t in n.targets]
            elif isinstance(n, (ast.AnnAssign, ast.NamedExpr)) and n.value is not None:
                pairs.append((ref_name(n.target), ref_name(n.value)))
        # An assignment that names nothing on one side cannot rebind anything.
        return imported, [(dst, src) for dst, src in pairs if dst and src]

    def rebindings(found, base):
        """name -> set of base names it may mean, for `from x import B as n` and any
        `n = <ref to B or to another such n>` (plain, annotated or walrus). The map is
        file-global, so one name bound to two bases (`g = web._admin_guard` in one
        handler, `g = web._user_guard` in another) means both: sets only grow, so the
        fixed point is reached; the pass cap is a backstop (round 5)."""
        out = {}
        imported, pairs = found
        for alias, name in imported:
            if name in base:
                out.setdefault(alias, set()).add(name)
        for _ in range(len(pairs) + 1):
            changed = False
            for dst, src in pairs:
                resolved = {src} if src in base else out.get(src, set())
                if resolved and dst not in base and not resolved <= out.get(dst, set()):
                    out.setdefault(dst, set()).update(resolved)
                    changed = True
            if not changed:
                break
        return out

    def resolve(aliases, raw):
        return aliases.get(raw) or {raw}

    def suppressing(with_node, refusals, suppressors):
        """`with contextlib.suppress(<broad>)` (or an alias of `suppress`) swallows a
        refusal raised in its body exactly like `try/except <broad>: pass` (round 5)."""
        for item in with_node.items:
            ctx = item.context_expr
            if isinstance(ctx, ast.Call) and ref_name(ctx.func) in suppressors \
                    and any(ref_name(a) in refusals for a in ctx.args):
                return True
        return False

    def stmt_exits(s):
        """Every path through statement `s` ends in a raise or a return."""
        if isinstance(s, (ast.Raise, ast.Return)):
            return True
        if isinstance(s, ast.If):
            return must_exit(s.body) and must_exit(s.orelse)
        if isinstance(s, (ast.With, ast.AsyncWith)):
            return must_exit(s.body)
        if isinstance(s, ast.Try):
            if must_exit(s.finalbody):
                return True
            return (must_exit(s.body) or must_exit(s.orelse)) and all(must_exit(h.body) for h in s.handlers)
        return False

    def must_exit(stmts):
        return any(stmt_exits(s) for s in stmts)

    def swallowing(try_node, refusals):
        def catches_refusal(handler):
            if handler.type is None:
                return True
            kinds = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
            return any(ref_name(k) in refusals for k in kinds)

        def returns_work(handler):
            # `return await act(r)` in the handler turns the refusal into the
            # privileged result (round 5). A plain `return <response>` is a refusal.
            return any(isinstance(n, ast.Return) and isinstance(n.value, ast.Await)
                       for stmt in handler.body for n in ast.walk(stmt))
        return any(catches_refusal(h) and (not must_exit(h.body) or returns_work(h))
                   for h in try_node.handlers)

    def visit(node, owner, rel, aliases, refusals, dead, awaited):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                name = owner if isinstance(child, ast.Lambda) else child.name
                visit(child, name, rel, aliases, refusals, False, False)
                continue
            child_dead = dead
            if isinstance(child, (ast.If, ast.While)) and isinstance(child.test, ast.Constant) \
                    and not child.test.value:
                # Only the body is dead; the else branch (orelse) runs.
                for stmt in child.body:
                    visit_stmt(stmt, owner, rel, aliases, refusals, True)
                for stmt in child.orelse:
                    visit_stmt(stmt, owner, rel, aliases, refusals, dead)
                continue
            if isinstance(child, ast.Try) and swallowing(child, refusals):
                for stmt in child.body:
                    visit_stmt(stmt, owner, rel, aliases, refusals, True)
                for part in (*child.handlers, *child.orelse, *child.finalbody):
                    visit_stmt(part, owner, rel, aliases, refusals, dead)
                continue
            if isinstance(child, (ast.With, ast.AsyncWith)) \
                    and suppressing(child, refusals, file_state["suppressors"]):
                for item in child.items:
                    visit_stmt(ast.Expr(value=item.context_expr), owner, rel, aliases, refusals, dead)
                for stmt in child.body:
                    visit_stmt(stmt, owner, rel, aliases, refusals, True)
                continue
            names = set()
            if isinstance(child, ast.Call):
                fn = child.func
                raw = ref_name(fn)
                names = resolve(aliases, raw)
                callee_funcs.add(id(fn))
                if raw in _DEPENDENCY_WRAPPERS:
                    continue   # Depends(admin_guard): a declared dependency, not an in-body call
            elif owner != module and isinstance(child, ast.Constant) and child.value in watched:
                names = {child.value}   # getattr(module, "<name>") lookup
            elif isinstance(child, (ast.Name, ast.Attribute)) \
                    and isinstance(child.ctx, ast.Load) and id(child) not in callee_funcs:
                # A bare reference (`g = web._admin_guard`, a guard passed as a callback)
                # is a site too — at module/class scope as "<module>" (round 4).
                names = resolve(aliases, ref_name(child))
            hits = names & watched
            if hits:
                site = f"{rel}:{owner}"
                if hits & _GUARD_CALLS:
                    guard_sites.add(site)
                if hits - _GUARD_CALLS:
                    tier_sites.add(site)
                line = f"{rel}:{child.lineno} {'|'.join(sorted(hits))}"
                if child_dead:
                    suspicious.append(line + " (dead or swallowed)")
                elif isinstance(child, ast.Call) and hits & awaited_only and not awaited:
                    suspicious.append(line + " (not awaited)")
            visit(child, owner, rel, aliases, refusals, child_dead, isinstance(child, ast.Await))

    def visit_stmt(stmt, owner, rel, aliases, refusals, dead):
        wrapper = ast.Module(body=[stmt], type_ignores=[])
        visit(wrapper, owner, rel, aliases, refusals, dead, False)

    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(rel_to).as_posix()
        if rel == "agents/core/routers/_deps.py":   # the lazy wrappers themselves
            continue
        try:
            tree = tree_with_a_site(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        if tree is None:
            continue
        found = bindings(tree)
        aliases = rebindings(found, watched)
        refusals = base_refusals | set(rebindings(found, base_refusals))
        file_state["suppressors"] = {"suppress"} | set(rebindings(found, {"suppress"}))
        callee_funcs.clear()    # node ids are only meaningful while this tree is alive
        visit(tree, module, rel, aliases, refusals, False, False)
    return guard_sites, tier_sites, suspicious


def test_every_in_body_guard_call_is_pinned():
    """H511 review: a credential check inside a handler (or a helper it calls) is
    found by the AST scan, so it cannot hide behind a "user"/"open" classification:
    each site is pinned in IN_HANDLER_GUARD_SITES / IN_HANDLER_TIER_SITES with the
    probes that prove it, and no scanned call may be dead, swallowed or un-awaited."""
    guard_sites, tier_sites, suspicious = _scan_in_body_guard_calls()
    problems = []
    if guard_sites != set(IN_HANDLER_GUARD_SITES):
        problems.append(f"in-body guard call sites changed: new={sorted(guard_sites - set(IN_HANDLER_GUARD_SITES))} "
                        f"gone={sorted(set(IN_HANDLER_GUARD_SITES) - guard_sites)}")
    tier_only = tier_sites - guard_sites
    if tier_only != set(IN_HANDLER_TIER_SITES):
        problems.append(f"in-body tier decision sites changed: new={sorted(tier_only - set(IN_HANDLER_TIER_SITES))} "
                        f"gone={sorted(set(IN_HANDLER_TIER_SITES) - tier_only)}")
    if suspicious:
        problems.append(f"guard calls that cannot take effect: {suspicious}")
    empty = sorted(k for k, v in {**IN_HANDLER_GUARD_SITES, **IN_HANDLER_TIER_SITES}.items() if not v)
    if empty:
        problems.append(f"pinned sites with no probe: {empty}")
    assert not problems, "\n".join(problems)


def test_guard_scan_flags_aliases_lookups_and_inert_calls(tmp_path):
    """The scan itself: an aliased import and a getattr lookup are sites; a call under
    `if False:`, inside a swallowing try, or never awaited is flagged as inert."""
    pkg = tmp_path / "agents"
    pkg.mkdir()
    (pkg / "mod.py").write_text(
        "from agents.core.routers._deps import admin_guard as ag\n"
        "async def aliased(r):\n    await ag(r)\n"
        "def looked_up(web, r):\n    return getattr(web, '_web_principal')(r).admin\n"
        "async def dead(r):\n    if False:\n        await ag(r)\n"
        "async def swallowed(r):\n    try:\n        await ag(r)\n    except Exception:\n        pass\n"
        "async def discarded(r):\n    ag(r)\n"
        "async def live_else(r):\n    if 0:\n        pass\n    else:\n        await ag(r)\n"
        "async def narrow(r):\n    try:\n        await ag(r)\n    except WebSocketDisconnect:\n        pass\n"
        # Round 3: a broad handler that only logs swallows the refusal (the work after
        # the try still runs); one that re-raises or returns (after closing) does not.
        # Round 4: a try that ends its function is no longer exempt — closing without
        # leaving (`terminal`, line 34) is flagged; `refused` is the accepted shape.
        "async def logged(r):\n    try:\n        await ag(r)\n    except Exception as e:\n"
        "        logger.warning(e)\n    return await act(r)\n"
        "async def terminal(ws):\n    try:\n        await ag(ws)\n        await ws.send_text('x')\n"
        "    except HTTPException:\n        await ws.close(code=1008)\n"
        "async def reraised(r):\n    try:\n        await ag(r)\n    except Exception as e:\n"
        "        logger.warning(e)\n        raise\n"
        "async def refused(ws):\n    try:\n        await ag(ws)\n    except HTTPException:\n"
        "        await ws.close(code=1008)\n        return\n"
        # A local rebinding of a guard, and the credential-decision primitives.
        "async def rebound(web, r):\n    g = web._admin_guard\n    await g(r)\n"
        "def authed(web, r):\n    if not web._request_is_authed(r):\n        return 401\n"
        "def required(web):\n    return web._user_credential_required()\n"
        "def mcp_check(web, t):\n    return web._mcp_agent_identity_check(t)\n"
        # A dependency declaration is not an in-body call.
        "def wired(router, x):\n    router.include_router(x, dependencies=[Depends(ag)])\n")
    guard, tier, suspicious = _scan_in_body_guard_calls(pkg, tmp_path)
    assert guard == {f"agents/mod.py:{f}"
                     for f in ("aliased", "dead", "swallowed", "discarded", "live_else", "narrow",
                               "logged", "terminal", "reraised", "refused", "rebound")}
    assert tier == {f"agents/mod.py:{f}" for f in ("looked_up", "authed", "required", "mcp_check")}
    assert {s.split()[0] for s in suspicious} == {
        "agents/mod.py:8", "agents/mod.py:11", "agents/mod.py:15", "agents/mod.py:28",
        "agents/mod.py:34"}


def test_guard_scan_reads_a_name_that_the_source_does_not_show(tmp_path):
    """Most files are skipped because they spell no watched name. A lookup string split over
    two literals, one written with any escape or continued on the next line, and an identifier in
    compatibility characters are the same name to Python, so none of them gets a file skipped."""
    pkg = tmp_path / "agents"
    pkg.mkdir()
    (pkg / "split.py").write_text(
        'def a(web, r):\n    return getattr(web, "_web_"  # the rest follows\n                   "principal")(r)\n',
        encoding="utf-8")
    escaped = {"hex": "\\x5fweb_principal", "hex_letter": "_\\x77eb_principal", "octal": "\\137web_principal",
               "octal_letter": "_we\\142_principal", "short": "_web\\u005Fprincipal", "long": "_web\\U0000005fprincipal",
               "named": "_web\\N{LOW LINE}principal", "continued": "_web_\\\nprincipal", "windows": "_web_\\\r\nprincipal"}
    for name, spelled in escaped.items():
        (pkg / f"{name}.py").write_bytes(f'def b(web, r):\n    return getattr(web, "{spelled}")(r)\n'.encode())
    (pkg / "wide.py").write_text(
        "def c(web, r):\n    return web._web_\uff50rincipal(r)\n", encoding="utf-8")
    (pkg / "plain.py").write_text('def d(web, r):\n    return getattr(web, "_web_" "page")(r)\n', encoding="utf-8")
    _, tiers, _ = _scan_in_body_guard_calls(pkg, tmp_path)
    assert tiers == {"agents/split.py:a", "agents/wide.py:c", *(f"agents/{name}.py:b" for name in escaped)}


def test_guard_scan_sees_module_aliases_and_every_swallowing_path(tmp_path):
    """H511 round 4: the scan resolves a guard rebound at module or class scope (and
    reports that reference itself), and a broad handler only counts as stopping the
    guarded flow when *every* path through it raises or returns — a helper whose try
    is its last statement, a `finally:` doing the work, a conditional return, or an
    aliased `HTTPException` no longer hide a swallowed refusal. Lines marked `# FLAG`
    must be reported; nothing else may be."""
    pkg = tmp_path / "agents"
    pkg.mkdir()
    src = (
        "from fastapi import HTTPException as HE\n"
        "from agents import web\n"
        "ADMIN = web._admin_guard\n"
        "RENAMED = ADMIN\n"
        "class K:\n"
        "    guard = web._user_guard\n"
        "async def via_module_alias(r):\n"
        "    await ADMIN(r)\n"
        "    return await act(r)\n"
        "async def via_rebinding(r):\n"
        "    await RENAMED(r)\n"
        "async def via_class(r):\n"
        "    await K.guard(r)\n"
        "async def bare_alias(r):\n"
        "    ADMIN(r)  # FLAG\n"
        # A helper that logs the refusal and falls off its end: the caller carries on.
        "async def _require(r):\n"
        "    try:\n"
        "        await ADMIN(r)  # FLAG\n"
        "    except HE:\n"
        "        logger.warning('denied')\n"
        "async def handler(r):\n"
        "    await _require(r)\n"
        "    return await act(r)\n"
        # The work in `finally` runs after the refusal was swallowed.
        "async def fin(r):\n"
        "    try:\n"
        "        await ADMIN(r)  # FLAG\n"
        "    except Exception:\n"
        "        logger.warning('x')\n"
        "    finally:\n"
        "        await act(r)\n"
        # Only one branch of the handler leaves.
        "async def partial_return(r, flag):\n"
        "    try:\n"
        "        await ADMIN(r)  # FLAG\n"
        "    except Exception as e:\n"
        "        if flag:\n"
        "            return None\n"
        "        logger.warning(e)\n"
        "    return await act(r)\n"
        # Every path leaves: not flagged.
        "async def all_paths_leave(r, flag):\n"
        "    try:\n"
        "        await ADMIN(r)\n"
        "    except HE as e:\n"
        "        if flag:\n"
        "            return None\n"
        "        else:\n"
        "            raise\n"
        "    return await act(r)\n"
        # The real WebSocket shape: refuse with a close, leave, clean up in finally.
        "async def ws_endpoint(ws):\n"
        "    tail = None\n"
        "    try:\n"
        "        await ADMIN(ws)\n"
        "        await ws.accept()\n"
        "    except (HE, ValueError):\n"
        "        await ws.close(code=1008)\n"
        "        return\n"
        "    except WebSocketDisconnect:\n"
        "        pass\n"
        "    finally:\n"
        "        if tail is not None:\n"
        "            await tail.close()\n"
    )
    (pkg / "mod.py").write_text(src)
    guard, tier, suspicious = _scan_in_body_guard_calls(pkg, tmp_path)
    assert guard == {f"agents/mod.py:{f}" for f in (
        "<module>", "via_module_alias", "via_rebinding", "via_class", "bare_alias", "_require", "fin",
        "partial_return", "all_paths_leave", "ws_endpoint")}
    assert tier == set()
    flagged = {f"agents/mod.py:{n}" for n, line in enumerate(src.splitlines(), 1) if "# FLAG" in line}
    assert {s.split()[0] for s in suspicious} == flagged, suspicious


def _scan_with_deadline(pkg, rel_to, seconds=20):
    """Run the scan in a daemon thread so a non-terminating scan fails the test instead
    of hanging the suite (independent of whether pytest-timeout is configured)."""
    import threading

    box = {}

    def run():
        box["out"] = _scan_in_body_guard_calls(pkg, rel_to)

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(seconds)
    assert not worker.is_alive(), f"guard scan did not terminate within {seconds}s"
    return box["out"]


def test_guard_scan_terminates_when_one_name_binds_two_guards(tmp_path):
    """H511 review (round 5): one local name bound to two different watched names in a
    file (`g = web._admin_guard` in one handler, `g = web._user_guard` in another) used
    to flip the file-global rebinding map forever. The map now unions every base a name
    can mean, so the scan ends and reports both sites; a name that may mean a guard is
    classified as a guard site (and, if it may also mean a tier primitive, a tier site)."""
    pkg = tmp_path / "agents"
    pkg.mkdir()
    (pkg / "m.py").write_text(
        "from agents import web\n"
        "async def a(r):\n    g = web._admin_guard\n    await g(r)\n    return 1\n"
        "async def b(r):\n    g = web._user_guard\n    await g(r)\n    return 2\n"
        # A rebinding cycle through two names must also terminate.
        "x = y\ny = x\nx = web._admin_guard\n"
        "async def c(r):\n    await y(r)\n"
        # A name that may be a guard or a tier primitive.
        "async def d(web, r):\n    h = web._request_is_authed\n    h = web._admin_guard\n"
        "    await h(r)\n")
    guard, tier, suspicious = _scan_with_deadline(pkg, tmp_path)
    assert guard == {f"agents/m.py:{f}" for f in ("a", "b", "c", "d", "<module>")}
    assert tier == {"agents/m.py:d"}
    assert suspicious == []


def test_guard_scan_flags_suppress_and_returning_the_work(tmp_path):
    """H511 review (round 5): `with contextlib.suppress(Exception):` around a guard is
    the same swallow as `try/except Exception: pass` and is flagged (also through an
    import alias of `suppress` or of the exception); a broad handler that returns the
    awaited work itself (`return await act(r)`) turns the refusal into the privileged
    result and is flagged too. Lines marked `# FLAG` must be reported; nothing else."""
    pkg = tmp_path / "agents"
    pkg.mkdir()
    src = (
        "import contextlib\n"
        "from contextlib import suppress as quiet\n"
        "from fastapi import HTTPException as HE\n"
        "from agents import web\n"
        "async def c(r):\n"
        "    with contextlib.suppress(Exception):\n"
        "        await web._admin_guard(r)  # FLAG\n"
        "    return 1\n"
        "async def aliased(r):\n"
        "    async with quiet(ValueError, HE):\n"
        "        await web._admin_guard(r)  # FLAG\n"
        "    return await act(r)\n"
        "async def narrow(r):\n"
        "    with contextlib.suppress(ValueError):\n"
        "        await web._admin_guard(r)\n"
        "    return 1\n"
        "async def other_ctx(r):\n"
        "    with open('x') as fh, contextlib.suppress(OSError):\n"
        "        await web._admin_guard(r)\n"
        "    return fh\n"
        "async def d(r):\n"
        "    try:\n"
        "        await web._admin_guard(r)  # FLAG\n"
        "    except Exception:\n"
        "        return await act(r)\n"
        "    return await act(r)\n"
        "async def refuse_with_response(r):\n"
        "    try:\n"
        "        await web._admin_guard(r)\n"
        "    except HE as e:\n"
        "        return JSONResponse({'error': e.detail}, status_code=e.status_code)\n"
        "    return await act(r)\n"
    )
    (pkg / "s.py").write_text(src)
    guard, tier, suspicious = _scan_with_deadline(pkg, tmp_path)
    assert guard == {f"agents/s.py:{f}" for f in
                     ("c", "aliased", "narrow", "other_ctx", "d", "refuse_with_response")}
    assert tier == set()
    flagged = {f"agents/s.py:{n}" for n, line in enumerate(src.splitlines(), 1) if "# FLAG" in line}
    assert {s.split()[0] for s in suspicious} == flagged, suspicious


def test_step_up_routes_are_user_tier():
    """A step-up entry must name a live route whose dependency tier is "user" — the
    in-handler admin check is what the probe proves on top of it."""
    runtime = _runtime_guards()
    wrong = {k: runtime.get(k) for k in IN_HANDLER_STEP_UP if runtime.get(k) != "user"}
    assert not wrong, f"IN_HANDLER_STEP_UP entries not user-tier routes: {wrong}"


WORKSPACE_PUBLIC = {
    "GET /api/workspace/session", "POST /api/workspace/setup", "POST /api/workspace/login",
    "POST /api/workspace/login/sso", "POST /api/workspace/invites/lookup",
    "POST /api/workspace/invites/accept",
}


def test_workspace_routes_use_only_workspace_tiers():
    """Nerva Workspace authenticates people of a company, never the hub owner: no
    /api/workspace route may ride on a hub token tier, and the only open ones are the
    six public entry points above (anything else open is an unguarded company route)."""
    runtime = _runtime_guards()
    workspace = {k: g for k, g in runtime.items() if k.split(" ", 1)[1].startswith("/api/workspace")}
    assert len(workspace) >= 60, sorted(workspace)
    hub_tiers = sorted(k for k, g in workspace.items() if g in {"user", "admin"})
    assert not hub_tiers, f"workspace routes on a hub tier: {hub_tiers}"
    assert {k for k, g in workspace.items() if g == "open"} == WORKSPACE_PUBLIC
    admin_paths = {k for k, g in workspace.items() if g == "ws_admin"}
    assert all("/admin/" in k for k in admin_paths), sorted(admin_paths)
    assert all(g == "ws_admin" for k, g in workspace.items() if "/api/workspace/admin/" in k)
