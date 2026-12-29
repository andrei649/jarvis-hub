"""HUD v2 — parity gate (P4).

Every backend HTTP route must map to a v2 surface (a mode / chrome) **or** be
explicitly ``NOT_IN_HUD`` (machine-facing: well-known, MCP-server RPC, the
agent-callable memory tool). This fails if a new endpoint is added to
``agents/web.py`` without deciding where it lives in the HUD — so the v2 redesign
can't silently drop a capability we built.

Pure text analysis of ``web.py`` (no app import), so it runs anywhere pytest does.
See ``docs/design/HUD_V2_IMPLEMENTATION_PLAN.md`` §8 and the coverage map in
``docs/design/HUD_V2_COVERAGE_AND_PLAN.md``.
"""

import ast
import json
import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
_AGENTS = REPO / "agents"
WEB = _AGENTS / "web.py"
# CLN-3 moves routes out of the web.py god-object into per-domain APIRouters in
# agents/core/routers/. The parity gate must still see every route, so it scans
# both the inline @app.* routes in web.py AND the @router.* routes in those
# extracted modules — otherwise an extracted endpoint would silently escape the
# "every route has a v2 home" check.
ROUTERS = _AGENTS / "core" / "routers"
GAP = Path(__file__).resolve().parent.parent / "frontend" / "src" / "gap.tsx"
OPERATOR = Path(__file__).resolve().parent.parent / "frontend" / "src" / "operator-panel.tsx"

# Ordered (prefix, surface); first match wins, so put the more specific prefixes
# first. Surfaces mirror the v2 modes + chrome. NOT_IN_HUD = surfaced nowhere by
# design (machine-facing). Keep this in sync with the v2 IA when adding routes.
RULES = [
    # served shells / infra
    ("/v2", "shell"),
    ("/v1/capabilities", "NOT_IN_HUD"),  # external-client chat/session protocol discovery
    ("/v1/toolsets", "NOT_IN_HUD"),  # H477: what a client program may use; the owner's page is Console → Skills → Tools
    ("/v1/skills", "NOT_IN_HUD"),
    ("/v1/runs", "NOT_IN_HUD"),  # H476: the owner's own programs; the conversation and the approvals show in the HUD
    ("/v1/nous", "NOT_IN_HUD"),  # H041: programs on this computer; Integrations opens and closes it
    ("/v1", "shell"),
    ("/static", "shell"),
    ("/favicon", "shell"),
    ("/sw.js", "shell"),
    ("/admin", "admin"),
    ("/api/gateways", "admin"),  # H175: Settings → Gateways, and the windows opened on one
    ("/api/profile-scope", "admin"),  # H203: "Applies to" on every page of the frame, and before each write
    # Nerva Workspace — a separate B2B web app, not a HUD surface: its own SPA at
    # /workspace (agents/web/workspace) calls every /api/workspace route; the caller gate
    # below reads frontend/src/workspace like any other client.
    ("/api/workspace", "workspace"),
    ("/workspace", "workspace"),
    # The HUD text composer and Console → Memory → Vault offer scoped note retrieval,
    # note inspection, live status/reindex and inbox capture; the 3D galaxy/workshop canvas stays in /os.
    ("/api/os/status", "memory"),
    ("/api/os/brain/reindex", "memory"),
    ("/api/os/brain/capture", "memory"),
    ("/api/os/brain/chat-note", "cockpit"),
    ("/api/os/brain/retrieve", "cockpit"),
    ("/api/os/brain/note", "cockpit"),
    ("/api/kanban/board-note/preview", "cockpit"),
    ("/api/kanban/events", "build"),  # H581: `nerva kanban watch|tail` reads it; the page has the socket of that address
    ("/api/kanban/events/ticket", "build"),  # H159: opens the board's live events (KanbanView)
    ("/api/kanban/swarm", "build"),  # H470: makes a swarm and reads its state (KanbanView)
    ("/api/os/workshop/project", "cockpit"),  # GET project and projects; saving stays in /os.
    # Separate /os client owns the 3D galaxy (/api/os/brain) and live 3D workshop editor:
    # docs/design/HUD_V2_REMAINING.md and mobile/PARITY.md.
    ("/api/os/", "HUD_GAP:jarvis-os"),
    ("/os", "HUD_GAP:jarvis-os"),
    ("/screen", "NOT_IN_HUD"),  # H535: the page a TV or a tablet opens; the Media Director page pairs it
    # machine-facing — intentionally not a HUD surface
    ("/.well-known/", "NOT_IN_HUD"),
    ("/healthz", "NOT_IN_HUD"),  # H23.11 liveness probe (LB / systemd / Docker HEALTHCHECK)
    ("/readyz", "NOT_IN_HUD"),  # H23.11 readiness probe (503 until boot completes)
    ("/metrics", "NOT_IN_HUD"),  # AUD-17 Prometheus golden-signals scrape (machine-facing)
    ("/api/mcp/server", "NOT_IN_HUD"),
    ("/api/memory/tool-spec", "NOT_IN_HUD"),
    ("/api/memory/search-tool", "NOT_IN_HUD"),
    ("/api/security/dependencies/audit", "NOT_IN_HUD"),  # H022 host CLI inventories its own install
    ("/api/curator/", "trust"),  # H347: Console → Trust (SkillCuratorPanel), beside `nerva curator`
    ("/api/acp/", "NOT_IN_HUD"),  # G11 `nerva acp`: an editor's ACP agent opens/closes its sessions
    # T-0.29 PWA: fetched by the BROWSER (install prompt / SW registration), never
    # rendered as a panel — a HUD surface for them would be meaningless.
    ("/manifest.webmanifest", "NOT_IN_HUD"),
    ("/sw-v2.js", "NOT_IN_HUD"),
    # T-0.20 vault (Console → Memory), T-0.53 design manifest (Console → Observe).
    ("/api/vault", "memory"),
    ("/api/packs", "interop"),          # T-0.58 typed Pack Manager inventory
    ("/api/design-manifest", "observe"),
    ("/api/widget/", "interop"),  # embeddable widget runtime (managed under Interop)
    ("/api/ops/estop", "admin"),  # global emergency stop (hermes v2026.8.27 port) — owner control
    ("/api/hermes/", "admin"),  # managed runtime controls and task approvals in Admin → Hermes Runtime
    # cockpit / conversation
    ("/chat", "cockpit"),
    ("/api/chat/cloud-history/preview", "cockpit"),
    ("/api/chat/attachments", "cockpit"),                   # H580: the files under a reply
    ("/api/chat/models", "cockpit"),                        # H364: the composer's model for one message
    ("/api/status", "cockpit"),
    ("/status", "cockpit"),
    ("/api/agents/opinions", "cockpit"),
    ("/api/agents", "agents"),
    ("/agents", "agents"),
    ("/dashboard", "cockpit"),
    ("/api/dashboard", "cockpit"),  # P1 G1 unified "Today in Jarvis" feed (home narrative)
    # AD day report: the redacted, shareable projection of one day plus Proof-of-Action
    # receipts — Console → Start (TodayReceiptPanel), the cockpit's own narrative tier.
    ("/api/report/", "cockpit"),
    # 1.1.0 operator wave: the observe-only host probe — what this machine can offer
    # the computer operator and what is blocking — Console → Build (HostReadinessPanel),
    # beside the desktop allowlist and operator surfaces it explains.
    ("/api/host/", "build"),
    ("/ticker", "cockpit"),
    ("/tasks", "cockpit"),
    ("/api/cognition", "cockpit"),
    ("/api/power", "cockpit"),          # H182: the shell's PowerChip (poll + stream)
    ("/tts", "cockpit"),
    ("/sessions", "cockpit"),
    ("/memory/clear", "cockpit"),
    ("/api/canvas", "cockpit"),
    (
        "/api/onboarding",
        "cockpit",
    ),  # H23.20 first-run wizard + activation funnel (lands in the cockpit)
    ("/api/system/", "cockpit"),  # 0.62 System Profiles — usage-mode selector (system/home setting)
    ("/api/help/", "cockpit"),  # H165 in-app documentation — the console's Start group (DocsPanel)
    ("/api/pets", "cockpit"),  # H214+H238+H590 Petdex, Hatch-a-Pet & reactive companion (PetsPanel + overlay)
    ("/api/trust/status", "topbar"),
    ("/api/auth/", "topbar"),  # H509 owner browser sign-in screen + corner sign-out (owner-sign-in.tsx)
    # memory & knowledge
    ("/api/kg/", "memory"),
    ("/api/memory/", "memory"),
    ("/api/memory", "memory"),  # H422 the curated memory's status: the Long-Term Memory panel and `nerva memory`
    ("/memory/stats", "memory"),
    ("/memory", "memory"),
    ("/api/local-docs", "memory"),
    ("/api/capture", "memory"),
    ("/api/context", "memory"),  # runtime context compression (H20.3)
    ("/api/ingestion/", "memory"),  # 0.37 ingestion-provenance audit ledger (Memory cluster panel)
    ("/api/coach/", "knowledge"),  # 0.43 Learning Coach pack — spaced repetition + curriculum
    # finance / market intel
    ("/api/market/", "finance"),  # P3 Market Intel pack — the Finance surface (modes4 "Gecko")
    ("/api/finance/", "finance"),  # the owner's bank accounts from the CSV export, masked
    # trust / security / payments
    (
        "/api/security-skills/",
        "trust",
    ),  # 0.42 Security Skills pack — curated ATT&CK/D3FEND/CSF knowledge
    ("/api/security/", "trust"),
    ("/security", "trust"),
    ("/api/secrets/", "trust"),
    ("/api/capabilities", "trust"),  # H27.8 capability registry → ReadinessPanel
    # op-permission-ledger: the consent ledger (what Nerva may touch, and the revoke that
    # narrows it) — Console → Trust (PermissionsPanel). Before /api/payments; no broader
    # /api/perm* prefix exists.
    ("/api/permissions", "trust"),
    ("/api/payments", "trust"),
    # autonomy
    ("/autonomy/", "autonomy"),
    ("/api/autonomy/", "autonomy"),
    ("/api/terminal/", "autonomy"),  # H138: Build → Automate → Terminal
    ("/api/environments/", "autonomy"),  # H219: Build → Automate → Execution targets
    ("/api/processes", "autonomy"),  # H302: Build → Automate → Background programs
    ("/api/presence", "autonomy"),  # H34.2 owner desk-presence → away-notify control
    ("/api/actions", "autonomy"),
    ("/api/missions", "autonomy"),  # Mission Workspaces (0.32) — long-horizon workspaces
    ("/api/jobs", "autonomy"),  # owner-scheduled jobs (Hermes absorption, wave 2)
    # E5.0 company mode: one owner-approved goal worked across turns and reboots —
    # Console → Autonomy & Agents (CompanyRoomPanel), beside the decision inbox whose
    # approvals every run depends on.
    ("/api/company/", "autonomy"),
    # 0.64 quickbar: a resolve-only preview, rendered in the same cluster as the
    # company room. It never executes a plan — see agents/core/routers/quickbar.py.
    ("/api/quickbar/", "autonomy"),
    ("/api/commands", "autonomy"),  # HA-4i: live chat-command catalog in QuickbarPanel
    ("/api/reflection", "autonomy"),
    ("/api/schedule/parse", "autonomy"),
    ("/api/transcripts", "autonomy"),
    # build (workflows / skills / sandbox / grammar / creative pipeline / visual workshop)
    ("/api/workshop/", "build"),
    ("/api/workshop", "build"),
    ("/api/creative/", "build"),  # P4 Creative pack — the Build surface (asset pipeline, modes2)
    ("/api/workflows", "build"),
    ("/api/tools/toolsets", "build"),  # H147: the toolsets grid of the Skills page
    ("/api/capabilities/hub", "build"),        # H204: what a skill or a tool group reaches (Skills page)
    ("/api/capabilities/toolsets/", "build"),  # H204: the switch of a tool group, for all or for one agent
    ("/api/skills", "build"),
    ("/api/skill-projects", "build"),  # H343: under the installed skills
    ("/api/skill-documents", "build"),  # H619: a skill from a document, on the Skills page
    ("/skills", "build"),
    ("/sandbox", "build"),
    ("/api/llm/grammar", "build"),
    ("/api/browser/broker/controller/", "NOT_IN_HUD"),  # H086: remote browser controller lease/poll/result wire
    ("/api/browser/broker/artifacts/{artifact_id}/download-ticket", "build"),  # H086: BrowserBrokerPanel ticket mint
    ("/api/browser/broker/artifacts/{artifact_id}/upload", "NOT_IN_HUD"),  # H086: remote browser one-shot HTTPS upload
    ("/api/browser/broker/artifacts/{artifact_id}/download", "NOT_IN_HUD"),  # H086: caller/tool one-shot HTTPS fetch
    ("/api/browser", "build"),
    ("/api/toolrpc", "build"),  # governed Tool-RPC for sandboxed pipelines (H20.1)
    ("/api/codeintel/", "build"),  # 0.31 Code Intelligence — AST symbol index over the source
    ("/api/git/", "build"),  # H186 Stage to pull request, with undo; worktrees (ShipBar, WorktreeList in CodeReviewPanel)
    ("/api/projects", "cockpit"),  # H196 projects, repo lanes and their chats (ProjectLanes, in the chat page's side column)
    ("/api/code-review/", "build"),  # F56 (E04) Local Git Diff & Inline Code Review (CodeReviewPanel)
    ("/api/research/", "build"),  # F57 (A04) Quote-Verified Deep Research Report Builder (WorkshopPage)
    ("/api/vlm", "build"),  # vision-language model adapter (H13.1)
    ("/api/screen/", "build"),  # T-0.25 ScreenReflex — Build/OperatorPanel neighbour, loopback-VLM only
    ("/api/desktop", "build"),  # governed desktop operator (H15.3)
    # op-host-probe: read-only "what can this host honestly offer the operator, and why
    # not" probe — the desktop operator's own honesty surface, so it lives beside it.
    ("/api/host/", "build"),
    ("/api/operator", "build"),  # H28.2 action-hierarchy selection (DRA-22/DRA-42)
    ("/api/media", "build"),  # governed generation + live Media Director panel (H12.24/H29)
    ("/api/ambient", "home"),  # H33 redacted live-monitor and decision transparency
    ("/api/acquisition", "build"),  # H32 governed capability lifecycle + hash-only audit
    # observe (traces / eval / quality / review / arena / resilience / bench / cost)
    ("/api/traces", "observe"),
    ("/api/eval", "observe"),
    ("/api/quality", "observe"),
    ("/api/review", "observe"),
    ("/api/arena", "observe"),
    ("/api/resilience", "observe"),
    ("/bench", "observe"),
    ("/api/cost", "observe"),
    ("/api/analytics", "observe"),
    ("/api/feedback", "observe"),  # H23.21 design-partner NPS/feedback (owner reviews it here)
    ("/api/self-improvement", "observe"),  # Self-Improvement dashboard: SelfImprovementPanel (Console → Observe)
    ("/api/support/", "observe"),  # 0.55 design-partner diagnostic bundle (triage surface)
    ("/api/metrics", "observe"),  # MOONSHOT §6 north-star meter (sibling of analytics/cost)
    ("/api/digest", "observe"),
    ("/brain", "observe"),
    ("/api/brain", "observe"),  # neural-mesh brain (live agents+models)
    ("/mission-control", "observe"),  # H34.1 Mission Control standalone page (swarm cockpit)
    ("/api/swarm", "observe"),  # H34.1 aggregated swarm feed driving Mission Control
    ("/map", "observe"),  # H34.7 Live System Map standalone page (topology + health)
    ("/api/system-map", "observe"),  # H34.7 subsystem-health feed driving the map
    ("/api/health/components", "observe"),
    ("/api/admin/tool-events", "observe"),  # Observe → Logs lazy ToolEventsDisclosure
    ("/api/admin/traces", "observe"),       # Usage and cost → Insights → Monitoring (H282)
    ("/api/admin/logs", "observe"),         # Observe → Logs (LogsPanel)
    # interop (a2a / mcp client mgmt / webhooks / external write-back + social)
    ("/api/a2a/", "interop"),
    ("/api/outside-agents", "build"),  # H421: Console → Build → Outside Agents
    ("/api/admin/mcp", "interop"),
    ("/api/admin/widgets", "interop"),
    ("/api/mcp", "interop"),
    ("/api/webhooks", "interop"),
    ("/api/outbound-webhooks", "interop"),   # H409: the outbound section of the WEBHOOKS card
    ("/api/integrations/", "interop"),
    ("/api/sync/peer/mailbox", "NOT_IN_HUD"),  # H040: hub-to-hub ciphertext-only E2E manifest mailbox
    ("/api/sync", "interop"),  # E2E device sync (H12.13 + H040 DeviceSyncPanel)
    ("/api/nodes", "interop"),  # governed node mesh (H12.17)
    # comms (rooms / notes / channel sender pairing / mic satellites)
    ("/api/rooms", "comms"),
    ("/api/notes", "comms"),
    ("/api/channels/", "comms"),
    ("/api/satellites", "comms"),  # shared-GPU mic satellites (H12.8)
    # agent ops (heartbeat / learning / templates)
    ("/heartbeat", "agents"),
    ("/learning", "agents"),
    ("/api/learning", "agents"),
    ("/api/agent-templates", "agents"),
    ("/api/subagents", "agents"),  # H20.6
    # admin (settings / env / models / llm lifecycle / oauth / oracle / plugins / voice / prompts / stats)
    ("/api/admin/", "admin"),
    ("/api/backup/download", "admin"),      # H162: the same page, for a browser that saves the file itself
    ("/api/files/", "admin"),  # G21 (H142): the owner's file browser (Files panel)
    ("/api/room-peers/peer/", "NOT_IN_HUD"),  # H658: hub-to-hub transport (signed, pinned keys)
    ("/api/room-peers", "admin"),  # H658: remote room members (Remote Members panel)
    ("/api/hooks", "admin"),  # G17 (H163/H021/H514/H408): owner event hooks (Hooks panel)
    ("/plugins", "admin"),
    ("/api/ui-plugins", "build"),  # H211: Build -> UI plugins
    ("/ui-plugins/frame", "build"),  # H211: the frame of an open plugin; `open` answers its address
    ("/api/plugins/permissions", "build"),  # H610: what every plugin may do, on Build -> Extensions
    ("/api/plugins/extension-packages", "build"),  # H028: the installed extensions, and how one goes away
    ("/api/plugins/extension-sources", "build"),  # H356: the owner's sources of extensions
    ("/api/plugins/extensions", "build"),  # read-only Extensions panel; mutations remain host CLI
    ("/api/models", "admin"),
    ("/api/model/auxiliary", "admin"),  # H379: who does each background task (ModelPanel)
    ("/api/llm/", "admin"),
    ("/api/oauth", "admin"),
    ("/api/oracle", "admin"),
    ("/api/voice", "admin"),
]

CORE_SURFACES = [
    "cockpit",
    "agents",
    "memory",
    "trust",
    "autonomy",
    "build",
    "observe",
    "interop",
    "comms",
    "admin",
]


def _router_prefix(source: str) -> str:
    """Honor a router's literal APIRouter prefix when scanning decorator paths."""
    for statement in ast.parse(source).body:
        if not isinstance(statement, ast.Assign) or not any(
            isinstance(target, ast.Name) and target.id == "router" for target in statement.targets
        ):
            continue
        call = statement.value
        if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name) or call.func.id != "APIRouter":
            continue
        for keyword in call.keywords:
            if keyword.arg == "prefix" and isinstance(keyword.value, ast.Constant) and isinstance(keyword.value.value, str):
                return keyword.value.value
    return ""


def _routes():
    app_pat = r'^@app\.(?:get|post|put|delete|patch)\("([^"]+)"'
    router_pat = r'^@router\.(?:get|post|put|delete|patch)\("([^"]+)"'
    found = set(re.findall(app_pat, WEB.read_text(encoding="utf-8"), re.M))
    for mod in sorted(ROUTERS.glob("*.py")):
        source = mod.read_text(encoding="utf-8")
        prefix = _router_prefix(source)
        found |= {prefix + path for path in re.findall(router_pat, source, re.M)}
    return sorted(found)


def _classify(path):
    if path == "/":
        return "cockpit"
    for prefix, surface in RULES:
        if path == prefix or path.startswith(prefix):
            return surface
    return "UNMAPPED"


def test_routes_extracted():
    routes = _routes()
    assert len(routes) > 150, f"expected the full route surface, got {len(routes)}"


def test_prefixed_hermes_routes_are_mapped_to_the_real_admin_panel():
    routes = _routes()
    assert "/api/hermes/approvals" in routes
    assert "/api/hermes/approvals/{task_id}/decision" in routes
    assert "/approvals" not in routes
    assert _classify("/api/hermes/approvals") == "admin"
    admin_source = (REPO / "frontend/src/modes3.tsx").read_text(encoding="utf-8")
    assert "<HermesRuntimePanel/>" in admin_source.split("function AdminMode", 1)[1]


def test_every_route_has_a_v2_home():
    unmapped = [p for p in _routes() if _classify(p) == "UNMAPPED"]
    assert not unmapped, (
        "HUD v2 parity gate: these backend routes have no v2 surface — add each to "
        "a mode or to NOT_IN_HUD in tests/test_hud_v2_parity.py:RULES:\n  " + "\n  ".join(unmapped)
    )


def test_core_surfaces_each_cover_a_route():
    covered = {_classify(p) for p in _routes()}
    missing = [s for s in CORE_SURFACES if s not in covered]
    assert not missing, f"v2 surfaces with no mapped route (IA regression?): {missing}"


def test_jarvis_os_is_an_explicit_native_hud_and_mobile_gap():
    """The HUD offers vault status/search/note/capture and project reads; the 3D galaxy/workshop editor lives in /os."""
    routes = {p for p in _routes() if p.startswith("/api/os/") or p in {"/os", "/os/{path:path}"}}
    assert len(routes) >= 7
    notes = {"/api/os/brain/retrieve", "/api/os/brain/note", "/api/os/brain/chat-note"}
    assert notes <= routes and all(_classify(path) == "cockpit" for path in notes)
    memory_os = {"/api/os/status", "/api/os/brain/reindex", "/api/os/brain/capture"}
    assert memory_os <= routes and all(_classify(path) == "memory" for path in memory_os)
    projects = {"/api/os/workshop/projects", "/api/os/workshop/project"}
    assert projects <= routes and all(_classify(path) == "cockpit" for path in projects)
    picker = (REPO / "frontend/src/workshop-projects.tsx").read_text(encoding="utf-8")
    assert all(path in picker for path in projects)
    gap_src = GAP.read_text(encoding="utf-8")
    for path in ("/api/os/status", "/api/os/brain/reindex", "/api/os/brain/retrieve", "/api/os/brain/note", "/api/os/brain/capture"):
        assert path in gap_src
    assert {_classify(p) for p in routes - projects - notes - memory_os} == {"HUD_GAP:jarvis-os"}
    lookup = (REPO / "frontend/src/composer-vault.tsx").read_text(encoding="utf-8")
    cockpit = (REPO / "frontend/src/cockpit.tsx").read_text(encoding="utf-8")
    assert all(path in lookup for path in {"/api/os/brain/retrieve", "/api/os/brain/note"}) and "apiFetchOnce(" in lookup
    assert "./composer-vault" in cockpit and "<VaultNoteReview draft={vault}/>" in cockpit
    for file in ("docs/design/HUD_V2_REMAINING.md", "mobile/PARITY.md"):
        doc = (REPO / file).read_text(encoding="utf-8")
        assert "ANDREI OS" in doc and "H18.38" in doc
        for route in ("/api/os/status", "/api/os/brain/note", "/api/os/brain/retrieve", "/api/os/brain/capture"):
            assert route in doc


# Desktop changes that had no line in the ledger of the phone app, found on 2026-12-25 (H18.10). Each put
# a new control or a new reading on a page: the eight that the row names, then those of its second list.
LEDGER_WAS_MISSING = (
    "H118", "H162", "H261", "H363", "H451", "H467", "H496", "H502",
    "D41", "H206", "H248", "H253", "H272", "H300", "H369", "H390", "H395", "H415", "H452", "H550", "H583", "H673",
    "H464",  # found by the review of the lines above
)


def test_each_desktop_change_found_without_one_has_its_line_in_the_phone_apps_ledger():
    """The owner froze the phone app on 2026-11-25: a change of the desktop is not ported, it gets a dated line."""
    ledger = (REPO / "mobile/PARITY.md").read_text(encoding="utf-8").splitlines()
    # an entry of its own: the ids stand in its heading, and the same line says that the app is frozen
    named = [re.match(r"\*\*\d{4}-\d\d-\d\d \(([^()]+)\):\*\* \S.*\bmobile: frozen, 2026-11-25\.?$", line) for line in ledger]
    have = {one for entry in named if entry for one in re.split(r"[\s,·/]+", entry[1])}
    assert "H663" in have, "the entries of the ledger are no longer read"
    missing = [one for one in LEDGER_WAS_MISSING if one not in have]
    assert not missing, f"no line with 'mobile: frozen, 2026-11-25' in mobile/PARITY.md for: {missing}"


def _assert_console_registration(source: str, group: str, component: str):
    metadata = (REPO / "frontend/src/console-routes.ts").read_text(encoding="utf-8")
    match = re.search(r"CONSOLE_PANELS\s*=\s*(\[.*?\])\s*as const", metadata, re.S)
    assert match, "console panel metadata is missing"
    panels = json.loads(re.sub(r",\s*\]$", "]", match.group(1)))
    assert any(p["group"] == group and p["component"] == component for p in panels)
    registry = re.search(r"const PANEL_COMPONENTS\s*=\s*\{(.*?)\}", source, re.S)
    assert registry and re.search(rf"\b{re.escape(component)}\b", registry.group(1))
    assert "PANEL_COMPONENTS[selected.component]" in source


def test_media_director_routes_have_a_live_build_surface():
    media_routes = {
        "/api/media/devices",
        "/api/media/devices/{device_id}",
        "/api/media/session",
        "/api/media/present",
        "/api/media/restore/{device_id}",
    }
    assert media_routes.issubset(set(_routes()))
    assert {_classify(path) for path in media_routes} == {"build"}

    source = GAP.read_text(encoding="utf-8")
    _assert_console_registration(source, "Build", "MediaDirectorPanel")
    start = source.index("export function MediaDirectorPanel")
    end = source.index("/* 0.37", start)
    panel = source[start:end]
    for route in (
        "/api/media/devices",
        "/api/media/session",
        "/api/media/present",
        "/api/media/restore/",
    ):
        assert route in panel
    assert "ADMIN · DEVICE REGISTRY" in panel
    assert "<iframe" not in panel.lower()


def test_acquisition_routes_have_a_live_hash_only_build_surface():
    acquisition_routes = {
        "/api/acquisition/status",
        "/api/acquisition/events",
        "/api/acquisition/ledger/export",
        "/api/acquisition/ledger/purge",
        "/api/acquisition/{name}/revoke",
        "/api/acquisition/{name}/rollback",
    }
    assert acquisition_routes.issubset(set(_routes()))
    assert {_classify(path) for path in acquisition_routes} == {"build"}

    source = GAP.read_text(encoding="utf-8")
    _assert_console_registration(source, "Build", "AcquisitionPanel")
    start = source.index("export function AcquisitionPanel")
    end = source.index("/* 0.37", start)
    panel = source[start:end]
    for route in (
        "/api/acquisition/status",
        "/api/acquisition/events",
        "/api/acquisition/ledger/export",
        "/api/acquisition/ledger/purge",
        "/api/acquisition/",
    ):
        assert route in panel
    assert "request_hash" not in panel
    assert "detail_hash" not in panel


def test_operator_routes_have_a_governed_build_caller():
    operator_routes = {
        "/api/browser/check",
        "/api/browser/plan/preview",
        "/api/desktop/preview",
        "/api/desktop/run",
    }
    assert operator_routes.issubset(set(_routes()))
    assert {_classify(path) for path in operator_routes} == {"build"}

    gap_source = GAP.read_text(encoding="utf-8")
    assert re.search(
        r"import\s+\{\s*OperatorPanel\s*\}\s+from\s+['\"]\./operator-panel['\"]", gap_source
    )
    _assert_console_registration(gap_source, "Build", "OperatorPanel")

    operator_source = OPERATOR.read_text(encoding="utf-8")
    for route in operator_routes:
        assert re.search(
            rf"\bapiPost\s*\(\s*['\"]{re.escape(route)}['\"]\s*,",
            operator_source,
        ), f"OperatorPanel must call {route} through apiPost"

    # Only the owner browser projections and session controls may request the admin
    # credential. Preview, ordinary execution intake and desktop remain user paths.
    owner_calls = (
        "apiGet('/api/browser/sessions', { admin: true })",
        "apiGet(`/api/browser/tasks/${browserRunTaskId}`, { admin: true })",
        "apiPost(`/api/browser/sessions/${browserSessionId}/close`, {}, { admin: true })",
        "apiPost(`/api/browser/sessions/${session.id}/handoff`, "
        "{ paused, expected_generation: session.generation }, { admin: true })",
    )
    user_path_source = " ".join(operator_source.split())
    for call in owner_calls:
        assert user_path_source.count(call) == 1, "owner-only browser caller changed"
        user_path_source = user_path_source.replace(call, "", 1)

    forbidden = {
        "direct fetch": r"\bfetch\s*\(",
        "admin option": r"\{\s*admin\s*:\s*true\s*\}",
        "admin token": r"\b(?:getAdminToken|X-Admin-Token|admin_token)\b",
        "caller approval": r"\b(?:approved|caller_approved)\s*:",
        "typecheck bypass": r"@ts-nocheck",
    }
    for label, pattern in forbidden.items():
        source = user_path_source if label == "admin option" else operator_source
        assert not re.search(pattern, source), f"OperatorPanel contains forbidden {label}"


# ── AUDIT: coverage, not classification ───────────────────────────────────────
# The gate above (`test_every_route_has_a_v2_home`) asks whether a path matches a prefix
# in RULES. It never asks whether anything CALLS the route, so
# `_classify("/api/admin/totally-invented-endpoint")` returns 'admin' and the gate goes
# green for an endpoint nobody wrote. The adversarial audit (2026-07-25) named this as one
# of five instances of the same reflex: build a gate, watch it go green, write the green
# into STATUS.md.
#
# What follows is the substance version, and it is a GENERALISATION of the per-feature
# tests further down this file — which already do the right thing, greping the client
# source for each route a panel should call. Nothing was invented here; the good pattern
# was already present and simply had not been applied to everything.
#
# Two rules, and the second is what makes it a ratchet rather than a snapshot:
#   1. a user-facing route with no caller must be in UNCALLED_BACKLOG or MACHINE_FACING;
#   2. every UNCALLED_BACKLOG entry must still be a real, still-uncalled route — so wiring
#      one up FORCES its removal from the list, and the list can only shrink.

# Generated files list every route by construction, so counting them makes this gate
# vacuous: schema.gen.ts alone took the uncalled count from 102 to 3. Found while writing
# this, which is a fair measure of how easy the shape-not-substance mistake is to make.
_GENERATED_CLIENT_FILES = ("schema.gen.ts",)

# Same shape-not-substance trap, one step along: a *test* for a panel names every route the
# panel calls, so a test file alone can satisfy "this route has a client caller" — a route
# would read as wired with no shipping UI behind it. Found the honest way, by red-proofing
# DRA-17: reverting the panel left the gate green because the panel's own test still
# mentioned the routes. Excluding tests was NOT a no-op: two routes
# (/api/missions/{mission_id}/pause, /api/payments/{payment_id}/settle) were being satisfied
# only by their panel tests, and the exclusion is what made that visible. Both have real
# computed-URL callers, so both are declared in COMPUTED_URL_CALLERS below rather than added
# to the punch list — the hole was already in use, not merely reachable.
# KNOWN HOLE, and it has already bitten once. `_has_caller` matches the route text
# anywhere in a client file, so a path written in a COMMENT counts as a caller. During the
# 2026-09-01 sprint a panel documented, in its header, why it REFUSED to wire
# /api/context/compress — and that documentation alone was enough to make the entry look
# called, so delisting it passed this gate while no UI existed. The entry was restored and
# the comment reworded to avoid the literal.
#
# Until the matcher strips comments, the rule for anyone writing a panel is: NEVER spell a
# route path in prose inside a client file unless the panel actually calls it. Put the
# reasoning on the entry here instead, where it cannot be mistaken for a call. That is why
# several entries below carry long justifications that would more naturally live next to
# the code that refused them.

_TEST_FILE_SUFFIXES = (".test.ts", ".test.tsx", ".spec.ts", ".spec.tsx")


def _is_test_client_file(path) -> bool:
    posix = path.as_posix()
    return posix.endswith(_TEST_FILE_SUFFIXES) or "/test/" in posix or "/tests/" in posix

_CLIENT_GLOBS = (
    "frontend/src/**/*.ts", "frontend/src/**/*.tsx",
    "mobile/**/*.ts", "mobile/**/*.tsx",
    # The scripts of HUD v1 (agents/web/templates/index.html, served at /v1) are NOT here: the
    # owner may delete that page (AUD-15), so a route that only it calls has no place in the
    # product people keep. These four are what /admin loads from the same folder.
    "agents/web/static/admin.js", "agents/web/static/components.js",
    "agents/web/static/data.js", "agents/web/static/i18n.js",
    # agents/web/*.html — the four hand-written pages the backend serves directly
    # (brain.html, index.html, mission_control.html, system_map.html). They were missing
    # from this tuple, so their real fetches did not count as callers: brain.html:578
    # fetches /api/brain/summary, which therefore sat on UNCALLED_BACKLOG as "no UI" while
    # a shipping page had been calling it all along. A route the operator can already reach
    # is not a gap, and listing it as one sends the next reader to build a duplicate panel.
    "agents/web/*.html",
    "desktop/**/*.ts", "desktop/**/*.tsx",
    # The ANDREI OS interface the hub serves at /os (its own files; vendor/ is third-party).
    "apps/jarvis-os/public/js/*.js",
)

# Routes with no UI caller BY DESIGN — something other than our own client calls them.
# Each carries its reason, so the next reader can judge whether it still holds instead of
# inheriting a bare list. The audit's own count came down from 86 to 68 precisely because
# entries like these had been miscounted as missing UI.
MACHINE_FACING: dict[str, str] = {
    "/api/help/index.json": "H653: the machine-readable list of documentation pages, for programs",
    "/api/help/llms.txt": "H653: the documentation as plain text, for programs and models",
    "/api/workshop/boards/{board_id}/tasks/{task_id}": (
        "Programmatic board-task clients poll one task by ID. The Workshop uses the batch board feed."),
    "/api/kg/map": "H206: the knowledge graph alone, for scripts; the memory map reads it inside /api/learning/graph (H445)",
    "/autonomy/tasks/{task_id}/sudo-password": (
        "H226: `nerva chat` and `nerva approvals accept` hand over the `sudo` password typed with the yes to one "
        "command; no page asks for that password"),
    "/chat/interrupt": "H224: Ctrl+C in `nerva chat -i` stops the caller's own running /chat turn",
    "/api/acp/sessions":"G11/H542: `nerva acp` opens, loads, forks (POST) and lists (GET) editor conversations (ACP session/new, load, resume, fork, list)",
    "/api/acp/sessions/{session_id}": "G11: `nerva acp` closes an editor session and its MCP servers",
    "/api/acp/sessions/{session_id}/lease": "G11 review: `nerva acp` renews its sessions' lease while the editor is connected",
    "/api/acp/sessions/{session_id}/mode": "H543: `nerva acp` sets the mode (default, read only) the owner chose in the editor",
    "/api/acp/sessions/{session_id}/mcp": (
        "G11 (H545): `nerva acp` registers an editor-supplied MCP server for one session, after "
        "the owner accepted it in the editor"),
    "/api/admin/llm/builtin-models":
        "H031: `nerva model` (agents/cli/model_picker.py) lists and picks a built-in cloud provider's "
        "model; the desktop does the same in the settings rows and the Model Panel",
    "/api/analytics/monitoring": "H047: `nerva monitoring status`; the Usage page reads the same answer inside /api/analytics/insights",
    "/api/admin/traces/kept": "H282: `nerva traces list` (agents/cli/traces_cmd.py); the Usage page downloads the same turns as a file",
    "/api/curator/list-unmanaged": "H027: owner `nerva curator list-unmanaged`; the panel reads the same from usage",
    "/api/security/dependencies/audit": (
        "H022: admin-guarded OSV lookup for `nerva security [audit]`; the host CLI "
        "enumerates its interpreter, extension declarations and pinned MCP commands. "
        "A mobile/browser inventory would describe a different install."
    ),
    "/sessions/find":
        "H438: `nerva sessions list` with a filter (agents/cli/session_list.py); the History page "
        "filters the list it has loaded",
    "/sessions/{session_id}/trajectories":
        "H652: training-data export read by `nerva sessions export ID --sharegpt` and by "
        "trainers/scripts; JSONL for a fine-tune, not a HUD view",
    # /api/status/slots left this list with HUD Phase B: the Work overview's "Running now" reads the
    # slot holders (frontend/src/signals/hooks.ts useSlots), as `nerva status` does.
    "/api/skills/imported/update":
        "H024: `nerva skills update NAME` (agents/cli/skill_sources.py) moves an installed skill to "
        "a newer commit of its source, after the terminal showed what changes",
    "/api/skills/updates":
        "H024: `nerva skills opt-out|opt-in NAME` (agents/cli/skill_sources.py) keeps one skill as it "
        "is, or lets it be updated again",
    "/api/skills/bundles/reload":
        "H026: `nerva skills bundles reload` (agents/cli/nerva.py) re-reads hand-edited bundle "
        "files and reports the changes; the HUD's GET /api/skills/bundles already re-scans a "
        "changed file on every read",
    "/api/kanban/command": "owner host CLI bridge, used by nerva kanban; board UI uses dedicated REST routes",
    "/api/kanban/events": "read page by page by nerva kanban watch and tail; the board page follows the socket of the same address",
    "/api/kanban/projects/command": "owner host CLI bridge, used by nerva project; project inventory uses the dedicated REST route",
    "/api/admin/backup/restore":
        "H010: queued by `nerva backup restore` (agents/cli/nerva.py) as an irreversible-tier "
        "card; the HUD accepts it in the decision inbox like any other approval",
    "/api/admin/ops/update/trust":
        "H624: queued by `nerva update trust` (agents/cli/nerva.py) from a key file on the "
        "owner's machine as an irreversible-tier card; the HUD shows the pinned trust from "
        "GET /api/admin/ops/update and accepts the card in the decision inbox",
    "/api/vlm/composer/status":
        "legacy vision preview read by `nerva chat --image`; the web composer uses "
        "prompt-bound /api/vlm/composer/prepare instead",
    "/v1/capabilities":
        "protocol discovery for external HTTP chat/session clients; packaged HUD/native "
        "clients retain their fixed tested contract, with no discovery control",
    "/api/capabilities/skills/{name}/verify":
        "H354: the owner CLI runs one skill's reality-harness case now (`nerva skills verify`, "
        "agents/cli/nerva.py); the HUD reads the verdict off the capability record "
        "(detail.evidence via /api/capabilities) and does not trigger runs",
    "/sessions/worktree":
        "H474: `nerva chat -w NAME` (agents/cli/nerva.py) starts or goes on in a conversation in a git "
        "worktree; a chat in the app uses /worktree, which does the same for itself",
    "/sessions/continue":
        "explicit owner CLI creation via `nerva sessions continue`; the returned child is "
        "addressed by `nerva chat --session` without changing the HUD default session",
    "/.well-known/agent-card": "agent discovery, fetched by other agents",
    "/.well-known/agent-card.json": "agent discovery in the shape of A2A v1.0, fetched by other agents",
    "/.well-known/oauth-protected-resource": "OAuth resource metadata, fetched by clients",
    "/api/a2a/card": "agent-to-agent discovery",
    "/api/a2a/task": "agent-to-agent task submission",
    "/api/a2a/task/state": "H246: a peer asks what became of its tasks (signed)",
    "/api/a2a/task/cancel": "H121: a peer takes its tasks back (signed)",
    "/api/a2a/task/answer": "H121: another hub tells what became of a task of this one (signed)",
    "/api/room-peers/peer/accept": "H658: a member hub redeems an invitation (signed, pinned key)",
    "/api/room-peers/peer/call": "H658: a member hub's signed call under its NervaRoom grant",
    "/api/room-peers/peer/renew": "H658: a member hub renews its NervaRoom grant",
    "/api/mcp/server/rpc": "MCP transport \u2014 remote MCP clients, not our UI",
    # G12 (H560/H614): the OpenAI-compatible API is for OTHER chat apps (Open WebUI, LibreChat,
    # the openai SDKs) holding an API key; the HUD talks to Nerva through /chat. Keys are issued
    # on the box (python -m agents.core.openai_api keys issue). POST /v1/chat/completions is not
    # listed only because a client file already spells that path for an outbound provider.
    "/v1/models": "OpenAI-compatible API: model list for external chat apps (bearer API key)",
    "/v1/toolsets": "H477: a client program asks which tools a turn of its own gets (docs/OPENAI_COMPATIBLE_API.md)",
    "/v1/skills": "H477: a client program asks which skills a turn of its own is told of",
    # H476: a run is started and followed by the owner's own program. The HUD talks through
    # /chat/stream; the run's conversation is in History and its approvals are in the inbox.
    "/v1/runs": "H476: the owner's programs start and list long agent runs (docs/RUNS_API.md)",
    "/v1/runs/{run_id}": "H476: the owner's programs poll a run",
    "/v1/runs/{run_id}/events": "H476: the owner's programs follow a run as SSE",
    "/v1/runs/{run_id}/stop": "H476: the owner's programs stop a run",
    "/v1/runs/{run_id}/steer": "H476: the owner's programs guide a run",
    "/v1/runs/{run_id}/answer": "H476: the owner's programs answer a question of a run",
    "/v1/runs/{run_id}/approval": "H476: the owner's programs answer an approval of a run; the inbox shows it too",
    "/v1/nous/chat/completions": "H041: replies from the owner's Nous Portal model, for programs on this computer "
                                 "(owner API key)",
    "/v1/nous/models": "H041: the model of the owner's Nous Portal account, for his own programs (bearer API key)",
    "/v1/responses": "OpenAI-compatible API: Responses calls from external chat apps (bearer API key)",
    "/v1/responses/{response_id}": "OpenAI-compatible API: stored-response read/delete by the key that made it",
    "/manifest.webmanifest": "PWA install prompt, fetched by the browser",
    "/v2/manifest.webmanifest": "PWA install prompt, fetched by the browser",
    "/sw-v2.js": "service-worker registration, fetched by the browser",
    "/v2/sw-v2.js": "service-worker registration, fetched by the browser",
    # HA-4i-S2: authoring an extension is a terminal act — you have a descriptor file
    # in front of you. `nerva extensions consent|activate` reads it, validates it and
    # posts the validated document. A HUD form would be typing JSON into a textarea.
    "/api/plugins/extensions/consent": "owner consent to a local descriptor, via `nerva extensions consent`",
    "/api/plugins/extensions/activate": "owner activation of a local descriptor, via `nerva extensions activate`",
    "/api/plugins/extensions/install": "owner submission of a local author folder or pack, via `nerva extensions install|pack install`",
    "/api/plugins/extension-packages/{extension_id}/files": "the files of an installed extension for a pack, via `nerva extensions pack export --files` (H571)",
    "/api/oauth/auth-url": "the address of a new sign-in for a script; the page uses /api/oauth/{service}/connect",
    "/api/oauth/start": "the owner's browser opens it to be marked, then goes on to the provider (H188)",
    "/api/oauth/spotify/check": "H601: `nerva accounts test-spotify` (agents/cli/accounts_cmd.py), run beside the device",
    "/api/oauth/callback": "OAuth redirect target",
    "/api/auth/oidc/callback": "the identity provider sends the owner's browser back here (H159)",
    "/api/oauth/chatgpt/callback": "ChatGPT redirects the owner's browser here after account sign-in",
    "/api/oauth/mcp/callback": "MCP sign-in redirect target: the browser returns here from the server's "
                               "authorization page (G9 / H692)",
    "/api/channels/targets":
        "the configured send destinations, read by `nerva send --list` — the CLI is not "
        "in the client globs above; H018/H480 is a shell primitive, and a HUD composer for "
        "it is not part of that row",
    "/api/channels/send":
        "one outbound message to a configured destination, sent by `nerva send --channel`; "
        "the HUD's own path into a conversation is the governed channel.reply broker",
    "/api/nodes": "node mesh peer registry",
    "/api/nodes/register": "node mesh peer registration",
    "/api/nodes/{node_id}": "node mesh peer",
    "/api/nodes/{node_id}/dispatch": "node mesh dispatch",
    "/api/satellites/{satellite_id}/dispatch":
        "mic satellite submits to the shared inference rail \u2014 the exact twin of "
        "/api/nodes/{node_id}/dispatch above; the HUD does pairing only",
    "/api/sync/peer/mailbox": "H040: hub-to-hub ciphertext-only E2E manifest mailbox",
    "/api/browser/broker/controller/{session_id}/heartbeat": "H086: remote browser controller lease heartbeat (X-Controller-Token)",
    "/api/browser/broker/controller/{session_id}/poll": "H086: remote browser controller command pickup (X-Controller-Token)",
    "/api/browser/broker/controller/{session_id}/commands/{command_id}/start": "H246: an attached browser asks before it carries a step out (X-Controller-Token)",
    "/api/browser/broker/controller/{session_id}/commands/{command_id}/result": "H086: remote browser controller step completion report (X-Controller-Token)",
    "/api/browser/broker/controller/{session_id}/detach": "H086: remote browser controller clean detach (X-Controller-Token)",
    "/api/browser/broker/artifacts/{artifact_id}/upload": "H086: remote browser one-shot HTTPS artifact upload (X-Artifact-Ticket)",
    "/api/browser/broker/artifacts/{artifact_id}/download": "H086: caller/tool one-shot HTTPS binary artifact fetch (X-Artifact-Ticket)",
    "/api/capture/ingest": "passive-capture agent ingest",
    "/api/capture/surfaces": "passive-capture agent",
    "/api/channels/pairing/request": "inbound pairing request from a sender",
    "/api/widget/{token}/message": "embed snippet, running on a third-party page",
    # H535: agents/web/screen.html calls these by addresses relative to itself, so that it works under a base path.
    "/screen": "the page of a TV or a tablet, opened there by its address",
    "/api/media/screen/pair": "the page /screen, on the device: exchanges a pairing code for its key",
    "/api/media/screen/next": "the page /screen, on the device: what it should show",
    "/api/media/screen/status": "the page /screen, on the device: what its player does",
    "/api/media/screen/clip/{ticket}": "the player of the page /screen loads its file here",
    "/api/toolrpc/call": "ToolRPC transport",
    "/api/toolrpc/tools": "ToolRPC transport",
    "/api/memory/tool-spec": "tool schema, consumed by models not humans",
    "/api/memory/search-tool": "agentic-RAG tool path",
    "/readyz": "liveness probe",
    "/favicon.ico": "browser-issued",
    "/v1": "HUD v1 itself, opened by its address; it goes when the owner deletes that page (AUD-15)",
    "/sw.js": "the service worker of HUD v1, registered by that page alone; the current one is /sw-v2.js (AUD-15)",
    "/docs/oauth2-redirect": "FastAPI docs UI",
    "/redoc": "FastAPI docs UI",
    "/v2/{path:path}": "SPA catch-all \u2014 serves the client, is not called by it",
    # The Workspace shell: "/workspace" alone also matches every /api/workspace URL in the
    # client, so these are declared rather than left to that accidental substring match.
    "/workspace": "redirect to the Workspace SPA, navigated to rather than fetched",
    "/workspace/": "Workspace SPA shell, navigated to rather than fetched",
    "/workspace/{path:path}": "Workspace SPA catch-all \u2014 serves the client, is not called by it",
    # "/os" is short enough to match unrelated URLs (/osint) by substring; declared instead.
    "/os": "redirect to the ANDREI OS interface, navigated to rather than fetched",
    "/os/{path:path}": "ANDREI OS shell and its static assets — serves the client, is not called by it",
    "/mission-control": "server-rendered page, navigated to rather than fetched",
    "/map": "server-rendered page, navigated to rather than fetched",
    "/api/status": "alias probe"
}

# Routes that no current page calls because another route already shows the same on one. Each
# names the page as a person finds it, the client file that draws it, and the route that file
# reads instead. test_what_is_shown_elsewhere_is_shown_there re-derives the claim: the file must
# call that route, and an entry goes as soon as a current page calls the route itself.
SHOWN_ELSEWHERE: dict[str, tuple[str, str, str]] = {
    # The old COST card added up the traces still in memory. The ledger behind these two keeps
    # every day: dollars, calls and unpriced calls by agent (USAGE) and by day and model (INSIGHTS).
    "/api/cost": ("Home, Usage and cost: USAGE and INSIGHTS", "frontend/src/panels/usage.tsx", "/api/admin/apm"),
    # The old form previewed a kind and a title typed by hand, with no arguments. The same
    # preview_task() is shown for each real request, with what it will really do.
    "/api/autonomy/preview": ("Home, a request that waits: If you sign, and Preview", "frontend/src/api/decisions.ts",
                              "/api/autonomy/tasks/{task_id}/preview"),
    "/api/mcp/server": ("Connect, MCP servers: Let other programs ask Nerva", "frontend/src/panels/mcp-inbound.tsx",
                        "/api/admin/mcp/inbound"),
    "/learning/stats": ("Work, Learning", "frontend/src/gap.tsx", "/learning"),
    # The keyword scores the old page drew were taken off the current one on purpose
    # (docs/design/hud-next/PHASE_B_PLAN.md §2.4, D11 and D15). What was decided for a turn, its
    # intent, agents and times, is in the list of recent turns.
    "/api/cognition": ("Home, Usage and cost: Recent turns", "frontend/src/panels/recent-turns.tsx", "/api/traces"),
}

# Today's uncalled user-facing routes. A punch-list, not an allowance: seeded from a real
# measurement, and rule 2 above keeps it honest.
UNCALLED_BACKLOG: frozenset[str] = frozenset([
    # STAYS UNWIRED ON PURPOSE (verified 2026-09-01). Its docstring calls it a
    # "/model hot-swap", but models_llm.py:69-77 swaps nothing: it parses the command
    # string and returns `base` (a hardcoded module constant) plus `configured` (an
    # OPENROUTER_API_KEY boolean). OpenRouterBackend is constructed nowhere outside
    # tests, and LLMRouter.backend_type is auto|lm-studio|ollama with no openrouter
    # branch — so that key has no consumer. Every byte a panel could render is the
    # operator's own input echoed back, a constant, or a flag for a backend that never
    # runs. A control here would report a hot-swap that cannot happen.
    # STAYS UNWIRED ON PURPOSE (verified 2026-09-01, mission-canvas lane). Its entire
    # request is `turns: list[dict]` — a transcript produced by a running session, never
    # typed by a person, so a textarea asking the owner to paste JSON turns is a fake
    # surface. No honest read can source it either: /sessions returns checkpoint metadata
    # with no turns, /api/agents/history returns run rollups, and the only route yielding
    # real turns (POST /sessions/resume) REASSIGNS orch.session_id — a destructive side
    # effect disguised as a read. The route also persists nothing: it builds a throwaway
    # ContextCompressor and returns. Production compression is in-process
    # (orchestrator.get_context, orchestrator.py:2241) behind memory.context_compression,
    # which no route exposes — so a button here could not enable, tune or influence it.
    # RESTORED 2026-09-01. This branch moved it to MACHINE_FACING; the adversarial review
    # showed that was wrong on the bucket's own terms. MACHINE_FACING means "something other
    # than our own client calls them", but the producers here are IN-PROCESS python
    # (browser_agent.py:134 and learning/background_review.py:324 call approvals.request(...)
    # directly) — the opposite of an external HTTP caller. Nothing calls this route. The human
    # half IS wired (/api/actions/pending + /decide, panels/tool-cards.tsx), but those are different
    # routes and do not make this one called. Uncalled work, so it belongs on the ratchet.
    "/api/actions/request",
    "/api/context/compress",
    # RESTORED 2026-09-01, same correction as /api/actions/request. Agent-consumed via an
    # IN-PROCESS import (autonomy_coordinator.py:499 `from .desktop_control import plan`),
    # not over HTTP, so MACHINE_FACING was the wrong bucket. This file's own notes further
    # down already said "punch list, not MACHINE_FACING" — the branch moved the two routes
    # its own retained prose says must not move. Deliberately-open UI work: a HUD form over a
    # plan the agent produces is the degenerate-surface trap (BACKLOG DRA-15).
    "/api/desktop/plan",
    # OPEN (2026-12-28): only HUD v1 had a form for it. It turns a JSON schema into a GBNF
    # grammar and hands the text back; no setting, command or page of Nerva takes a grammar, so
    # the text could only be copied into another program. Whether the route goes with HUD v1 or
    # stays for programs is an API decision for the owner (AUD-15).
    "/api/llm/grammar",
    "/api/llm/openrouter",
    # STAYS UNWIRED ON PURPOSE (verified 2026-09-01). It is a legacy ALIAS, not a gap:
    # analytics.py:208-221 and analytics.py:224-235 return the identical `snapshot(orch)`,
    # and /api/capabilities' own docstring says it "extends the legacy metrics surface
    # without removing it". The HUD already renders that snapshot — ReadinessPanel,
    # gap.tsx:838, useApi('/api/capabilities'). A panel here would duplicate a shipped one
    # over a byte-identical payload. Whether to keep the alias or delete the route is an
    # API decision for the owner, not something to paper over with a second panel.
    "/api/metrics/capabilities",
    # RESTORED 2026-09-01 — see /api/desktop/plan. In-process consumer at
    # autonomy_coordinator.py:535 `from .operator_router import plan_payload`.
    "/api/operator/plan",
    # RESTORED 2026-09-01. Moved to MACHINE_FACING on a DESIGN judgment ("a HUD form letting a
    # human hand-type provenance into a tamper-evident intent log is worse than no control",
    # BACKLOG DRA-36) — the same kind of argument kept on THIS list for /api/context/compress
    # and /api/llm/openrouter, and not a claim that anything calls the route. Nothing does.
    "/api/security/audit/action",
    # RESTORED 2026-09-01. The MACHINE_FACING reason given was factually wrong: widget.py:158-166
    # render_snippet inlines colour/title/greeting INTO the emitted snippet, and the snippet's
    # only fetch (widget.py:118) posts to the /message route. Nothing fetches the config read.
    "/api/widget/{token}/config",
    # ADDED 2026-11-24, HUD Phase B cleanup (docs/design/hud-next/PHASE_B_PLAN.md §2.4). Its only
    # caller was the HUD v2 cockpit, which mapped the live cognition frames onto a four-stage
    # "Classify / Route / Gather / Synthesize" trace with stage timings and routed agents the
    # chat stream does not report (honesty defects D11, D15). The Ledger frame retired that
    # trace and the subscription with the classic shell; the working reply now shows only what
    # /chat/stream says, and the Observe › Cognition panel keeps its own six /api/cognition/*
    # reads. Still served (tests/test_cognition_stream_nth1.py), so it is listed rather than
    # deleted: a HUD that wants it again must draw only what a frame actually carries, or the
    # route goes with an API decision. Not machine-facing: nothing else subscribes to it.
    "/api/cognition/stream",
])


# ProjectsMode mounts KanbanView, which calls these transport functions. Its API
# composes paths from `root` and `scopedPath`, so the literal-route matcher above
# cannot discover them. Keep transport expressions and mounted consumers here so
# a removed button/read or changed route cannot silently count as a HUD caller.
KANBAN_HTTP_CONSUMERS: dict[str, tuple[str, str, str]] = {
    "/api/kanban/assignees": ("scopedPath('/assignees', slug)", "fetchAssignees", "KanbanView.tsx"),
    "/api/kanban/attachments/{attachment_id}": ("scopedPath(`/attachments/${id}`, slug)", "downloadAttachment", "drawer.tsx"),
    "/api/kanban/board": ("root + '/board'", "fetchBoard", "KanbanView.tsx"),
    "/api/kanban/boards": ("root + '/boards'", "fetchBoards", "KanbanView.tsx"),
    "/api/kanban/boards/import": ("root + '/boards/import'", "importBoard", "board-switcher.tsx"),
    "/api/kanban/boards/{slug}": ("`${root}/boards/${encodeURIComponent(slug)}`", "updateBoard", "board-switcher.tsx"),
    "/api/kanban/boards/{slug}/export": ("`${root}/boards/${encodeURIComponent(slug)}/export`", "exportBoard", "board-switcher.tsx"),
    "/api/kanban/boards/{slug}/switch": ("`${root}/boards/${encodeURIComponent(slug)}/switch`", "switchBoard", "board-switcher.tsx"),
    "/api/kanban/config": ("root + '/config'", "fetchConfig", "KanbanView.tsx"),
    "/api/kanban/diagnostics": ("root + '/diagnostics'", "fetchDiagnostics", "KanbanView.tsx"),
    "/api/kanban/dispatch": ("scopedPath('/dispatch', slug)", "dispatch", "KanbanView.tsx"),
    "/api/kanban/estimate": ("root + '/estimate'", "estimateDraft", "board.tsx"),
    "/api/kanban/home-channels": ("root + '/home-channels'", "fetchHomeChannels", "drawer.tsx"),
    "/api/kanban/links": ("scopedPath('/links', slug)", "addLink", "drawer.tsx"),
    "/api/kanban/model-options": ("root + '/model-options'", "fetchModelOptions", "KanbanView.tsx"),
    "/api/kanban/orchestration": ("root + '/orchestration'", "fetchOrchestration", "KanbanView.tsx"),
    "/api/kanban/profiles": ("root + '/profiles'", "fetchProfiles", "KanbanView.tsx"),
    "/api/kanban/profiles/{profile_name}": ("`${root}/profiles/${encodeURIComponent(profileName)}`", "updateProfileDescription", "board.tsx"),
    "/api/kanban/profiles/{profile_name}/describe-auto": ("`${root}/profiles/${encodeURIComponent(profileName)}/describe-auto`", "describeProfileAuto", "board.tsx"),
    "/api/kanban/projects": ("root + '/projects'", "fetchProjects", "KanbanView.tsx"),
    "/api/kanban/runs/{run_id}": ("scopedPath(`/runs/${encodeURIComponent(String(runId))}`, slug)", "fetchRun", "drawer.tsx"),
    "/api/kanban/runs/{run_id}/inspect": ("scopedPath(`/runs/${encodeURIComponent(String(runId))}/inspect`, slug)", "inspectRun", "drawer.tsx"),
    "/api/kanban/runs/{run_id}/terminate": ("scopedPath(`/runs/${encodeURIComponent(String(runId))}/terminate`, slug)", "terminateRun", "drawer.tsx"),
    "/api/kanban/stats": ("scopedPath('/stats', slug)", "fetchStats", "KanbanView.tsx"),
    "/api/kanban/tasks": ("scopedPath('/tasks', slug)", "createTask", "board.tsx"),
    "/api/kanban/tasks/bulk": ("scopedPath('/tasks/bulk', slug)", "bulkTasks", "KanbanView.tsx"),
    "/api/kanban/tasks/{task_id}": ("scopedPath(`/tasks/${encodeURIComponent(id)}`, slug)", "fetchTask", "drawer.tsx"),
    "/api/kanban/tasks/{task_id}/attachments": ("scopedPath(`/tasks/${encodeURIComponent(id)}/attachments`, slug)", "uploadAttachment", "drawer.tsx"),
    "/api/kanban/tasks/{task_id}/comments": ("scopedPath(`/tasks/${encodeURIComponent(id)}/comments`, slug)", "addComment", "drawer.tsx"),
    "/api/kanban/tasks/{task_id}/decompose": ("scopedPath(`/tasks/${encodeURIComponent(id)}/decompose`, slug)", "decomposeTask", "drawer.tsx"),
    "/api/kanban/tasks/{task_id}/estimate": ("scopedPath(`/tasks/${encodeURIComponent(id)}/estimate`, slug)", "estimateTask", "drawer.tsx"),
    "/api/kanban/tasks/{task_id}/home-subscribe/{platform}": ("scopedPath(`/tasks/${encodeURIComponent(id)}/home-subscribe/${encodeURIComponent(platform)}`, slug)", "subscribeTaskChannel", "drawer.tsx"),
    "/api/kanban/tasks/{task_id}/log": ("scopedPath(`/tasks/${encodeURIComponent(id)}/log`, slug)", "fetchLog", "drawer.tsx"),
    "/api/kanban/tasks/{task_id}/reassign": ("scopedPath(`/tasks/${encodeURIComponent(id)}/reassign`, slug)", "reassignTask", "drawer.tsx"),
    "/api/kanban/tasks/{task_id}/reclaim": ("scopedPath(`/tasks/${encodeURIComponent(id)}/reclaim`, slug)", "reclaimTask", "drawer.tsx"),
    "/api/kanban/tasks/{task_id}/specify": ("scopedPath(`/tasks/${encodeURIComponent(id)}/specify`, slug)", "specifyTask", "drawer.tsx"),
    "/api/kanban/workers/active": ("scopedPath('/workers/active', slug)", "fetchActiveWorkers", "KanbanView.tsx"),
}


def test_mounted_kanban_composed_callers_are_accounted_for():
    files = _client_files()
    transport = files["frontend/src/panels/kanban/api.ts"]
    host = files["frontend/src/gap.tsx"]
    view = files["frontend/src/panels/kanban/KanbanView.tsx"]
    drawer = files["frontend/src/panels/kanban/drawer.tsx"]
    assert re.search(r"<KanbanView\b", host) and "createKanbanSocket(" in view
    assert "const root = '/api/kanban'" in transport
    assert "openOwnerSocket(root + '/events', '/api/kanban/events/ticket'," in transport
    assert "unlinkPath(" in transport and re.search(r"\bremoveLink\(", drawer)
    assert re.search(r"\bunsubscribeTaskChannel\(", drawer)
    # The review URL is written out in the transport, so the literal matcher sees it.
    assert _has_caller("/api/kanban/tasks/{task_id}/review", transport)
    assert re.search(r"\breviewTask\(", drawer)
    # H471: the buttons of a warning, on the card and in the board's list.
    assert _has_caller("/api/kanban/tasks/{task_id}/diagnostic-action", transport)
    assert re.search(r"\bpressDiagnosticAction\(", drawer) and re.search(r"\bpressDiagnosticAction\(", view)
    routes = set(_snapshot_routes())
    blob = _client_blob()
    for path, (expression, function, consumer) in KANBAN_HTTP_CONSUMERS.items():
        client = files[f"frontend/src/panels/kanban/{consumer}"]
        assert path in routes, f"{path} is no longer a server route"
        assert expression in transport, f"{path} transport expression changed"
        assert re.search(rf"\b{re.escape(function)}\(", client), f"{path} lost its mounted UI call"
        # A URL ends at its delimiter. /board-note/preview cannot call /board, and
        # /tasks/${id}/review cannot call /tasks/{task_id}.
        if path.endswith("}"):
            stem = path[:path.rindex("{")]
            literal = (_has_caller(path, blob) if "{" in stem else
                       re.search(re.escape(stem) + r"""(?:\$\{[^\n}]*\}(?=['"`?#$])|(?=['"`]))""", blob))
        elif "{" in path:
            literal = _has_caller(path, blob)
        else:
            literal = re.search(re.escape(path) + r"""(?=/?['"`?#])""", blob)
        assert not literal, f"{path} became literal; remove computed classification"
        assert path in COMPUTED_URL_CALLERS, f"{path} is absent from computed callers"
        assert path not in UNCALLED_BACKLOG, f"{path} still claims no client caller"


def test_kanban_route_gap_document_matches_the_uncalled_routes():
    remaining = (REPO / "docs/design/HUD_V2_REMAINING.md").read_text(encoding="utf-8")
    section = remaining.split("Kanban client route gaps:", 1)[1].split("\n\nH011 checkpoints", 1)[0]
    documented = set(re.findall(r"^- `(/api/kanban/[^`]+)`$", section, flags=re.MULTILINE))
    uncalled = {path for path in UNCALLED_BACKLOG if path.startswith("/api/kanban/")}
    assert documented == uncalled


def test_mounted_autonomy_kanban_dispatch_caller_is_accounted_for():
    files = _client_files()
    panel = files["frontend/src/panels/autonomy-legacy.tsx"]
    routes = set(_snapshot_routes())
    path = "/api/autonomy/kanban/dispatch"
    assert path in routes
    assert _classify(path) == "autonomy"
    assert "AutonomyControlPanel" in files["frontend/src/gap.tsx"]
    assert '"component": "AutonomyControlPanel"' in files["frontend/src/console-routes.ts"]
    assert "const KANBAN_DISPATCH_PATH = '/api/autonomy/kanban/dispatch'" in panel
    assert "actA(KANBAN_DISPATCH_PATH," in panel
    assert path not in UNCALLED_BACKLOG

# The owner panel composes these exact URLs from BASE and its encoded key helper.
# The dedicated gate verifies both the mounted panel and the actual request expression.
CUSTOM_ENDPOINT_HTTP_CONSUMERS: dict[str, tuple[str, str]] = {
    "/api/admin/llm/custom-endpoints/active": ("apiDeleteBody(BASE + '/active'", "Clear active choice"),
    "/api/admin/llm/custom-endpoints/{key}/activate": ("apiPut(path(item.key) + '/activate'", "Activate"),
    "/api/admin/llm/custom-endpoints/{key}/credential": ("apiPut(path(item.key) + '/credential'", "Set or rotate"),
    "/api/admin/llm/custom-endpoints/{key}/validate": ("apiPost(path(item.key) + '/validate'", "Validate /models"),
}


def test_mounted_custom_endpoint_composed_callers_are_accounted_for():
    files = _client_files()
    panel = files["frontend/src/panels/custom-endpoints.tsx"]
    assert "CustomEndpointsPanel" in files["frontend/src/gap.tsx"]
    assert '"component": "CustomEndpointsPanel"' in files["frontend/src/console-routes.ts"]
    assert "const BASE = '/api/admin/llm/custom-endpoints'" in panel
    assert "`${BASE}/${encodeURIComponent(key)}`" in panel
    routes = set(_snapshot_routes())
    for path, (request, label) in CUSTOM_ENDPOINT_HTTP_CONSUMERS.items():
        assert path in routes and path in COMPUTED_URL_CALLERS
        assert request in panel and label in panel


def test_provider_packages_routes_have_a_live_admin_surface():
    provider_routes = {
        "/api/admin/llm/provider-credentials",
        "/api/admin/llm/provider-selection",
        "/api/llm/provider-packages",
        "/api/llm/provider-packages/signing-key",
        "/api/llm/provider-packages/status",
        "/api/llm/provider-packages/stage",
        "/api/llm/provider-packages/{artifact_id}",
        "/api/llm/provider-packages/{artifact_id}/propose",
        "/api/llm/provider-packages/proposals/{proposal_id}/decision",
        "/api/llm/provider-packages/proposals/{proposal_id}/promote",
        "/api/llm/provider-packages/{provider_id}/revoke",
    }
    routes = set(_routes())
    blob = _client_blob()
    assert provider_routes.issubset(routes)
    assert {_classify(path) for path in provider_routes} == {"admin"}
    assert provider_routes.isdisjoint(UNCALLED_BACKLOG)
    assert all(_has_caller(path, blob) for path in provider_routes)

    files = _client_files()
    gap_source = files["frontend/src/gap.tsx"]
    _assert_console_registration(gap_source, "Admin", "ProviderPackagesPanel")

    panel = files["frontend/src/panels/provider-packages.tsx"]
    expected_expressions = (
        "apiGet<PackageStatus>('/api/llm/provider-packages/status', { admin: true })",
        "apiGet<Inventory>('/api/llm/provider-packages', { admin: true })",
        "apiPost('/api/llm/provider-packages/signing-key', {}, { admin: true })",
        "apiDelete(`/api/llm/provider-packages/${encodeURIComponent(targetArtifact)}`, { admin: true })",
        "apiPost<PackagePreview>('/api/llm/provider-packages/stage', stageBody, { admin: true })",
        "apiGet<PackagePreview>(`/api/llm/provider-packages/${encodeURIComponent(targetArtifact)}`, { admin: true })",
        "apiPost<ProposeResult>(`/api/llm/provider-packages/${encodeURIComponent(targetArtifact)}/propose`, {}, { admin: true })",
        "apiPost<DecisionResult>(`/api/llm/provider-packages/proposals/${encodeURIComponent(targetProposal)}/decision`, decisionBody, { admin: true })",
        "apiPost<PromoteResult>(`/api/llm/provider-packages/proposals/${encodeURIComponent(targetProposal)}/promote`, {}, { admin: true })",
        "apiPost<RevokeResult>(`/api/llm/provider-packages/${encodeURIComponent(targetProvider)}/revoke`, {}, { admin: true })",
        "apiGet<CredentialStatus>(`/api/admin/llm/provider-credentials?provider=${encodeURIComponent(provider)}&package_hash=${encodeURIComponent(hash)}`, { admin: true })",
        "apiPut<CredentialStatus>('/api/admin/llm/provider-credentials', {",
        "apiDeleteBody<CredentialStatus>('/api/admin/llm/provider-credentials', {",
        "apiGet<SelectionStatus>('/api/admin/llm/provider-selection', { admin: true })",
        "apiPut<SelectionStatus>('/api/admin/llm/provider-selection', selectionBody, { admin: true })",
        "apiDeleteBody<{ status: string; revision: number }>('/api/admin/llm/provider-selection', {",
    )
    for expr in expected_expressions:
        assert expr in panel, f"ProviderPackagesPanel missing caller expression: {expr}"
    assert not re.search(r"\bfetch\s*\(", panel)
    assert "@ts-nocheck" not in panel
    assert 'type="password"' in panel and "permanentConsent" in panel


# Routes whose client call is BUILT rather than written: the last segment comes from a
# variable (`'/api/missions/' + id + '/' + action`), so no literal template exists for the
# matcher above to find. Each entry names the client file that builds it, and
# test_computed_url_callers_stay_real RE-DERIVES the claim — the named file must contain
# the route's stem and every static segment — so this cannot become a parking lot. Write
# the URL literally and the entry must be deleted, exactly like the punch list. These are
# NOT unfinished work: putting them on the punch list would record a false statement and
# send a future reader to build controls that already exist.
_THEMES = "/api/preferences/appearance/themes"
THEME_HTTP_CONSUMERS: dict[str, tuple[str, str]] = {
    **{f"{_THEMES}/{action}": ("frontend/src/panels/theme-install.tsx", f"`${{THEMES}}/{action}`")
       for action in ("fetch", "file", "search")},
    f"{_THEMES}/use": ("frontend/src/appearance.ts", "`${THEMES_ENDPOINT}/use`"),
}


COMPUTED_URL_CALLERS: dict[str, str] = {
    # The theme installer composes `${THEMES}/search|fetch|file`, and the appearance store `.../use`.
    **{path: client for path, (client, _built) in THEME_HTTP_CONSUMERS.items()},
    **dict.fromkeys((
        "/api/workspace/workshop-publications/{publication_id}/activate",
        "/api/workspace/workshop-publications/{publication_id}/recipients/{recipient_id}/revoke",
        "/api/workspace/workshop-publications/{publication_id}/revisions",
    ), "frontend/src/workshop-studio/WorkshopPublication.tsx"),
    **dict.fromkeys(CUSTOM_ENDPOINT_HTTP_CONSUMERS, "frontend/src/panels/custom-endpoints.tsx"),
    # HermesRuntimePanel composes `/api/hermes/${action}` from its start/stop controls.
    "/api/hermes/start": "frontend/src/hermes-runtime-panel.tsx",
    "/api/hermes/stop": "frontend/src/hermes-runtime-panel.tsx",
    # Kanban transport composes the shared root and scoped task paths in api.ts.
    # The test above verifies each expression and its mounted UI consumer.
    **dict.fromkeys(KANBAN_HTTP_CONSUMERS, "frontend/src/panels/kanban/api.ts"),
    # H033/H372: the Auth Profiles panel builds `${AUTH_PROFILES_PATH}/${id}` and adds the suffix.
    "/api/llm/auth-profiles/{provider}/keys": "frontend/src/panels/auth-profiles.tsx",
    "/api/llm/auth-profiles/{provider}/keys/{key_id}": "frontend/src/panels/auth-profiles.tsx",
    "/api/llm/auth-profiles/{provider}/reset": "frontend/src/panels/auth-profiles.tsx",
    "/api/llm/auth-profiles/{provider}/strategy": "frontend/src/panels/auth-profiles.tsx",
    # H348: the applied consolidations post to `${SKILL_CONSOLIDATIONS_PATH}/${id}/${what}`.
    "/api/skills/consolidation/{batch_id}/retire": "frontend/src/panels/skill-batches.tsx",
    "/api/skills/consolidation/{batch_id}/undo": "frontend/src/panels/skill-batches.tsx",
    # H346: the skill history panel posts to `${LEDGER_PATH}/${id}/restore`.
    "/api/skills/ledger/{entry_id}/restore": "frontend/src/panels/skill-ledger.tsx",
    # JobsPanel builds the accepted receipt polling URL from JOBS_PATH and both IDs.
    "/api/jobs/{job_id}/requests/{request_id}": "frontend/src/panels/jobs.tsx",
    # AcquisitionPanel: apiPost(`/api/acquisition/${…}/${action}`), action from the buttons
    "/api/acquisition/{name}/revoke": "frontend/src/gap.tsx",
    "/api/acquisition/{name}/rollback": "frontend/src/gap.tsx",
    # HeartbeatPanel: act('/heartbeat/' + encodeURIComponent(id) + '/' + op), op from the buttons
    "/heartbeat/{agent_id}/run": "frontend/src/gap.tsx",
    "/heartbeat/{agent_id}/start": "frontend/src/gap.tsx",
    "/heartbeat/{agent_id}/stop": "frontend/src/gap.tsx",
    # PromptsPanel: `const base = '/api/admin/prompts/' + agent`, then base + suffix
    "/api/admin/prompts/{agent_id}/ab": "frontend/src/gap.tsx",
    "/api/admin/prompts/{agent_id}/commit": "frontend/src/gap.tsx",
    "/api/admin/prompts/{agent_id}/diff": "frontend/src/gap.tsx",
    "/api/admin/prompts/{agent_id}/rollback": "frontend/src/gap.tsx",
    "/api/admin/prompts/{agent_id}/version/{version}": "frontend/src/gap.tsx",
    # MissionsPanel: act('/api/missions/' + m.id + '/' + a), a from actionsFor(status)
    "/api/missions/{mission_id}/cancel": "frontend/src/gap.tsx",
    "/api/missions/{mission_id}/complete": "frontend/src/gap.tsx",
    # `pause` and `settle` below belong to groups already declared here; both were missing
    # and were being covered by their own panel tests instead. Excluding test files from the
    # client corpus (above) is what made that visible.
    "/api/missions/{mission_id}/pause": "frontend/src/gap.tsx",
    "/api/missions/{mission_id}/resume": "frontend/src/gap.tsx",
    "/api/missions/{mission_id}/start": "frontend/src/gap.tsx",
    # decidePayment: '/api/payments/' + id + '/' + action ('approve'|'reject'|'settle')
    "/api/payments/{payment_id}/reject": "frontend/src/api/actions.ts",
    "/api/payments/{payment_id}/settle": "frontend/src/api/actions.ts",
}


def _client_files() -> dict[str, str]:
    """Client sources by repo-relative path — the corpus every coverage check reads."""
    files: dict[str, str] = {}
    for pattern in _CLIENT_GLOBS:
        for path in REPO.glob(pattern):
            text = str(path)
            if "node_modules" in text or "/dist/" in text:
                continue
            if path.name.endswith(_GENERATED_CLIENT_FILES):
                continue
            if _is_test_client_file(path):
                continue
            try:
                files[path.relative_to(REPO).as_posix()] = path.read_text(
                    encoding="utf-8", errors="ignore")
            except OSError:
                continue
    return files


def _client_blob() -> str:
    return "\n".join(_client_files().values())


def _snapshot_routes() -> list[str]:
    """Route paths from the auth snapshot — resolved FastAPI truth rather than a regex
    over decorators. Same ground truth the route-auth matrix uses, which the audit called
    the best gate in the repo."""
    snap = json.loads((REPO / "tests/_snapshots/route_auth.json").read_text(encoding="utf-8"))
    return sorted({key.split(" ", 1)[1] for key in snap})


_PATH_PARAM = re.compile(r"\{[^}]*\}")
# A URL expression is written on one line. The longest interpolation any client actually
# uses is 38 chars (`/autonomy/tasks/${encodeURIComponent(String(taskId))}/decision`), so
# 60 is headroom rather than a tuning knob: every bound from 40 to 200 gives the identical
# verdict on all 394 routes.
_INTERPOLATION = r"[^\n]{0,60}?"


def _route_parts(path: str) -> tuple[str, list[str]]:
    """(stem before the first path parameter, the static chunks that follow it)."""
    chunks = _PATH_PARAM.split(path)
    return chunks[0].rstrip("/"), [c for c in chunks[1:] if c]


def _has_caller(path: str, blob: str) -> bool:
    """Does any client source mention this route?

    Clients build these URLs by interpolation (`/api/nodes/${id}/dispatch`), so the literal
    template never appears. Matching only the stem before the first parameter meant that
    once ANY route under a prefix was called, every parameterized route beneath it passed
    for free — 70 of them, seven with no caller anywhere. So the match must reach the
    route's LAST static segment: the stem, then each remaining chunk in order, on one line.
    """
    stem, tail = _route_parts(path)
    if len(stem) <= 5:
        return path in blob
    if not tail:
        return stem in blob
    pattern = re.escape(stem) + _INTERPOLATION + _INTERPOLATION.join(
        re.escape(chunk) for chunk in tail)
    return re.search(pattern, blob) is not None


def test_every_user_facing_route_has_a_caller_or_is_on_the_punch_list():
    """Coverage, not classification — the substance version of the parity gate."""
    blob = _client_blob()
    assert len(blob) > 100_000, "client sources did not load; this gate would pass vacuously"
    uncalled = [p for p in _snapshot_routes() if not _has_caller(p, blob)]
    unexplained = [p for p in uncalled
                   if p not in MACHINE_FACING and p not in UNCALLED_BACKLOG
                   and p not in COMPUTED_URL_CALLERS and p not in SHOWN_ELSEWHERE]
    assert not unexplained, (
        "these routes have no caller in any client and are not declared:\n  "
        + "\n  ".join(unexplained)
        + "\n\nWire one up, or add it to MACHINE_FACING with a reason (something other "
          "than our UI calls it), or to UNCALLED_BACKLOG if it is genuinely unfinished, "
          "or to COMPUTED_URL_CALLERS naming the client file that builds the URL, or to "
          "SHOWN_ELSEWHERE naming the page that shows the same from another route."
    )


def _scripts_of(html: str) -> set[str]:
    return set(re.findall(r'<script src="/static/([\w.-]+\.js)', html))


#: Libraries, not callers of the hub.
_VENDORED = {"react.production.min.js", "react-dom.production.min.js"}
_OLD_PAGE = _AGENTS / "web" / "templates" / "index.html"


def _old_page() -> str:
    """Everything HUD v1 is made of and /admin is not, without its comments; "" once deleted."""
    if not _OLD_PAGE.is_file():
        return ""
    html = _OLD_PAGE.read_text(encoding="utf-8")
    static = _AGENTS / "web" / "static"
    names = _scripts_of(html) - _scripts_of(WEB.read_text(encoding="utf-8")) - _VENDORED
    assert len(names) > 5, "the scripts of the old page were not found; this gate would pass vacuously"
    return _uncommented("\n".join([html, *((static / name).read_text(encoding="utf-8") for name in sorted(names))]))


def _uncommented(source: str) -> str:
    return re.sub(r"(^|\s)//[^\n]*", r"\1", re.sub(r"/\*.*?\*/", "", source, flags=re.S))


def _calls_exactly(path: str, blob: str) -> bool:
    """Stricter than :func:`_has_caller`: a longer address is not this one, and a last path
    parameter has to be filled in. That is how `/api/cognition` hid behind
    `/api/cognition/status`, and withdrawing a widget behind reading the list of them."""
    chunks = _PATH_PARAM.split(path)
    pattern = re.escape(chunks[0])
    for chunk in chunks[1:]:
        pattern += r"(?:['\"`]\s*\+[^\n]{1,60}?|\$\{[^\n]{1,60}?\})" + (r"['\"`]?" + re.escape(chunk) if chunk else "")
    return re.search(pattern if path.endswith("}") else pattern + r"(?=/?['\"`?#])", blob) is not None


def test_only_the_scripts_that_admin_loads_count_as_callers_from_the_old_folder():
    counted = {name.rsplit("/", 1)[1] for name in _client_files() if name.startswith("agents/web/static/")}
    assert counted == _scripts_of(WEB.read_text(encoding="utf-8")) - _VENDORED
    assert not [name for name in _client_files() if name.startswith("agents/web/templates/")]


def test_every_route_that_only_the_old_page_calls_has_its_place_or_its_reason():
    """What deleting HUD v1 (AUD-15) would take from the owner. Nothing may be on this list
    without a page that shows the same, or a reason."""
    old = _old_page()
    current = _uncommented(_client_blob())
    only_old = [p for p in _snapshot_routes() if _calls_exactly(p, old) and not _calls_exactly(p, current)]
    assert not old or "/api/cost" in only_old, "the old page was not read; this gate would pass vacuously"
    lost = [p for p in only_old if p not in SHOWN_ELSEWHERE and p not in UNCALLED_BACKLOG
            and p not in COMPUTED_URL_CALLERS and p not in MACHINE_FACING]
    assert not lost, "only HUD v1 calls these, and no list says where they are now:\n  " + "\n  ".join(lost)


def test_what_is_shown_elsewhere_is_shown_there():
    files, routes = _client_files(), set(_snapshot_routes())
    current = _uncommented(_client_blob())
    problems = []
    for path, (page, client, shown_by) in SHOWN_ELSEWHERE.items():
        if path not in routes or shown_by not in routes:
            problems.append(f"{path}: it or {shown_by} is no longer a route")
        elif not _calls_exactly(shown_by, _uncommented(files.get(client, ""))):
            problems.append(f"{path}: {client} no longer reads {shown_by}")
        elif _calls_exactly(path, current):
            problems.append(f"{path}: a current page calls it now, delete the entry")
        if len(page) < 12:
            problems.append(f"{path}: name the page as a person finds it")
        if path in UNCALLED_BACKLOG or path in MACHINE_FACING:
            problems.append(f"{path}: it is on two lists")
    # The owner decides about HUD v1 from this table (AUD-15), so it names what these lists name.
    remaining = (REPO / "docs/design/HUD_V2_REMAINING.md").read_text(encoding="utf-8")
    table = remaining.split("## 8. Cutover", 1)[1].split("\n## ", 1)[0]
    problems += [f"{path}: not in the table of HUD_V2_REMAINING.md, §8" for path in (*SHOWN_ELSEWHERE, "/api/llm/grammar", "/sw.js")
                 if f"{path}`" not in table]
    # What the page itself draws and calls no route of its own for is lost with it as well.
    if "WorkflowCanvas" in _old_page() and "WorkflowCanvas" not in table:
        problems.append("WorkflowCanvas: only HUD v1 draws a workflow, and the table does not say so")
    assert not problems, "SHOWN_ELSEWHERE has rotted:\n  " + "\n  ".join(problems)


def test_the_uncalled_backlog_only_shrinks():
    """A punch-list that never shrinks is an allowance with extra steps.

    An entry that is now called, or no longer exists, must be REMOVED — otherwise the list
    quietly converts finished work into permanent permission.
    """
    blob = _client_blob()
    routes = set(_snapshot_routes())
    stale = sorted(p for p in UNCALLED_BACKLOG
                   if p not in routes or _has_caller(p, blob))
    assert not stale, (
        "these are on UNCALLED_BACKLOG but are now called or no longer exist — delete "
        "them from the list:\n  " + "\n  ".join(stale)
    )


def test_computed_url_callers_stay_real():
    """Same ratchet as the punch list. An entry must still be a route, its named client
    must still exist and still mention the stem AND every static segment, and the URL must
    still be built rather than written — the moment it is written literally the matcher
    sees it and the entry has to go.
    """
    blob = _client_blob()
    files = _client_files()
    routes = set(_snapshot_routes())
    problems = []
    for path, client in sorted(COMPUTED_URL_CALLERS.items()):
        source = files.get(client)
        stem, tail = _route_parts(path)
        words = [w for chunk in tail for w in chunk.split("/") if w]
        if path not in routes:
            problems.append(f"{path}: no longer a route")
        elif source is None:
            problems.append(f"{path}: {client} is not in the client corpus")
        elif path in KANBAN_HTTP_CONSUMERS or path in CUSTOM_ENDPOINT_HTTP_CONSUMERS:
            # The dedicated gate checks the composed URL and its mounted caller.
            continue
        elif path in {"/api/hermes/start", "/api/hermes/stop"}:
            action = path.rsplit("/", 1)[1]
            if ("`/api/hermes/${action}`" not in source
                    or f"control('{action}')" not in source
                    or "action: 'start' | 'stop'" not in source
                    or _has_caller(path, blob)):
                problems.append(f"{path}: Hermes panel no longer builds and uses this control URL")
            continue
        elif path in THEME_HTTP_CONSUMERS:
            if (f"'{_THEMES}';" not in source or THEME_HTTP_CONSUMERS[path][1] not in source
                    or _has_caller(path, blob)):
                problems.append(f"{path}: {client} no longer builds and uses this theme URL")
            continue
        elif stem not in source:
            problems.append(f"{path}: {client} never mentions {stem}")
        elif any(not re.search(rf"\b{re.escape(w)}\b", source) for w in words):
            problems.append(f"{path}: {client} never mentions its static segments")
        elif _has_caller(path, blob):
            problems.append(f"{path}: now written literally — delete the entry")
    assert not problems, "COMPUTED_URL_CALLERS has rotted:\n  " + "\n  ".join(problems)


def test_the_curated_memory_routes_are_called_by_their_panel_not_by_a_longer_path():
    """H422 review — ``GET /api/memory`` passed this gate before any client called it:
    a route with no path parameter matches as a substring, and ``/api/memory`` is inside
    ``/api/memory/core``. The Long-Term Memory panel now calls the status, the switch and
    the reset by their own paths; pin that the panel names each one whole, so the next
    time the gate's verdict for them is not the accident again."""
    source = (REPO / "frontend/src/panels/long-term-memory.tsx").read_text(encoding="utf-8")
    saved = (REPO / "frontend/src/panels/saved-facts.tsx").read_text(encoding="utf-8")
    assert "'/api/dashboard/today/entries'" in saved
    assert "<SavedFacts" in (REPO / "frontend/src/modes.tsx").read_text(encoding="utf-8")
    assert "/api/dashboard/today/entries" not in MACHINE_FACING
    for path in ("/api/memory", "/api/memory/switch", "/api/memory/reset"):
        assert re.search(re.escape(f"'{path}'"), source), f"the Long-Term Memory panel does not call {path}"
        assert path not in MACHINE_FACING, f"{path} has a HUD caller; it is not machine-facing"
    # The hole itself, for this route: without that literal the substring rule still says yes.
    blob = _client_blob().replace("'/api/memory'", "'/api/elsewhere'")
    assert "/api/memory/core" in blob and _has_caller("/api/memory", blob)


def test_a_sub_route_cannot_ride_in_on_a_called_prefix():
    """The hole this gate had: matching only the stem before the first path parameter meant
    that once ANY route under a prefix was called, every parameterized route beneath it
    passed for free — 70 of them, seven with no caller anywhere.
    """
    blob = _client_blob()
    assert _has_caller("/api/review/queue", blob)           # the prefix really is wired
    assert not _has_caller("/api/review/{item_id}/a-suffix-nobody-calls", blob)
    assert _has_caller("/api/review/{item_id}/vote", blob)  # a real sub-route still counts


def test_the_classification_gate_cannot_stand_in_for_coverage():
    """Pins the defect itself, so nobody mistakes _classify for a coverage check again."""
    invented = "/api/admin/totally-invented-endpoint"
    assert _classify(invented) != "UNMAPPED", (
        "if this ever returns UNMAPPED, _classify has become a coverage check and this "
        "file's comments need rewriting"
    )
    assert not _has_caller(invented, _client_blob())
