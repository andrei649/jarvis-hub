# Mobile ⇄ Browser parity ledger

**Hooks on commands, messages and reactions (`H080`, mobile: frozen, 2026-11-25).**
Desktop **Connect → Hooks** (`frontend/src/panels/hooks.tsx`) and the line under a message on Comms. Mobile: frozen, 2026-11-25.
**A lane in a git project is made from a base branch and a chat is attached to it (`H196`, mobile: frozen, 2026-11-25).**
Desktop chat page, **Projects** in its side column (`frontend/src/projects/ProjectLanes.tsx`, `GET /api/projects`). Mobile: frozen, 2026-11-25.
**Ctrl K finds sessions, projects and skills in one ranked list (`H189`, mobile: frozen, 2026-11-25).**
Desktop search and command sheet (`frontend/src/nav/entities.ts`, `suggest` on `POST /sessions/resolve`). Mobile: frozen, 2026-11-25.
**Your private things stay out of groups (`H278`, mobile: frozen, 2026-11-25).**
Telegram groups, `nerva inspect --as group-owner` and the Desktop Inspector (`frontend/src/panels/inspector.tsx`). Mobile: frozen, 2026-11-25.
**A reviewed diff is staged, committed, pushed and made a pull request, each step with its undo (`H186`, mobile: frozen, 2026-11-25).**
Desktop Code review (`frontend/src/panels/git-review.tsx`, `POST /api/git/actions`). Mobile: frozen, 2026-11-25.
**A page made by somebody else is reviewed, installed on a card and opened in a sealed frame (`H211`, mobile: frozen, 2026-11-25).**
Desktop UI plugins (`frontend/src/panels/ui-plugins.tsx`, `GET /api/ui-plugins`). Mobile: frozen, 2026-11-25.
**A model provider that arrives as a package is reviewed, keyed and chosen by the owner (`H361`, mobile: frozen, 2026-11-25).**
Desktop Provider packages (`frontend/src/panels/provider-packages.tsx`, `GET /api/llm/provider-packages`) and `nerva provider package`. Mobile: frozen, 2026-11-25.
**Telegram shows that an answer is being worked on, and a message that surely did not arrive is sent again (`H090`, mobile: frozen, 2026-11-25).**
Every channel sends under one rule and answers with one typed result, so `nerva send`, a webhook's push and a job say why a message did not arrive. Mobile: frozen, 2026-11-25.
**Let other programs ask Nerva over MCP (`H651`, mobile: frozen, 2026-11-25).**
Desktop MCP servers (`frontend/src/panels/mcp-inbound.tsx`, `GET /api/admin/mcp/inbound`) and `nerva mcp inbound` open and close the door, choose the agents and make a token for each program. Mobile: frozen, 2026-11-25.
**A Telegram bot is tested and connected without a restart (`H017`, `H101`, mobile: frozen, 2026-11-25).**
Desktop Channels (`frontend/src/panels/channels-config.tsx`, `POST /api/admin/channels/{channel_id}/test|activate`) and `nerva channels setup telegram`, with a proxy of its own. Mobile: frozen, 2026-11-25.
**A board card is finished by a judge, and its updates reach the owner's chat (`H323`, mobile: frozen, 2026-11-25).**
Desktop Projects, `nerva kanban` and `/kanban` in the owner's chat (`GET /api/kanban/home-channels`). Mobile: frozen, 2026-11-25.
**A board card is parked until a date, and a board is paused (`H037`, `H075`, mobile: frozen, 2026-11-25).**
Desktop Projects, `nerva kanban` and `/kanban` in the owner's chat. Mobile: frozen, 2026-11-25.
**A reply that was cut off is marked, with the words that were shown (`H678`, mobile: frozen, 2026-11-25).**
Desktop Chat and Sessions, `nerva chat -i` and editors show it under its question (`interrupted_reply` on the owner's history routes). Mobile: frozen, 2026-11-25.
**Nerva Workspace marks text read from a scan (`show-text-came-from-ocr`, mobile: frozen, 2026-11-25).**
The document list and drawer, every citation, report exports and report emails say "Read from a scan. Check figures against the page." (`frontend/src/workspace/`, `ocr` in `/api/workspace/documents`). Mobile: frozen, 2026-11-25.
**The owner chooses the live readouts of the bottom bar (`H191`, mobile: frozen, 2026-11-25).**
Desktop: **Readouts** in the running foot (`frontend/src/frame/Readouts.tsx`), with the running reply, the context used, the next job and webhooks. Mobile: frozen, 2026-11-25.
**A message is queued, changed and used to steer while another reply runs (`H193`, mobile: frozen, 2026-11-25).**
Desktop Chat (**Hold**, **Edit**, **Steer with this**; `POST /chat/held/{held_id}/edit`), `/queue edit` in Telegram and `nerva chat -i`. Mobile: frozen, 2026-11-25.
**After Stop, new messages wait on the hub until you send them (`H060`, mobile: frozen, 2026-11-25).**
Desktop Chat (`frontend/src/home/talk/HeldOnHub.tsx`, `/chat/held`), `nerva chat -i` and Telegram (`/stop`, `/queue`) show one list; each message is sent once. Mobile: frozen, 2026-11-25.
**Every message of a long conversation is found, read and saved (`H640`, mobile: frozen, 2026-11-25).**
Desktop Sessions preview turns pages (`frontend/src/panels/sessions.tsx`, `from_turn` on `GET /sessions/{session_id}/transcript`), a search result opens at its own message, and `nerva sessions transcript ID --all` writes the whole conversation. Mobile: frozen, 2026-11-25.
**Show only Telegram chats, or hide them (`D45`, mobile: frozen, 2026-11-25).**
The Channel choice in Sessions, `telegram=only|hide` and `delivery_channel` on `GET /sessions/page`, and `nerva sessions history --telegram only|hide`.

**Named channels, a home channel and sent messages kept in their conversation (`H062`, mobile: frozen, 2026-11-25).**
Telegram commands `/sethome` and `/channels`, `nerva send --channel '#name'`, `#name` in a scheduled job's delivery list, `names` in `GET /api/channels/targets`, and the message on the approval cards that send one (Decision Inbox, Docket, CLI, Telegram; a reply too long for one Telegram card is cut there and the card says so). No mobile change.
**Conversation lifecycle commands in every chat (`H064`, 2026-12-23, mobile: frozen, 2026-11-25).**
`/new [title]`, `/topic`, `/undo [N]`, `/retry`, `/branch`, `/open`, `/compress [--preview] [--keep N]`, `/save` and `/insights` act on the current conversation from the desktop chat, the CLI and Telegram, and the answer names the resulting session (`agents/core/session_commands.py`, `docs/SESSION_COMMANDS.md`). Mobile: frozen, 2026-11-25.
**Local, remote and SSH gateways in the desktop settings (`H175`, mobile: frozen, 2026-11-25).**
Desktop Settings → Gateways (`frontend/src/panels/gateways.tsx`, `/api/gateways*`) adds, tests, makes primary and opens other Nerva hubs; the local hub keeps the access keys and passes the window's requests on. Mobile: frozen, 2026-11-25.
**Provider keys checked by the doctor and the Provider Check panel (`H008`, 2026-12-23, mobile: frozen, 2026-11-25).**
`nerva doctor --providers` and Desktop Console → Admin → Provider Check (`frontend/src/panels/provider-check.tsx`, `/api/admin/llm/providers/probe` with `report: true`) show one row per provider key: accepted, refused with what to do, or not checked with the reason. Mobile: frozen, 2026-11-25.
**Tool cards in the Decision Inbox, one answer for every request (`H487` · `H065`, 2026-12-23, mobile: frozen, 2026-11-25).**
Desktop Decision Inbox (`frontend/src/panels/tool-cards.tsx`, `GET /autonomy/approvals`, `POST /api/actions/{id}/decide`) lists the requests that wait as tool cards (an MCP server's question, a client's request) with their arguments, time limit and a reason box, and how the last requests were answered. Arguments are masked; "show it whole" reads one request exactly as stored (`GET /api/actions/pending`) before it can be approved. `/approve` and `/deny` work in the chat of either client. Mobile: frozen, 2026-11-25.
**Facts, trust and retraction in Memory (`H447`, mobile: frozen, 2026-11-25).**
Desktop Memory (`frontend/src/panels/memory-facts.tsx`, `/api/kg/facts/*`, `/api/kg/entities/merge`) lists the facts true now with trust and source, takes the owner's verdicts, corrects or retracts a fact after a review, answers held changes and merges two names. Mobile: frozen, 2026-11-25.
**Keys from a password manager or vault, with provenance and conflicts (`H254`, `H271`, `H494`, 2026-12-23, mobile: frozen, 2026-11-25).**
Desktop Console → Start → Integrations (`frontend/src/panels/secret-sources.tsx`, `GET /api/admin/secret-sources`,
`POST /api/admin/secret-sources/refresh`) lists where each provider and bot key comes from, whether its source
supplies it now, and every other copy. Set up with `nerva secrets` on the hub's machine.

**Start and update another hub from the desktop settings (`H176`, mobile: frozen, 2026-11-25).**
Desktop Settings → Gateways starts a hub over SSH, asks one or all hubs to update, and follows each to its receipt. Mobile: frozen, 2026-11-25.

**Chat replies survive a reload and move between windows (`H140`, `H180`, mobile: frozen, 2026-11-25).**
Desktop Chat (`frontend/src/app.tsx`, `frontend/src/chat-ownership.ts`, `/chat/stream/live`, `/chat/stream/attach`)
continues a running reply after a lost connection or a reload, and lets one browser window at a time write in a
conversation, with a pop-out that can be brought back. Guide: [docs/chat-reconnect.md](../docs/chat-reconnect.md).

**Terminal, editor and one two-way chat connection pick up a dropped reply (`H177`, mobile: frozen, 2026-11-25).**
`nerva chat`, `nerva acp` and the optional two-way connection in desktop Chat continue the same reply after a
dropped connection. Guide: [docs/chat-wire.md](../docs/chat-wire.md).

**Visible Human Browser Takeover Lease & Origin-Bound Password-Blind Credential Vault Fill (`F58` · `HX-18`, `HX-22` / `E03`, 2026-12-07, mobile: frozen, 2026-11-25).**
Desktop Console → Build → Browser Broker (`frontend/src/panels/browser-broker.tsx`, `/api/browser/broker/sessions/{session_id}/{takeover,handback,vault-fill}`) adds visible human takeover leases (`HTTP 409 human_takeover_active` fencing agent dispatches and remote polls until `handback` with optional operator note) and HTTPS exact-origin-matched password-blind `SecretStore`/`SecretBroker` credential filling with zero secret bytes in responses, transcripts, DOM, or logs in English and Romanian. Mobile: frozen, 2026-11-25.

**Multi-Step Quote-Verified Deep Research Report Builder (`F57` · `A04`, 2026-12-07, mobile: frozen, 2026-11-25).**
Desktop Build → Visual Workshop (`frontend/src/workshop-studio/WorkshopDeepResearch.tsx`, `WorkshopPage.tsx`, `/api/research/reports*`) adds multi-step local-first Deep Research sub-query decomposition, deterministic `QuoteGroundingVerifier` verification (`exact_match`, `normalized_match`, `unverified_quote` with character offsets and 1-indexed line spans), private `0o700`/`0o600` local persistence, and one-click Workshop board card export with `SourceRange` citations in English and Romanian. Mobile: frozen, 2026-11-25.

**First-Class Local Git Diff, Inline Code Review & Governed `WriteBack` PR Draft (`F56` · `E04`, 2026-12-07, mobile: frozen, 2026-11-25).**
Desktop Console → Build → Code Review (`/v2/console/code-review`, `frontend/src/panels/code-review.tsx`, `/api/code-review/*`) adds `FileScope`-contained local Git diff inspection (`worktrees.require_plain` + `worktrees.run_git`), persisted review sessions with inline `(file_path, side, line_number, severity, resolved)` comments (`0o700`/`0o600`), and Markdown PR draft compilation with optional `ask`-tier `WriteBack` (`github_pr.create_draft_pr`, `draft=True`) handoff in English and Romanian. Mobile: frozen, 2026-11-25.

**Expanded Deterministic Local SVG Diagrams & Click-Node `"Ask in Chat"` (`F55` · `C05`, 2026-12-07, mobile: frozen, 2026-11-25).**
Desktop Build → Visual Workshop (`frontend/src/workshop-studio/SvgDiagramRenderer.tsx`, `WorkshopPage.tsx`, `composer-workshop-card.tsx`) renders deterministic XSS-safe local SVG layouts for `sequenceDiagram`, `stateDiagram`/`stateDiagram-v2`, `erDiagram`, and `mindmap` alongside `flowchart`/`graph`, and adds an EN/RO Selected Diagram Node inspector surfacing matching `SourceRange` citations with one-click **Ask in Chat / Întreabă în Chat** handoff. Mobile: frozen, 2026-11-25.

**Editable Multi-Step Execution Plans in Visual Workshop Board Tasks (`F54` · `D01`, 2026-12-07, mobile: frozen, 2026-11-25).**
Desktop Build → Visual Workshop (`frontend/src/workshop-studio/WorkshopBoardTasks.tsx`, `/api/workshop/boards/{board_id}/tasks*`) adds `mode: "plan_first"` task creation (`awaiting_plan_approval`), optimistic-CAS plan editing/reordering/step-toggle/steering-notes (`PUT .../plan`), and plan-locked execution (`POST .../execute`) preserving `WP-10` draft-approval gates in English and Romanian. Mobile: frozen, 2026-11-25.

**Complete Kanban TSX localization, Visual Workshop formulas/Mermaid/Calculator Spark `S-004` & Workspace Publications UI (2026-12-06, mobile: frozen, 2026-11-25).**
Desktop Work → Projects (`frontend/src/panels/kanban/`) wires `useKanban()` across all remaining
header, active-workers, diagnostics, board-switcher, toolbar, orchestration, task-creation, and
task-drawer strings across `en`/`ro`/`ja`/`zh`/`zh-hant`; Visual Workshop (`/v2/workshop`) adds
`MIN`/`MAX`/`COUNT`/`COUNTA`/`ROUND` and multi-argument formulas in `worksheet.ts`, `&` multi-node
edges and `BT`/`RL` / top-level `direction` layout in `SvgDiagramRenderer.tsx`, Romanian messages in
`OfficeFileEditor.tsx`, and calculator `Reset values` + result clipboard copy (`S-004` in
`WorkshopCalculator.tsx`); Nerva Workspace (`/workspace/workshop-publications`) adds sidebar
navigation, Workspace UI kit layout, and EN/RO pluralized `workshopPublications.*` messages.
Mobile: frozen, 2026-11-25.

**Kanban Romanian HUD localization, Tauri desktop Windows containment/RO tray & HUD ARIA 1.2/WCAG 2.5.3 completion (2026-12-06, mobile: frozen, 2026-11-25).**
Desktop Work → Projects (`frontend/src/panels/kanban/i18n.ts`, `kanban.css`) adds a complete
Romanian locale bundle (`KANBAN_LOCALES.ro`), live `AppearanceContext` switching, Nerva project/
notification copy across all locales, and Ledger `--n-panel-top` / `--n-field-bg` inset framing;
Tauri desktop (`desktop/src-tauri/`) enforces cross-platform `check_launch_containment` on Windows
checkouts and localizes tray menu items, listening indicator titles/tooltips, and notification
fallback/action copy between English and Romanian; HUD v2 (`frontend/src/`) completes explicit
ARIA 1.2 roles across all `aria-label` containers, `<span aria-hidden="true">` wrapping on symbol
glyph buttons, WCAG 2.5.3 label-in-name alignment, and `12px` floating-chat column alignment.
Mobile: frozen, 2026-11-25.

**Standalone Nerva Galaxy `/api/local-map`, EN/RO Memory Galaxy localization & portable bundle hardening (2026-12-06, mobile: frozen, 2026-11-25).**
Standalone Nerva Galaxy (`apps/jarvis-os/server.py`) serves `GET/POST /api/local-map` and
`/?view=local` alongside private atomic `.config.json` writes, bounded JSON bodies, and
`_NoRedirect` provider calls; `apps/jarvis-os/public/js/local-map.js` renders full English or
Romanian copy from `?lang=en|ro` or read-only HUD appearance preferences without writing to
`localStorage`; `apps/jarvis-os/export_for_windows.py` bundles all required sibling modules over
`VaultFs` link-free containment. Mobile: frozen, 2026-11-25.

**Visual Workshop Mermaid/diff polish & HUD v2 Ledger accessibility alignment (2026-12-06, mobile: frozen, 2026-11-25).**
Desktop Visual Workshop (`/v2/workshop`) adds chained Mermaid edges, `subgraph` containers,
dotted/thick arrows, `<polygon>` diamonds, sanitized `style`/`classDef` node colors,
non-destructive rollback target disclosure (`Restoring v1 creates v3`), keyboard-focusable
side-by-side diffs, and localized Romanian ARIA labels; desktop Ledger aligns `WorkOverview`
register heads via `useHeadRow`, `TrustOverview` `.n-stopsheet` `--n-term-max`, `Home`
`.n-home__more` `--n-register-pad` + localized `Galaxia Nerva`, `JobsPanel` ARIA `region`/`group`
roles, WCAG 2.5.3 `Masthead` EN | RO and floating desktop drag-handle labels, unnamed-compositor
status copy, and localized desktop decision notification titles. Mobile: frozen, 2026-11-25.

**Kanban waiting-task owner join, installation update channel & Workshop meeting-notes preview (2026-12-05, mobile: frozen, 2026-11-25).**
Desktop Work → Projects (`TaskDrawer`) highlights `needs_input` blocked tasks with a
`Decision needed` banner before resuming and records `execution_mode="owner_joined"`
(`Owner joined (<profile>) → <status>`) on `POST /api/kanban/tasks/{task_id}/comments`
when `resume_after_event` unblocks a waiting task; `GET /api/admin/ops/update` exposes
installation-scoped `channel` metadata and `.git`-persisted `last_fetch` status across
named profiles; `POST /api/workshop/transcript/preview` recognizes Markdown/timestamped
speakers, full names, and diacritic-free/cedilla Romanian phrases. Mobile: frozen, 2026-11-25.

**Beyond-Chat Visual Workshop (`/v2/workshop`, 2026-12-01, mobile: frozen, 2026-11-25).**
Desktop HUD Build → Visual Workshop (`/v2/workshop`) adds persistent spatial
boards, Context Lens chips, Style Presets, pure-SVG flowchart and KPI chart
lenses, side-by-side version diffs with rollback, inline margin review comments,
and H011 checkpoint diff previews (`/api/workshop/*`,
`GET /api/admin/backup/checkpoints/{checkpoint_id}/diff`). Native mobile
workbench editing is deferred under the 2026-11-25 mobile freeze.

**Mid-turn turn steering (2026-11-28, mobile: frozen).** Desktop HUD (`InputBar`
**Steer** button), CLI (`nerva chat -i` `/steer`), and owner slash commands
(`/steer`) can deliver mid-turn guidance to an active chat turn via
`POST /chat/steer` without stopping it. Mobile Chat inherits the `/steer` slash
command on the hub; a dedicated mobile composer Steer button is deferred under
the 2026-11-25 mobile freeze.

The desktop command palette returns keyboard focus to its opener when the selected
command leaves focus on the page background. Closing the app cancels a pending
focus change. Mobile: frozen, 2026-11-25.

The Obsidian index status and manual reindex controls are available in the web
Console under Vault, in the OS vault settings, and on mobile under Memory →
Governance & ANDREI OS (`MemoryOwnerPanels.tsx`). Native chat uses the same hub
index; physical-device acceptance remains open.

The **bridge** that keeps the iOS/Android apps (`mobile/`) in sync with the browser HUD.
Both clients talk to the **same** HTTP API (`agents/web.py`), so "feature parity" is mostly a
question of *which hub surfaces the mobile app has caught up to*.

This file is the single source of truth for that gap. Backlog tasks for closing it live under
**`BACKLOG.md` → ORIZONT 18**.

**Chat source on saved facts (2026-11-26, mobile: frozen).** In the desktop HUD,
Remember message can link a curated fact to a verified retained turn. The owner
can see its session, message number and role in Saved Facts. Native mobile has
no equivalent save-and-inspect action.
Desktop owners can also match a phrase from a completed reply to a saved fact and open its original message. This lookup is desktop-only under the mobile freeze.

The desktop Work → Projects demo shows a read-only sample board and project activity.
Mobile: frozen by the 2026-11-25 owner decision.

On desktop, open Console → Start → Integrations to connect a ChatGPT plan,
list the models visible to that account and confirm which one handles cloud chat.
Ledger remembers the selection after reload and shows the model on its reply.
This uses the local hub at `127.0.0.1` and a browser sign-in specifically for
Nerva. Native account setup and plan-model selection are deferred under the
2026-11-25 mobile freeze.

Browser Chat, Cockpit and native Chat can search retained message text via
`POST /sessions/search`. On mobile, **History → Search messages** opens an
owner search. **Review source** reads the exact saved turn. **Continue this
conversation** verifies it again and reopens the session with the typed draft.
In web Chat, Cockpit and native Chat, the owner can also quote a passage in the
current conversation. Native Chat offers **Use passage in next message** after
review. Sending rechecks the saved text and attaches a citation to the question.
A recipient that may use a cloud model requires explicit consent.

Ledger sends the current message to the selected cloud model by default. To include
earlier turns from this conversation, the owner reviews the provider and model and
confirms that send. Mobile uses the same current-message default. Its history
confirmation UI is deferred under the owner's mobile freeze of 2026-11-25.

The browser HUD can download a completed reply as a Word document and individual
tables as Excel workbooks through `POST /api/canvas/export`. The native apps
still need a download or share action for these outputs. In web Chat and
Cockpit, owners can compare selected passages from multiple Word and Excel
files in one message. The native apps still need a document picker and passage review.

**Office editing (2026-11-26, mobile: frozen).** Desktop chat can download a
copy of an attached Word document or Excel workbook with a targeted edit.

Web Chat and Cockpit can create a Kanban triage task from a message and attach
reviewed results from up to eight completed tasks to a single question. Each
passage identifies its source board and task. In the web apps the owner can
reopen each cited task from the saved question. Native Chat still needs task
creation, the result picker and the saved-source viewer. In Chat and Cockpit
the web picker can also create an editable Obsidian note from the selection.
Native Chat still needs this board-to-note action.

Web Chat, Cockpit and native Chat save reviewed replies as Markdown notes in
the connected Obsidian inbox. On mobile, **Open saved note** reads the
current note from the original hub vault. The device can also open its own
Obsidian copy when the same vault is available locally.

## The sync rule (how the bridge works)

> When a browser/HUD change adds or modifies a **user-facing endpoint or capability**, in the
> *same* PR you must:
> 1. **Update this table** — add/flip the row for that surface (browser ✅, mobile state).
> 2. **If mobile lags**, open or update a parity task `H18.x` in `BACKLOG.md` so the work is tracked.
>
> This is also written into `AGENTS.md` ("Bridge browser↔mobil") so every assistant (Claude,
> opencode, Gemini, Antigravity) applies it. Net effect: **browser developments automatically
> become iOS/Android tasks** instead of silently drifting.

Since 2026-11-25 the phone app is frozen ([decision](../docs/decisions/2026-11-25-nerva-finish-line.md)).
A desktop change that puts a new control or a new reading on a page gets one line at the end of this file,
in the same PR: `**date (ID):** what it is. mobile: frozen, 2026-11-25.` Nothing is ported.

Legend — **mobile**: ✅ shipped · 🟡 partial · ⬜ not started · ➖ not applicable on mobile.

### ANDREI OS gaps (2026-11-17, post-merge #1370 review)

| Surface | API | Separate browser `/os/` | Native HUD V2 | Native mobile | Task |
|---|---|---|---|---|---|
| 3D workshop, local model edits, saved versions and professional exports | `POST /api/os/workshop/edit`, `GET/POST /api/os/workshop/projects`, `GET /api/os/workshop/project` | Robot, house and miniature with named vault versions and GLB download. The house exports SVG or a JSX script that creates an editable floor plan in desktop Illustrator. | Artifacts reopens versions, chat reviews their state and task comments can link them | ✅ project list + parameter inspection (`MemoryOwnerPanels.tsx`); 3D scene editor & GLB/Illustrator exports intentionally browser `/os/` only | H18.38 |
| ANDREI OS vault status, graph, note inspection, retrieval and inbox capture | `GET /api/os/status`, `GET /api/os/brain`, `GET /api/os/brain/note`, `GET /api/os/brain/retrieve`, `POST /api/os/brain/capture`, `POST /api/os/brain/chat-note`, `POST /api/os/brain/reindex` | ✅ graph, source links and capture | Console → Memory → Vault (`VaultPanel`) exposes live Obsidian/Second Brain status, manual reindex, direct `/os/` navigation, vault note search, note inspection and inbox capture; the text composer attaches reviewed passages and saves completed replies into the vault inbox (3D graph stays in `/os/`). | ✅ live `/api/os/status` + manual `/api/os/brain/reindex` (`MemoryOwnerPanels.tsx`), plus chat excerpt attach, vault inbox chat-note save and saved-note reopen (3D graph stays in `/os/`). | H18.38 |
| Standalone provider keys, cloud chat consent and local vault paths | Standalone `/api/config`, `/api/status`, `/api/chat` | ✅ standalone Settings; hub hides AI Connections | ➖ standalone-only settings | ➖ standalone-only settings | Intentional standalone-only scope |

Post-Desktop-Finish-Line native mobile closure (2026-11-28): `H18.34`–`H18.38` now ship in `mobile/src/`:
- **H18.34 + H462 (`KanbanBoardCard.tsx` in Tasks):** board selector, column card rollups, active worker PIDs, governed `POST /api/autonomy/kanban/dispatch`, and approval-gated `POST /api/company/goals` intake (`kanbanAndGoals.test.ts`).
- **H18.35 + H18.37 + H18.38 (`MemoryOwnerPanels.tsx` in Memory, `SkillBundlesCard.tsx` in Skills, `AgentRosterCard.tsx` in Status):** curated memory budgets/switch/typed-`"RESET"` reset (`H422`), skill bundle CRUD + approval-gated bundle switch (`H026`), owner agent roster create/rename/typed-id retire/restore (`H202`), today learned entries list/edit/forget (`H046`), and ANDREI OS vault status, reindex, and workshop project inspection (`ownerControls.test.ts`).
- **H18.36 (`turnOutcome.ts`, `conversation.ts`, `MessageBubble.tsx`):** validated `nerva.recall-status.v1` per-provider recall lines rendered under completed native assistant replies and never read aloud by TTS (`recallIndicator.test.ts`).
No physical Android/iOS device or live-Hub runtime proof is claimed by Jest/Vitest; device acceptance remains on `docs/OWNER_TASKS.md`.

SEC-B6 local source candidate (2026-11-03): twelve owner-content reads now require
user credentials: `GET /api/oracle/status`, `GET /agents`, the three
`GET /api/eval/datasets` list/runs/compare routes, `GET /learning/stats`,
`GET /api/local-docs`, `GET /skills/imported`, `GET /api/arena/leaderboard`,
`GET /api/metrics/kernel`, `GET /api/metrics/capabilities`, and
`GET /sandbox/status`. Existing user clients send `X-User-Token`; an authorized
admin credential also satisfies a user read. The v1 HUD's stored-token fetch
helper resolves the actual URL origin and clones request options before adding
the token, so protocol-relative external URLs and reused options cannot carry
its injected token. The standalone admin page uses its existing admin-token
helper for Agents and Oracle status/conflicts GETs.

The successful public `GET /api/security/kill-switch` returns exactly `global`,
`any_halted`, and `halted_count`; full halted scopes/reasons remain on admin
`GET /api/security/kill-switch/details`. Browser and mobile read consumers
distinguish global from scoped halts and leave missing, failed, or contradictory
aggregates unknown rather than reporting operational. The browser global
control still changes only global scope and cannot release individual scoped
halts. Mobile has a read-only Status row, with no native halt control. Focused
local tests and typechecks cover these clients; physical-device, networked-Hub,
and served-browser acceptance are not claimed here.

H456 local candidate (2026-10-10): CLI/web Jobs author per-job reasoning effort
and expanded installed tool groups; scheduled dispatch applies operator and
platform restrictions. Native mobile authoring for these choices remains open.
No native-device validation is claimed. See [job policy](../docs/automations-operations.md#tool-limits-and-reasoning).

H453/H454 local candidate (2026-10-10): scheduled scripts distinguish complete
safe stdout from bounded summaries; CLI/admin API author cross-job `context_from`
alongside own-output continuity. Native mobile source selection, output inspection
and dedicated continuity controls remain open. No mobile adapter or native-device
acceptance is added. See [job context](../docs/automations-operations.md).

H015 local candidate (2026-10-10): shared admin APIs add incident acknowledgement,
named job notes, explicit continuity and history after job removal. Native mobile
administration for these operations remains open; this batch supplies no new
mobile adapter or native-device acceptance. The existing web Jobs diagnostic and
legacy notes controls remain. H049 named log reading is host CLI administration.
See [scheduled-job operations](../docs/automations-operations.md).

H002 local candidate (2026-10-10): JSON chat replies and SSE end events carry an
additive request-owned generation-usage snapshot. Native clients retain their
existing chat rendering; no native spend panel is implemented in this batch.
Atomic `--usage-file` export is intentionally a host CLI capability. It counts
accepted generation attempts and preserves unknown values instead of guessing
costs. See [CLI receipt semantics](../docs/cli-chat-receipts.md). This is not a
native-device acceptance claim.

H441 local candidate (2026-10-10): native clients inherit owner-only access to
imported/derived sessions and suppression from guest session/checklist lists.
The existing exact-ID resume and recap contract is retained. This batch adds
CLI/API selectors and foreign imports, with no browser/native import picker.
Reading Claude Code/Codex source files is intentionally CLI-host administration;
there is no native-device acceptance claim. See
[resume/import guide](../docs/foreign-session-resume.md). H398 completeness/risk
handling and H667 temporary-directory resolution are shared runtime behavior,
with no new native chat field or control.

H329 local update (2026-10-10): the browser Skill Switches panel and terminal
picker show re-enable requests as pending until the approved worker applies
them. Disabled skills stay installed. Shared server enforcement applies to all
channels; corrupt/missing switch state refuses nonessential skills. Native
mobile currently has the read-only skills browser, with no switch editor or
interactive picker; these controls remain desktop/host administration. Existing
approval surfaces consume the same bounded task. H299/H397 stall guidance and
opt-in stops are shared runtime behavior, with no new native screen.

H413/H689 local update (2026-10-10): existing session lists receive the same
instant and background-upgraded titles; automatic naming now uses the dedicated
small local model, and keeps the instant title when it is unavailable. Profiles
share installation identity while retaining separate credentials and stores.
Existing owner node-registration and sender-link endpoints refuse missing
identity with HTTP 503; identity reconciliation/re-pairing remains host
administration, with no new native management screen or device acceptance claim.
See [migration guide](../docs/install-identity.md) and
[batch verification](../docs/plans/2026-10-10-hermes-closure-02.md).

H256 local update (2026-10-10): existing owner consent endpoints now refuse a
damaged settings store before audit or grant/revoke. Their existing error path
is retained; this adds no mobile consent or configuration-repair screen.

House Brain and Camera Intelligence (H30.5/H31.5) were removed 2026-11-25 by owner decision (`docs/decisions/2026-11-25-nerva-finish-line.md`): the native
Home and Cameras tabs, their API clients and the `/api/house/*` and `/api/cameras/*` routes are gone.

H063 gateway reset/index/stall policies are host/channel behavior, with no new
mobile endpoint or lifecycle controls. Mobile HTTP chat keeps its existing
lifecycle. Native configuration and device acceptance are not claimed by the
gateway implementation.

Media integrity (local backend candidate, 2026-10-09): newly cloud-finalized, ComfyUI and local OpenAI PNG `md-*` catalog rows bind their producer digest for shared delivery and export. Both clients inherit a refusal for mismatched bytes on those catalog URLs. Existing blob headers and gallery controls are unchanged; verified/unbound status is export metadata only. New ComfyUI, local OpenAI and cloud standalone generated-image URLs and edit references also verify an expected sidecar digest through the shared server reader; mismatches and invalid bindings use the existing opaque refusal. These built-in producers share the reserved-ID publisher, while cloud task recovery keeps its independent completion hash. Missing sidecars retain legacy availability without digest verification. Legacy/other unsupplied catalog rows retain their own limits. Native wire shapes and UI stay unchanged (H477 partial).

Live changes (H672; mobile: frozen, 2026-11-25): the notices `session_refreshed` and `tools_changed` arrive beside a reply like every other notice; the `applies` sentence of a settings save is shown only by the HUD and the terminal.

Tool profile permissions (local backend candidate, 2026-10-09): both clients inherit a live profile check before each new tool dispatch in the enabled production agent loop. A tool withdrawn since the model saw it is refused before preflight or approval intake. Existing error shapes and client controls are unchanged; an already-running tool is outside this check, and a queued approval is judged again when it runs (H672).

Tool-loop exit diagnostics (H396 local backend candidate, 2026-10-09): the runtime
retains a typed result and a bounded diagnostic for one normal returned tool-loop
invocation. Existing Agent callers still receive the same text. No new field is
sent to browser/native chat; whole-turn attribution and client explanations remain
open and must extend the shared H686 outcome after their semantics are defined.
See [runtime evidence](../docs/project-tool-loop-exit-result-20261009.md).
Returned approved file execution now also carries an additive per-attempt mutation
receipt in its existing task result. It does not add a browser/native chat field
or mutation footer; missing/cancelled results and cross-task attribution remain
open. See [receipt evidence](../docs/project-file-mutation-receipts-20261009.md).

Document extraction limit (H444/H576 local backend candidate, 2026-10-09):
parser-backed file_read refuses observed PDF/DOCX input above 50,000,000 bytes
before parser discovery. Raw byte paging remains available; this is an observed
input-size check, not a parser memory bound. Existing chat/tool result handling
carries the named refusal; no new native presentation is required. See
[document input evidence](../docs/project-document-input-limit-20261009.md).

PDF text coverage (H444/H576 local backend candidate, 2026-10-09): significant
no-text page ranges now appear as bounded metadata in the existing file_read
result, with preceding source quotes and explicit omission counts. Extracted
content and byte pagination are unchanged. Both clients inherit the model-side
warning; there is no new HTTP/SSE field or dedicated native PDF warning card.
See [coverage evidence](../docs/project-pdf-text-coverage-20261009.md).

Session ID validation (local backend candidate, 2026-10-09): both clients inherit
strict full-string session validation on the existing shared server boundaries.
A terminal newline is refused before session or memory work; valid IDs retain
their exact value. Native JavaScript validation already rejects this input.
No wire shape or UI change; device/live-Hub acceptance remains open. See
[backend evidence](../docs/project-session-id-validation-20261009.md).

## Combined local mobile candidate — 2026-10-09

The local integration branch combines session continuity, command discovery, connected memory,
advisory approval opinions, generated images, selected-image review/history, voice orb,
push-to-talk and briefing sources. Full mobile284/native137, TypeScript and Android/iOS
exports pass. Photo selection and dictation retain separate explicit controls; switching
modes revokes stale capture/review callbacks. Physical-device and live-Hub acceptance
remain open, so the partial rows below do not become shipped. Details and source commits:
[combined evidence](docs/mobile-integration-20261009.md).

## Parity matrix

| Surface | API (agents/web.py) | Browser | Mobile | Task |
|---------|---------------------|:-------:|:------:|------|
| Managed Hermes runtime and exact action approvals | Admin `/api/hermes/{status,catalog,start,stop,rpc,ws,approvals}` and approval decision API | ✅ private runtime, sessions, methods, events, approve/deny controls | ➖ intentionally owner desktop administration; no native acceptance claimed | PR #1233 |
| Signed model-provider installation, credentials and selection | Admin package lifecycle plus default-off owner GET/PUT/DELETE `/api/admin/llm/provider-credentials` and `/api/admin/llm/provider-selection`; exact signed binding, revision and credential generation; metadata-only readback | ✅ `ProviderPackagesPanel` in Console → Settings → Provider Packages (stage, inspect, propose, approve/reject, promote, revoke, credential entry/clear, risk acknowledgements, and revisioned model selection; `provider-packages.test.tsx`) | ➖ owner desktop administration; no native install/key/selection controls or device acceptance | H361 partial; local synthetic owner/Kernel/Vault/TLS + HUD panel tests cover source behavior; live provider, Docker, SDK and platform breadth remain open |
| Chat (streaming) | `POST /chat/stream`, `POST /chat` | ✅ | ✅ | H18.1 |
| Current-turn duration (H686 first slice) | optional `outcome.latency_ms` on `/chat` and SSE end; owner `display.status_bar_fields` | ✅ local cockpit and focus-chat readout; normal returned turns only, ephemeral | 🟡 local current-turn readout from validated explicit SSE end; clears on work/context changes and never persists; physical-device/live-Hub acceptance open | H18.33 / H686; [evidence](docs/h1833-turn-duration.md) |

| Selected Ollama image turns and active history | owner GET active-images and POST selected-prepare/selected-chat under /api/vlm/composer | ✅ all active HUD composers, exact model/session review and stale-response fences | 🟡 local candidate: frozen picker snapshots, exact session/agent/model review, explicit send, active-image choices and durable unknown-delivery handling; device/live-Hub acceptance open | H18.31 / H277 |

| Owner quick commands | existing chat slash dispatch and Admin commands.quick_commands JSON | ✅ existing Admin configuration, /help and approval tasks | ✅ typed aliases/fixed commands use the same governed chat path; native live catalog implemented locally, device acceptance open | H078 / H18.26 |

| Session command ID transitions (/new, /reset, /undo) | POST /chat and /chat/stream return session_id; existing POST /sessions/resume | ✅ concrete topic state, old-topic reopening and desktop sync | 🟡 implemented: exact selected ID, scoped restart persistence, governed New/reset and undo refresh; unit/mounted-host verified, device acceptance open | H18.30 |

| Code execution project context and persistence | existing admin settings and sandbox status/reset | ✅ existing Admin settings and sandbox surface | ➖ operator configuration stays on the owner HUD; chat tools use the same governed backend | H595/H660, remote transports remain partial |
| Chat-command catalog (live registry, filtered by chat principal) | `GET /api/commands` | ✅ quickbar menu | 🟡 native Chat modal lists live command, usage, description and owner tier; loading, empty, error and unavailable states, retry, and composer insertion are host-tested. Device/live-Hub acceptance open; Send stays on governed chat path | H18.26 |
| Tools and skills a client program may use | `GET /v1/toolsets`, `GET /v1/skills` | ➖ for programs; the owner's page is Console → Skills → Tools | mobile: frozen, 2026-11-25 | H477 |
| Runs by id for the owner's programs | `POST /v1/runs`, `GET /v1/runs`, `GET /v1/runs/{id}`, `/events`, `/stop`, `/steer`, `/answer`, `/approval` | ➖ for programs; the conversation is in History, the approvals on Decisions | mobile: frozen, 2026-11-25 | H476 |
| Chat/session protocol discovery | `GET /v1/capabilities` | ➖ machine-readable client contract; no HUD control | ➖ available to authenticated clients; current native transport remains fixed to its tested contract, runtime negotiation is not implemented | H477 partial |
| Owner checkpoint operations (H011, partial) | Existing `POST /chat`, `POST /chat/stream`; no new route | Owner inventory, diff, selected/force restore and index maintenance through typed commands and host CLI; signed human task + kernel execution; successful restore rewinds only the current last-user exchange | ⬜ dedicated checkpoint UI and native acceptance; no native implementation claimed | H011 / H18.26; size/retention controls and complete checkpoint-owned payload cleanup remain open; shared blobs retained |
| Chat history persistence | — (client-side) | ✅ | ✅ | H18.2 |
| Agent selection | user `GET /api/agents`, `chat_routing`, chat `agent` parameter | Chat and Cockpit retain the conversation's recipient across reloads in the same tab and show the configured policy. | The native chat picker lists enabled agents, shows the routing policy and saves the choice in device preferences. | H18.3 |
| Compare two agents | owner `POST /api/agents/opinions`, user `POST /api/os/brain/chat-note` and `GET /api/os/brain/note` | Chat and Cockpit show separate answers. Each answer can be reviewed and saved to Obsidian with its question and attribution. | Native Chat compares two agents, keeps the original draft and can save either answer with its source. Open the saved note from its card to see later vault edits. | Chat |
| Owner browser sign-in (H509, partial) | `GET /api/auth/session`, `POST /api/auth/login`, `/logout`, `/logout-all` (admin) | ✅ sign-in screen on a networked origin, CSRF on cookie writes, sign-out / sign-out everywhere | ➖ intentionally browser-only: the native app keeps its header token (no cookie jar to protect) | G13 |
| Runtime Inspector (H227) | Existing admin inspector route | ✅ model/route resolution, unresolved/legacy/withheld states and fixed empty-turn limits | ⬜ dedicated native inspector; intentional owner administration gap | H18.26 / H227 |
| Durable Kanban and approved workers (H075/H581, partial) | Owner `/kanban` and `nerva kanban`, scoped admin `/api/kanban` board/task/file APIs, authenticated board events, signed dispatch, bounded parallel workers, cancellation and separately approved URL attachments. Flags default off. | 🟡 Projects supports board/task CRUD, bulk changes, comments, local attachments, project/profile/orchestration reads, owner dispatch and event refresh. The task editor can assign or reassign a registered hub agent. The board shows active workers and links to their tasks. A prerequisite task shows its children's results. Worker history records attempts and results. Recovery checks the exact native attempt and holds uncertain work for owner review. Raw worker logs, process inspection/termination and advanced profile/orchestration/model/transfer actions remain open. | ⬜ native board/worker controls and attachments | H18.34 / H075 / H581 |
| Markdown rendering | — (client-side) | ✅ | ✅ | H18.4 |
| Status / telemetry | `GET /status` | ✅ | ✅; local refresh-order fix protects model/Trust/brief data and loading/error state from older responses | H18.1; [refresh evidence](docs/native-status-refresh-order.md) |
| Sessions (resume) | `GET /sessions`, `POST /sessions/resume` | ✅ | ✅ | H18.5 |
| Direct reply for one text message | Existing `reasoning` field on `POST /chat/stream` | Select **Direct reply** and send the message | **Send direct reply** submits the current draft with the same preference | H18.5 |
| Models called for a chat reply | `POST /chat`, `POST /chat/stream`, `POST /sessions/resume` | Measured provider and model on the live and reopened reply | Native chat lists the provider and model for completed replies with a server receipt, including after reopening the conversation. | H18.5 |
| Agent tool activity for a chat reply | Chat outcome and saved native assistant turn | Chat and Cockpit show recorded executions for that reply, including after reopening | Native chat shows the same measurement and retains it in the connection-scoped history | H18.5 |
| Voice / TTS | `POST /tts` | ✅ | ✅ | H18.5 |
| Speech-only verifier advisory filtering (H526 checkpoint) | Shared hub TTS normalizer; footer-only replies return 204 | Whole replies and live deltas filter the exact structured advisory; visible text stays intact | Existing native `/tts` path inherits hub normalization; no separate client parser or device-audio claim | H526 final whole-contract acceptance pending |
| Approved speech command configuration | `GET/POST /api/admin/voice/commands` | ✅ Settings → Voice → Command providers; independent named TTS/STT, signed registration, human approval, revisioned clear and STT selection | ⬜ native provider configuration; hub TTS playback remains available | H517 / H613; vendor/plugin breadth remains open |
| Stream timeout / reconnect | — (client-side) | ✅ | ✅ | H18.6 |
| Dashboard (weather/news) | `GET /dashboard` | ✅ | ✅ | H18.14 |
| Tasks board | `GET /tasks` | ✅ | ✅ | H18.13 |
| Ticker | `GET /ticker` | ✅ read for Observe's "services down" note when the observer cannot be read (the scrolling ticker strip and its "ALL NOMINAL" were retired with the HUD v2 shell in Phase B) | ✅ | H18.14 |
| Skills browser | `GET /skills` | ✅ | ✅ | H18.15 |
| Teach, correct and reuse a procedure | Owner `/refine`, `POST /api/skills/procedures`, `GET` and `POST /api/skills/procedures/revision`, pending skill review, and agent-filtered `GET /api/commands?agent=…` | In Chat and Cockpit, teach the replying agent a procedure or use **Skills → Edit steps** to propose a correction or export/import portable JSON with separable revision lineage, source-file references and advisory runtime dependencies. Console shows the original and revised instructions for review. | In Chat → Commands → Skills, pick an approved skill for the current agent. Search by name when several are available. Selecting it keeps the task text in the editor. Teaching, editing steps, portable provenance export/import and reviewing proposed changes are available in the web HUD. Mobile: frozen, 2026-11-25. | The previous steps stay active until the change is applied. The same shortcut then uses the revised steps across chats and hub restarts. |
| Conditional model-facing skill offers (H328) | Shared prompt catalog and `skills_list` gates now recognize native Kanban and supported toolset members | ✅ shared runtime | ✅ same server-side turn policy; no new native control | H328 |
| Resource-pressure warnings (H161) | `GET /api/system/pressure`, `POST /api/system/pressure/dismiss`; unreadable volumes retain their warning until confirmed recovery | ✅ existing ranked banner | ⬜ native banner/dismissal reader remains open | H161 |
| App-timezone schedules (H450) | Existing schedule preview and jobs APIs use the same active application zone; saved zone changes apply to running jobs after restart | ✅ existing Jobs preview/create/edit | ⬜ native job administration remains open; shared backend behavior applies to all callers | H450 |
| Memory / notes | read legs only: `GET /memory`, `GET /api/notes` | ✅ | ✅ | H18.16 |
| Knowledge graph | read legs only: `GET /api/kg/entities`, `GET /api/kg/entities/{name}`, `GET /api/kg/facts/{as-of,history}` | ✅ | ✅ existing native entity list/detail and relation rows | H18.17 |
| Memory neighborhood navigation | user/admin-superset `GET /api/kg/entities`, `GET /api/kg/entities/{name}`, plus KG fact reads | ✅ live search, selectable connections, bounded reads; samples only in explicit Demo | 🟡 local Graph code: connected navigation outside first 50, cancellable ten-second reads, post-body one-MiB verification, 100-row caps, stale-read guards and explicit unavailable states; device/live-Hub acceptance open | DW-1 / H18.28 |
| Action approval queue + rollback story | `GET /autonomy/approvals`, `POST /autonomy/tasks/{id}/decision` | ✅ | ✅ | H18.11 / O26-P3.4 / H27.6 |
| Reusable terminal consent (H487) | Optional public `consent_offer` on `GET /autonomy/tasks`; admin `POST /autonomy/tasks/{id}/consent` with exact revision | Decision Inbox offers session/always/deny for current reviewed terminal categories; ordinary once controls remain | ⬜ native reusable choices and device acceptance; ordinary native decisions remain available | H487 remains partial: Telegram, other producers and broader interactive parity remain open |
| Task mediation evidence status | admin `GET /autonomy/mediation` | ✅ local Autonomy Control candidate: effective mode and verified aggregate counts; invalid/unavailable evidence hides counts | 🟡 local Status card after Trust: strict counters, mode/evidence separation, refresh and connection/read-order fences; device/live-hub acceptance open | [H18.32 evidence](docs/h1832-task-mediation-status.md) / DRA-59 |
| Advisory approval model opinions (H277) | Optional `judge` / `judge_pending` on blocked tasks; `GET /api/llm/roles` configuration | ✅ Decision Inbox opinion, bounded polling and model roles viewer | 🟡 local candidate: advisory opinion and read-only roles view; pending says pull to refresh; no automatic polling; #1233 integration and device/live acceptance open | H18.29 / H277 |
| Opt-in terminal guardian verdicts (H277) | Same blocked-task projection: `judge.advisory=false`, strict `decision`; pending `judge_mode=smart` | ✅ DENY/ESCALATE, guardian identity and one-task owner override; smart approvals leave the inbox | ⬜ distinct guardian verdict/pending labels; existing owner decisions remain usable | H18.29 / H277 |
| Guardian denial feedback and observers (H485) | Bounded next authenticated owner-turn prompt observation; consented server extension events around native guardian request/committed decision | Server chat flow warns after repeated DENYs; observer subscriptions use extension declarations, no dedicated HUD editor | Native settings/labels, observer management and device acceptance remain open; no new mobile client implementation; guardian decisions on file edits — mobile: frozen, 2026-11-25 | H485 |
| Capability registry board | user `GET /api/capabilities`; user `GET /api/metrics/capabilities` has no dedicated client caller | ✅ registry board over `/api/capabilities` | ✅ registry board over `/api/capabilities`; no metrics-route caller | H18.22 / H27.8 |
| Channel inbox + governed replies | `GET /api/channels/inbox*`, `POST /api/channels/inbox/{thread_id}/reply` | ✅ | ✅ | H18.12 |
| Owner maintenance chat (H084, local 2026-11-12) | Shared `/reload-skills` and `/debug` registry | Existing chat; `/debug` returns local host path | No device acceptance; no report-download screen | Private report creation currently unavailable on Windows |
| Skill slash loads and `/commands` discovery (H079) | Existing chat and command registry; owner skill loads share guarded turn context | V24 command catalog adds bounded owner-only quick/skill/bundle entries and partial/truncated notices | V24 command modal accepts legacy catalogs and new shortcut rows, inserts the exact command into the composer, clears on credential/scope changes; device acceptance unrun | Plugin commands and Telegram/Discord skill menus implemented locally; live provider/device acceptance unrun |
| Inbound media byte limit (H070) | Existing settings API, `channels.max_inbound_media_bytes`; live Telegram enforcement | Existing generic admin settings | Existing settings API; no dedicated media-limit control added or device-tested | Default 8 MiB, ceiling 20 MiB |
| Channel opening budget (H083, local V45) | Existing admin settings API, `system.channel_connect_timeout_seconds`; Telegram identity opening, applied at next hub startup | Existing generic admin settings editor; bounded numeric value | No native operator editor added or device-tested; configuration remains on the owner HUD | Local opening deadline tests cover all five transports; worker/SDK cleanup can outlive the budget and live Discord recovery remains unverified |
| Web outbound text gate (H069) | Main HTTP/SSE, clarify/poll labels and selected titles sanitized; original choice indices preserved | Empty SSE final replaces draft; tested App events | Server protection applies; mobile empty-final handling/device acceptance not newly verified | Other provider protocols and attachment bytes remain open |
| Shell reply command (`nerva send --list/--to`) | Same inbox/reply API above; queued task is not a delivery receipt | ✅ existing inbox | ✅ existing inbox; CLI itself is host-only | HA-4i |
| Spoken morning brief (🔊 SPEAK) | `GET /autonomy/brief` + `POST /tts` (native: hub TTS via expo-audio) | ✅ | ✅ | H18.23 |
| Chat rooms (multi-agent) | `GET/POST /api/rooms*` | ✅ | ⬜ | — |
| Arena / review / quality | user `GET /api/arena/leaderboard`; other `/api/arena/*` and `/api/review/*` retain their own guards; `GET /api/quality` (open), admin `POST /api/quality/threshold` | ✅ | ➖ | — |
| Security posture | public `GET /api/security/kill-switch` exact `{global, any_halted, halted_count}`; admin `GET /api/security/kill-switch/details` full `{global, halted}`; `GET /api/security/{governance,loop-breaker}` (open), `GET /api/security/posture` (admin) | ✅ aggregate warnings in Trust/Console; legacy admin details | ✅ read-only aggregate Status, scoped/global/unknown distinct; no device acceptance claimed | H18.18 |
| Health/readiness probes | `GET /healthz`, `GET /readyz` | ✅ | ➖ | — |
| First-run command center (0.19) | `GET /api/onboarding/command-center` | ✅ | ✅ | H18.19 |
| Compare selected Word and Excel passages in one chat message | `POST /api/canvas/office-preview`, `POST /chat/stream` | ✅ Includes paging through long Word documents | ❌ | Native document selection and passage review pending |
| Inspect a Blender project and attach selected inventory text | `POST /api/canvas/blender-preview` | ✅ | ❌ | Native Blender file selection and review pending |
| Request an editable Blender mesh and download a native project | `POST /api/canvas/blender-export` | ✅ Chat and Cockpit | ❌ | Native mesh preview and project download pending |
| Review Godot project source and download a scene or script from a reply | Browser-local file review and download | ✅ Chat and Cockpit | ❌ | Native mobile file selection and Godot downloads pending |
| Artifacts workspace (Canvas) | `GET /api/canvas`, `POST /api/canvas/post`, `POST /api/canvas/{id}/pin`, `DELETE /api/canvas/{id}` | ✅ | ✅ | H18.20 |
| Media Director (O29, default-off) | `GET /api/media/devices`, `POST /api/media/devices`, `DELETE /api/media/devices/{device_id}`, `GET /api/media/session`, `POST /api/media/present`, `POST /api/media/restore/{device_id}` | ✅ | ✅ | H18.21 |
| Local image generation (ComfyUI and configured images API, default-off) | `GET /api/media`, `POST /api/media/generate`, admin-only `GET /api/media/generation-tasks/{task_id}`, user-guarded `GET /api/media/generated/{artifact_id}` | ✅ Console → Build → Images: backend/model selection with per-backend edit/upscale capabilities, exact prompt, existing Inbox approval, one-task state, authenticated PNG preview/download and opt-in gallery; resume by task ID. Typed local API/ComfyUI history errors and proven cloud response failures stay distinct from uncertain outcomes; live service proof pending | 🟡 local candidate: exact-prompt local proposals, scoped task restoration, manual refresh, authenticated PNG preview and saved copy; shared reader distinguishes typed local API/ComfyUI history errors and narrowly proven cloud response failures, with no preview/resubmission; legacy/incomplete/ambiguous results stay uncertain and real-device/live-generator acceptance remains open | H18.27 / HA-4i-image / H517 |
| Cancel a picture, ask again, and how it was made (H598) | admin `POST /api/media/generation-tasks/{task_id}/cancel`, `POST /api/media/generation-tasks/{task_id}/again`, `GET /api/media/generation-tasks/{task_id}/provenance`, `GET /api/media/generated/{artifact_id}/provenance` | ✅ Build → Images and the media gallery | mobile: frozen, 2026-11-25 | H598 |
| Governed Capability Acquisition (H32.6, default-off) | user `GET /api/acquisition/{status,events}`; admin-only revoke, rollback, ledger export/purge | ✅ | ✅ | H32.6 |
| Declared and active extension inspection (local V44/V46/V47) | user `GET /api/plugins/extensions`; offline host `nerva extensions doctor`, online `extensions list` | ✅ Build → Extensions read-only snapshot | ✅ Status → Extensions opt-in snapshot; user-token GET, connection/close fencing; live-device acceptance unverified | HA-4i-S1 |
| Permission ledger (consent grants + revoke) | `GET /api/permissions`, `POST /api/permissions/{grant_id}/revoke` | ✅ | ⬜ | |
| Ambient Watch (H33.6, default-off, redacted) | user `GET /api/ambient/monitors`; admin-only monitor create/update/delete | ✅ | ✅ | H33.6 |
| Self-Improvement dashboard (admin-only diagnostic aggregation) | admin-only `GET /api/self-improvement/status`, `POST /api/self-improvement/enable` | ✅ | ➖ | — |
| Mission Control (H34.1 — swarm cockpit page + read feed) | `GET /mission-control`, `GET /api/swarm/summary` | ✅ | ➖ | — |
| Live System Map (H34.7 — topology + health page + read feed) | `GET /map`, `GET /api/system-map` | ✅ | ✅ | M6 |
| Owner desk presence (H34.2 — away-notify) | user `GET /api/presence/owner`; admin `POST /api/presence/owner` | ✅ | ➖ | — |
| Governed browser policy / plan preview | `POST /api/browser/check`, `POST /api/browser/plan/preview` | ✅ | ➖ | — |
| Windows server-host desktop Operator | `POST /api/desktop/preview`, `POST /api/desktop/run` | ✅ | ➖ | — |
| Host capability probe (what this host can honestly offer the operator, and why not) | `GET /api/host/probe` | ⬜ route shipped, no HUD panel yet | ➖ hub-host capability (the probe describes the hub box, not a phone) | — |
| Voice orb (particle sphere bound to the voice state machine) | — (client-side, native `POST /tts` playback and `POST /api/voice/stt` dictation) | ✅ | 🟡 local renderer + voice candidate | H18.24 — shared 80-vector visual contract retained; native SVG, real TTS events and explicit dictation now drive Chat. Listening uses confirmed native recording and optional measured dBFS; preparation/stopping are distinct from measured activity. STT appends to the draft only. Scope/background/permission cancellation and serialized recorder cleanup implemented; physical-device/live STT acceptance remains open. See [orb](docs/h1824-native-orb.md) and [dictation](docs/native-push-to-talk.md) evidence. |
| Briefing wall (neural field + stat board + hold-to-talk) | — (client-side; health, agents, running tasks, trust, locality, approvals, dashboard, status, voice capabilities, heartbeat status reads) | ✅ (responsive: portrait layout under 820px) | 🟡 local wall candidates | H18.25 — Chat opens a bounded native SVG tier field, source-backed cards/chips/rail and explicit dictation-to-draft. Ten bounded sources include returned decisions, calendar sample, model/voice reports and heartbeat schedules; private task/event/provider details are discarded. Transcript hidden per visit; refresh/background/scope clear evidence. Empty calendar and unknown model residency stay unknown; task/approval counts are bounded feeds and locality excludes unknown routes. Shared 500-vector state contract retained. Device/live-Hub acceptance remains open. See [wall evidence](docs/h1825-briefing-wall.md) and [additional sources](docs/h1825-briefing-sources.md). |
| Auth (user/admin tokens) | `X-User-Token`, `X-Admin-Token` headers | ✅ | ✅ | H18.1 / H18.11 |
| Global emergency stop (pause new autonomous work; hermes v2026.8.27 port) | user `GET /api/ops/estop`; admin `POST /api/ops/estop/engage`, `POST /api/ops/estop/resume` | ✅ | 🟡 read-only card on Status (engaged/reason/engaged_at); engage/resume intentionally owner-HUD-only | — |
| Ambient Capture (opt-in surfaces, each record deletable) | `GET /api/capture`, `GET /api/capture/status`, **`GET /api/capture/export`** (new), `POST /api/capture/clear`, `DELETE /api/capture/{rec_id}` | ✅ | ✅ | T-0.26 — native **Capture** tab (`mobile/src/screens/CaptureScreen.tsx`): inspect every record, forget one, clear the inbox, and take the portable export off the box. **Arming stays off the phone by decision, not by permission** — `POST /api/capture/surfaces` and `POST /api/capture/ingest` are user-guarded and reachable, and are deliberately absent: enabling a surface arms an ambient recorder on a machine you are not sitting at, so a lost or borrowed handset must not be a way to start recording someone else's desk. Deleting is safe in the direction that matters (worst case: losing a record you wanted, never gaining one nobody consented to). The master switch and the per-surface opt-ins are carried through **unflattened** — a surface on with capture off records nothing, and the screen says so in its own words rather than rendering it as "capturing" — and a failed fetch reads as *unknown*, never as "off", which would be the most reassuring possible lie here. |
| Encrypted personal vault | `GET/POST /api/vault`, `GET/DELETE /api/vault/{vault_id}` | ✅ | ⬜ | |
| Memory search + data-space admin | `GET /api/memory/search`; admin `GET/POST /api/memory/spaces`, `POST /api/memory/spaces/{assign,unassign}`, `DELETE /api/memory/spaces/{name}` | ✅ | ⬜ | |
| Memory consolidation (preview existing → plan → dry-run/apply) | `GET /api/memory/consolidate/preview`, `POST /api/memory/consolidate`, `POST /api/memory/consolidate/apply` | ✅ | ⬜ | |
| Curated core memory status, reset and owner switch (H422) | user `GET /api/memory` (ring sizes against the 2200/1375 budgets); admin `POST /api/memory/reset` (typed `RESET`) and `POST /api/memory/switch` | ✅ Long-Term Memory panel: sizes against budgets and typed reset; `nerva memory status\|reset\|off\|on` | ⬜ no native sizes, reset or switch; the shared server applies the switch and budgets to native chat turns | H18.35 / H422 |
| Memory writes the post-turn review holds for the owner, and the write-approval gate (H443) | admin `GET /api/memory/proposals`, `POST /api/memory/proposals/{id}/decide`, `POST /api/memory/approval`; the card also decides through `POST /api/actions/{id}/decide` | ✅ Long-Term Memory panel: held writes with each fact, its ring and why it waits; approve / reject with the hub's own outcome; the gate switch | ⬜ no native list of held writes and no gate switch; the shared server applies the gate to native chat turns | H443 |
| Named skill bundles (H026) | user `GET /api/skills/bundles`, `GET /api/skills/bundles/{name}`; admin `POST /api/skills/bundles`, `POST /api/skills/bundles/reload`, `DELETE /api/skills/bundles/{name}`; on/off through `POST /api/skills/switch` with `bundle`; `/<bundle>` and `/bundle <name>` in chat | ✅ Skill Switches panel lists bundles and switches them as one unit; owner `/<bundle>` loads members into a turn | 🟡 owner `/<bundle>` works through the shared `/chat` path; no native bundle list, editor or switch | H18.35 / H026 |
| Skill provenance, usage counters and the owner's pin (H349) | user `GET /skills` (`usage`: counters, `origin`, `source`, `pinned`, `pinnable`); admin `POST /api/skills/pin` | ✅ Skill Switches panel shows where each skill came from, its counters and its pin, and pins or unpins; `nerva skills pin\|unpin` and `nerva skills list` | ⬜ no native skill list or pin | H18.35 / H349 |
| In-place update of a pinned skill, and opting one out of updates by name (H024) | admin `POST /api/skills/taps/install` with `update`, `expected_commit`, `force`; admin `POST /api/skills/imported/update` (a commit the owner names); admin `POST /api/skills/updates`; user `GET /skills/imported` (`updates_opted_out`) | CLI: `nerva skills update` (with `--commit` for a named one), `opt-out`, `opt-in`; the new version is reviewed in the Pending review panel · no desktop control for the update or the choice yet | ➖ admin action · mobile: frozen, 2026-11-25 | — |
| Skill change record and undo (H346) | admin `GET /api/skills/ledger`, `GET /api/skills/ledger/{id}`, `POST /api/skills/ledger/{id}/restore` | ✅ Skill History panel lists every recorded change to an installed skill, reviews and undoes one; `nerva skills history` and `nerva skills restore` | ⬜ mobile: frozen, 2026-11-25 | H346 |
| Goal entry points (H462) | admin `POST /api/company/goals`; `/goal` (stop, pause, resume, status) and `/subgoal` (remove, clear) in chat | ✅ Company room PROPOSE A GOAL form and add-criterion control | 🟡 owner `/goal` and `/subgoal` work through the shared `/chat` path; no native goal form, attempts or gate source (mobile: frozen, 2026-11-25) | H18.35 / H462, H463, H593 |
| Service status and slot holders (H019) | `GET /status` `service` and `slots` blocks; user `GET /api/status/slots` (holders) | ✅ since Phase B: Work › Overview's "Running now" shows the turn, lane and sub-agent slots in use and the holders' surface and age (no agent: the hub does not report one); also read by `nerva status` | ➖ host CLI administration; no native surface planned | H019 |
| Per-turn memory recall line (H430) | `outcome.recall` on `/chat` and the SSE end event (`nerva.recall-status.v1` per provider, last prefetch only); channel reply footers | ✅ HUD turn outcome shows the recall line; Telegram and other channel replies carry it as a text footer, never in a spoken clip | ⬜ native chat does not render the recall line yet; the server already sends it in the shared payload | H18.36 / H430 |
| Agent roster: create, rename, retire, restore (H202) | admin `GET /api/admin/agents/roster`, `POST /api/admin/agents`, `POST /api/admin/agents/{agent_id}/rename`, `/retire`, `/restore` | ✅ agent dossier dialogs beside the SOUL editor; `nerva agents list\|create\|rename\|retire\|restore` | ⬜ no native roster editor; retired agents drop out of the shared agent list and routing for every client | H18.37 / H202 |
| Learning journey and curated facts (H046) | User GET of `/api/dashboard/today/entries` and its individual entries. The owner picker reads one store at `GET /api/memory/core/facts?store=memory\|user`. Admin POST, PATCH and DELETE cross `kg.write`. Undo uses `POST /api/memory/core/undo`. | ✅ Memory, Chat and Cockpit can save, replace or forget a curated fact and undo a confirmed removal. The TODAY card and `nerva journey` manage learned entries. | Native Chat can save, replace or forget a selected Agent notes or User profile fact and undo its removal. The native Today board remains open. | H18.37 / H046 |
| Skill delete in a batch, with the skill that absorbs it (H330) | admin `POST /api/skills/batch` takes `absorbed_into` on a delete (also with `dry_run`); the answer carries `references` (what moves to that skill, what still names the deleted one); `GET /api/skills/batches` lists them beside each proposed batch's diffs | ✅ Skill Batches panel shows each delete's references beside the diffs | ➖ owner desktop administration of skill batches; no native batch review planned | H330 |
| Usage and billing estimates (H220, local candidate) | admin `GET /api/admin/apm` adds measured local/cloud/unknown rollups; existing chat outcome carries selected current-turn usage and estimated cost | Usage/Billing panel, Command Center link and shared context/usage strip; pending integration acceptance | ⬜ no native aggregate spend/breakdown or new usage-detail renderer; existing shared backend governance applies | H220 |
| Optional repository skills and verified upstream import (H696/H334, local candidate) | user `GET /skills/hermes/catalog`, `GET /skills/imported`; admin `GET /api/skills/optional/catalog`, `POST /api/skills/optional/install`, `POST /skills/import`; pending approval requires the reviewed fingerprint | Skills Import displays tiers and exact catalog selection; generic imports collect immutable commit, entry and reference digests; current install and network decisions permit only quarantine for separate owner review | ➖ owner desktop skill installation; native read-only skill browser remains, no native install control or device acceptance claimed | H696/H334 |
| Curator lifecycle and recovery (H027, local candidate) | admin reads under `/api/curator`; typed preview/request; exact owner action decision applies the reviewed operation | `nerva curator` exposes all seventeen owner operations; the existing approval inbox decides queued cards; Trust → Skill curator (H347, H604, 2026-12-23) previews, approves and undoes a pass, lists the reports (`GET /api/curator/reports`, `/reports/{id}`), and pins, retires, restores and purges. Mobile: frozen, 2026-11-25 | ➖ owner administration; no native curator control or physical-device acceptance claimed | H027 |
| Per-command access tiers and `/whoami` (H058) | admin settings key `commands.user_allowed_commands` (per channel, DM and group; fails closed to `/help` and `/whoami`); `/whoami` in chat; `GET /api/commands` lists only what the caller may run; denials answer `⛔ /<cmd> is admin-only here` and are audited (`slash_command_denied`) | ✅ the Admin settings editor (`PUT /api/admin/settings/commands`) writes the key; the web door and the channel adapters share one gate | ✅ inherited: native chat goes through the shared `/chat` path and the native command list (H18.26) reads the filtered catalog; no native editor for the setting is planned | H058 |
| Persisted LLM egress ledger (H381) | admin `GET /api/admin/network/calls` now serves rows that survive a restart | ✅ Network Monitor panel reads persisted and live rows | ➖ owner desktop administration; no native network monitor planned | H381 |
| Write legs on surfaces mobile already reads (notes, KG, memory decay) | `PUT /api/notes`, `POST /api/notes/rewrite`, `DELETE /api/kg/entities/{name}`, `POST /api/memory/decay/forget` | ✅ | ⬜ | |
| Block-tree note docs (DRA-53 `notes_store`, `NOTE DOCS` HUD panel — owner confirmed keep 2026-09-01) | user `GET/POST /api/notes/docs`, `GET/DELETE /api/notes/docs/{doc_id}`, `POST /api/notes/docs/{doc_id}/blocks` | ✅ | ⬜ | |
| Block-tree note blocks (edit / delete one block in a doc) | user `PATCH /api/notes/blocks/{block_id}`, `DELETE /api/notes/blocks/{block_id}` | ✅ | ⬜ | |
| Local docs index | user `GET /api/local-docs`, `POST /api/local-docs/index` | ✅ | ⬜ | |
| Nightly reflection (status + manual run) | `GET /api/reflection/status`, `POST /api/reflection/run` | ✅ | ⬜ | |
| Security skills browser (ATT&CK tactics → curated techniques, read-only) | `GET /api/security-skills/tactics`, `GET /api/security-skills/techniques` | ✅ | ⬜ | |
| Host dependency audit (H022) | host `nerva security [audit]`; admin `POST /api/security/dependencies/audit` performs governed OSV lookup for that host's submitted package identities | ➖ intentionally host CLI; a browser does not enumerate the host interpreter/MCP install | ➖ intentionally host CLI; no claim to audit the native app's installed dependencies | H022 |
| Prompt-injection scan | `POST /api/security/scan-injection` | ✅ | ⬜ | |
| Authentication audit events (H512) | Admin `GET /api/admin/audit`; typed guard/token lifecycle rows, including MCP RPC auth and successful MCP token signing (`surface=mcp`), browser sign-in and session decisions, Nerva Workspace (`surface=workspace`), WebSocket upgrades (`surface=websocket`), pairing codes, requests over the rate limit, and the doors where a program presents its own secret (tier `service`) | ✅ existing admin audit reader | ⬜ intentionally owner-HUD/CLI only in this local slice; native requests are logged server-side; mobile: frozen, 2026-11-25 | H512 |
| Audit-chain verification (tamper-evidence read) | `GET /api/security/audit/intent`, `GET /api/security/audit/verify` | ✅ | ⬜ | |
| Channel pairing ceremony | admin `GET /api/channels/pairing`, `POST /api/channels/pairing/code`, `POST /api/channels/pairing/decide` | ✅ | ➖ admin ceremony run from the owner HUD (triage 2026-09-01) | — |
| Governed social drafts (draft-before-send) | `GET/POST /api/integrations/social` | ✅ | ⬜ | |
| Mic satellites (pair a device as a mic) | `GET /api/satellites`, `POST /api/satellites/register`, `DELETE /api/satellites/{satellite_id}` | ✅ | ⬜ | |
| Oracle sync and conflicts | user `GET /api/oracle/status`, `GET /api/oracle/conflicts`; admin `POST /api/oracle/sync`, `POST /api/oracle/conflicts/resolve` | ✅ standalone admin GETs carry the entered admin credential; existing POST paths are separate | ⬜ | |
| Packs inventory + verification | `GET /api/packs`, `GET /api/packs/{key}/verify` | ✅ | ⬜ | |
| Market watchlist (owner-saved rows; no quotes, no trading) | `GET/POST /api/market/watchlist/saved`, `DELETE /api/market/watchlist/saved/{symbol}` | ✅ | ⬜ | |
| Onboarding wizard + funnel steps | `GET /api/onboarding/wizard`, `POST /api/onboarding/funnel` | ✅ | ⬜ | |
| Model setup — hardware tier → governed Ollama pull | `GET /api/onboarding/model-plan`, `POST /api/onboarding/model-pull` | ✅ | ⬜ | |
| Feedback · NPS (submit + admin summary) | `POST /api/feedback`; admin `GET /api/feedback/summary` | ✅ | ⬜ | |
| Kernel + north-star metric boards | user `GET /api/metrics/kernel`; `GET /api/metrics/north-star` (open) | ✅ | ⬜ | |
| Reasoning traces list | `GET /api/traces` | ✅ | ⬜ | |
| Cognition read + live scoring stream | `GET /api/cognition`, `GET /api/cognition/stream` (SSE) | ➖ retired from HUD v2 in Phase B (2026-11-24): the cockpit trace drew stages, timings and routed agents the chat stream does not report; the v1 page still reads `GET /api/cognition`, the stream is served and uncalled (parity gate punch list), and Observe › Cognition reads the six `/api/cognition/*` status reads | ➖ not planned: the trace it fed was retired | |
| Workflows (list / run / step-generate) | `GET /api/workflows`, `POST /api/workflows/run`, `POST /api/workflows/step/generate`; admin `DELETE /api/workflows/{pipeline_id}` | ✅ | ⬜ | |
| Sandboxed code execution | user `GET /sandbox/status`, `POST /sandbox/execute`, `GET /sandbox/kernels`, `POST /sandbox/kernels/reset` | ✅ | ➖ hub-host capability (runs on the hub box, not a phone surface; triage 2026-09-01, unchanged by K3 controls and H660 detached Docker/session stream spills — a resident interpreter is a property of the hub, and the reset button belongs where the code is written) | — |
| Agent templates (instantiate a config) | `GET /api/agent-templates` (open), `POST /api/agent-templates/instantiate` | ✅ | ⬜ | |
| Publish readiness (creative checklist + package) | `POST /api/creative/publish/checklist`, `POST /api/creative/publish/package` | ✅ | ⬜ | |
| Missions board (long-horizon governed workspaces) | `GET /api/missions`, `POST /api/missions/{mission_id}/{start,pause,resume,complete,cancel}` | ✅ | ⬜ | |
| Today board (daily digest) | `GET /api/dashboard/today` | ✅ | ⬜ | |
| Day report (redacted, shareable) | `GET /api/report/today`, `POST /api/report/today/export` | ✅ | ⬜ | |
| Proof-of-Action receipt | `GET /api/report/receipt/{audit_id}` | ✅ | ⬜ | |
| Natural-language schedule parser | `POST /api/schedule/parse` | ✅ | ⬜ | |
| Bench-agent learning + promotion | user `GET /learning`, `GET /learning/stats`; admin `POST /learning/promote`, `POST /api/learning/propose` | ✅ | ⬜ | |
| Heartbeats (per-agent run/start/stop) | `GET /heartbeat/status` (open); admin `POST /heartbeat/{agent_id}/{run,start,stop}` | ✅ | ➖ admin ceremony run from the owner HUD (triage 2026-09-01) | — |
| Transcript → tasks ingest | `POST /api/transcripts/ingest` | ✅ | ⬜ | |
| Escalation (ask-tier fan-out) | `GET /api/autonomy/escalation/targets` (open); admin `POST /api/autonomy/escalate` | ✅ | ➖ admin ceremony run from the owner HUD; the phone is the escalation *target*, not the fan-out control (triage 2026-09-01) | — |
| Agent dossier (soul + run history) | `GET /api/agents/{agent_id}/soul`, `GET /api/agents/{agent_id}/history` | ✅ | ⬜ | |
| Sub-agent steer + stop (H20.6) | `POST /api/subagents/{spawn_id}/steer`, `POST /api/subagents/{spawn_id}/stop` | ✅ Console → Sub-agents refreshes the list while a submitted batch is running. Each running task has its own steer and stop controls. Completed tasks expose their saved results. | ⬜ Mobile frozen, 2026-11-25 | |
| Sub-agent spawn pause (H400) | admin `POST /api/subagents/pause`, `POST /api/subagents/resume`; `gate` on user `GET /api/subagents` | ✅ Console SUB-AGENTS panel (pause / resume, emergency-stop and kill-switch state) | ➖ admin ceremony run from the owner HUD | — |
| Local models + cloud auth profiles + VLM status | user `GET /api/vlm/status`; admin `POST /api/llm/{load,unload}`, `GET /api/llm/auth-profiles`, `GET /api/models/info`, `GET /api/models/local`, `POST /api/models/local/switch` | ✅ | ➖ hub-host capability (model lifecycle lives on the hub's GPU box; triage 2026-09-01) | — |
| System profile (read-only; selected via `JARVIS_SYSTEM_PROFILE`) | `GET /api/system/profiles` | ✅ | ⬜ | |
| Sentence-streamed TTS | `POST /tts/stream` | ✅ | ⬜ | |
| Eval datasets (run / compare / history) | user `GET /api/eval/datasets`, `GET /api/eval/datasets/{name}/{runs,compare}`, `POST /api/eval/datasets/run` | ✅ | ➖ | — |
| Bench stats | `GET /bench/stats` (open) | ✅ | ➖ | — |
| Remote room members (H658) | admin `GET /api/room-peers`, `POST /api/room-peers/invitations` (an approval card), `POST /api/room-peers/invitations/{invite_id}/bundle`, `POST /api/room-peers/members/{membership_id}/policy`, `DELETE /api/room-peers/members/{membership_id}`, `POST /api/room-peers/links`, `POST /api/room-peers/links/{link_id}/{call,renew}`, `DELETE /api/room-peers/links/{link_id}`; hub-to-hub `POST /api/room-peers/peer/{accept,call,renew}` (signed, pinned keys, NervaRoom grant) | ✅ Console REMOTE MEMBERS panel; `nerva rooms` | ➖ hub-to-hub capability administered on the hub; the phone decides the invitation and remote-call cards through the Approvals tab | — |
| File browser over approved folders (G21 · H142) | admin `GET /api/files/{roots,list,read,download}`, `PUT /api/files/upload`, `POST /api/files/{mkdir,rename,delete}` (rename/delete queue an irreversible-tier approval card) | ✅ Console FILES panel | ➖ hub-host capability (the owner's disk on the hub box); the phone decides the rename/delete cards through the Approvals tab | — |
| Owner event hooks (G17 · H163/H514/H021/H408) | admin `GET /api/hooks`, `POST /api/hooks`, `POST /api/hooks/{id}/{disable,enable,test}`, `DELETE /api/hooks/{id}` (defining or re-enabling queues an irreversible-tier approval card) | ✅ Console HOOKS panel | ➖ hub-host capability (programs on the hub box); the phone decides the `hooks.define` cards through the Approvals tab | — |
| Channel settings (G21 · H151) | admin `GET /api/admin/channels/config`, `PUT /api/admin/channels/{channel_id}/config`, `PUT /api/admin/channels/{channel_id}/secret`, `DELETE /api/admin/channels/{channel_id}/secret/{name}`, `POST /api/admin/channels/{channel_id}/activate`, `POST /api/admin/channels/{channel_id}/deactivate` (H151 switch) | ✅ Console CHANNELS panel, with the senders of the channel (H201) | ➖ admin ceremony run from the owner HUD (channel tokens are typed on the hub host); mobile: frozen, 2026-11-25 | — |
| Restart and update check (G21 · H160/H173) | admin `GET /api/admin/ops/update`, `POST /api/admin/ops/update/fetch`, `GET /api/admin/ops/actions/{action_id}`, `GET /api/admin/ops/actions/stream` (live log), `POST /api/admin/ops/restart` | ✅ Console RESTART / UPDATE panel, live log on the Projects page | ➖ hub-host capability (restarting and checking the hub's own checkout belong to the owner HUD); mobile: frozen, 2026-11-25 | — |
| Trusted update, verified restart and rollback (H624) | admin `GET /api/admin/ops/update/plan`, `GET /api/admin/ops/update/receipts`, `POST /api/admin/ops/update/apply`, `POST /api/admin/ops/update/rollback`, `POST /api/admin/ops/update/trust` | ✅ Console RESTART / UPDATE panel (plan, receipt history disclosure, request update, request rollback; trust via `nerva update trust`; the step an update was cut off at, H695) | ➖ hub-host capability (the cards are accepted in the decision inbox like any other) · mobile: frozen, 2026-11-25 | — |
| Update channel and how an update ended (H173) | admin `POST /api/admin/ops/update/channel`, `follows` in `GET /api/admin/ops/update` | ✅ Console RESTART / UPDATE panel; the live log says which version runs and offers to reload | ➖ hub-host capability; mobile: frozen, 2026-11-25 | — |
| Tool loop trail (live bounded tool-event ring) | admin `GET /api/admin/tool-events` | ✅ Console LOGS panel (`Tool loop trail` lazy disclosure with counts and filter) | ➖ admin diagnostic surface on the owner HUD · mobile: frozen, 2026-11-25 | — |
| Nerva Workspace (B2B pilot app: company accounts, departments, documents, assistant, reports, approvals, admin console) | GET /workspace, GET /workspace/{path:path} (the app shell); /api/workspace/* behind the workspace's own session cookie (tiers ws_user/ws_admin), all 404 unless NERVA_WORKSPACE=1 | ✅ separate web app at /workspace. A report fits a 320 px viewport and wide tables scroll within the report. | ➖ Nerva Workspace: web only, no native surface (intentional) — company employees use the responsive web app; Workspace audit filter actions wrap at 320 px. Mobile: frozen, 2026-11-25. | — |

> **H34.1 ➖ (intentional):** Mission Control is a desktop-operator cockpit (large canvas map,
> dev-swarm lock files that only exist on the owner's dev machine). Its steering primitives
> already have native parity through the Approvals tab (H18.11/O26-P3.4) and the read surfaces
> it aggregates are individually available; a phone-sized cockpit is not planned.

> **H34.2 ➖ (intentional):** the `/api/presence/owner` write is a signal *from* the owner's
> desktop host daemon (Windows idle/lock or the Tauri overlay), not a phone control; the phone is
> the away-notify *target* (it receives the escalated cards over Telegram), so no native
> presence UI is needed. The state is already visible in the Mission Control feed.

> **Eval datasets / bench stats ➖ (intentional):** these inherit the decision this file already
> records — the foot of the matrix marks eval/benchmark dashboards as intentionally desktop-only,
> and the `Arena / review / quality` row is already ➖ on exactly that basis. They are developer
> regression tooling read while changing the hub, not owner surfaces.

> **Triage (owner, 2026-09-01):** exactly five of the ⬜ rows above are marked ➖ desktop-only, each
> with its one-line reason in the Mobile cell — Sandboxed code execution and Local models + cloud auth
> profiles + VLM status (hub-host capabilities), Heartbeats, Channel pairing ceremony and Escalation
> (admin ceremonies run from the owner HUD). The remaining 33 ⬜ rows at triage time (plus the two
> block-tree notes rows added the same day under DRA-18/DRA-53) stay tracked-but-unscheduled with
> empty Task cells: none is ported — no native screen, no client call, no partial — and an `H18.x`
> id is assigned only when a design partner asks for that surface on the phone.

> **H18.20 ✅ (delivered):** native artifact workspace parity — the Memory tab gains an
> Artifacts view (browse Canvas artifacts with safe typed rendering, remote images behind an
> explicit consent tap, pin/unpin/delete), and Chat gains the explicit save-response control
> (real responding agent, visible 4,000-char truncation on a code-point boundary, never auto).

> **H18.21 ✅ (delivered):** native Media Director parity — a metadata-only Media tab reads the
> owner-curated device registry and live session board, and exposes explicit governed present/restore
> actions with distinct disabled, queued, refused, unverified, and verified outcomes. Device registry
> mutations remain a separate admin-token-gated zone; no remote media is embedded on the phone.

> **H18.23 ✅ (delivered):** native spoken morning brief — the Status tab gains a "Morning
> brief" card reading the admin-guarded `GET /autonomy/brief` text, with a 🔊 Speak/Stop control
> that plays it through the existing hub-TTS + expo-audio path (`src/audio/tts.ts`). Honest
> states: no admin token → a pointer to Settings; hub TTS unavailable → a visible error, never
> fake playback.

> **H18.22 ✅ (delivered):** native capability registry parity, folded into the existing Status
> tab (not a new top-level tab — the tab bar was already at 13 items) as a "Capabilities" card
> alongside Trust: SEAM/WIRED/VERIFIED/GA counts off the same `GET /api/capabilities` the HUD's
> `ReadinessPanel` reads, plus the honest "harness pending — wired, not yet proven" note when
> nothing has been VERIFIED yet. Read-only, matching the mobile-wide read-first pattern.

> **H30.5 (removed 2026-11-25):** the native House Brain tab was deleted with the house area.

> **H32.6 ✅ (delivered):** native acquisition parity is intentionally read-only. The Acquire tab
> shows lifecycle counts, reuse rate, signed sandbox-only package metadata, and bounded audit event
> metadata over the shared user endpoints. Permanent approval, revoke/rollback, and ledger
> export/purge remain in the owner HUD's separately authenticated admin zone.

> **H33.6 ✅ (delivered):** native Ambient Watch parity is intentionally read-only. The Watch tab
> shows bounded monitor/source health, the last redacted policy decision, per-rung counts, and the
> single global attention budget. Predicate values, subjects, event fingerprints/content,
> recipients, and admin monitor mutations remain on the owner hub.

> **H28 Operator boundary:** governed browser checks and plan previews are owner/server-browser
> dry runs, not native execution. A native `toolrpc.desktop_run` approval card hides the desktop
> payload and has no **Approve** control; Reject and Defer remain, and approval continues in the
> Owner HUD. This is a mobile UI boundary only and does not change the generic task API or server
> authorization.

> Rows with an empty **Task** cell are tracked-but-unscheduled parity gaps. When one becomes
> worth doing on mobile, give it an `H18.x` id in `BACKLOG.md` and fill the cell. Surfaces marked
> ➖ are intentionally desktop-only (e.g. eval/benchmark dashboards) or machine-facing infra
(e.g. the `/healthz`·`/readyz` probes a load balancer / systemd / Docker calls, not a phone) —
note *why* if you add one.

## Desktop changes that got their line late (written 2026-12-28)

The phone app is frozen since 2026-11-25, so none of these is ported. Each line has the date of its change.

**2026-12-08 (SW-01):** the bottom bar of the desktop names the profile and the version of Nerva that runs, and warns of an old tab or of code on disk that waits for a restart (`GET /api/status/runtime`). mobile: frozen, 2026-11-25.
**2026-12-08 (SW-03):** the desktop chat stops one reply and leaves the others running, keeps the text of a message that the hub refused, and marks a reply whose connection ended early. mobile: frozen, 2026-11-25.
**2026-12-09 (chat windows):** a desktop chat opens in a window of its own; **Open a saved chat** and **Branch this chat** change only that window; what could not be saved stays on the page as **Text to keep**, and a correction whose arrival is not sure is shown for review. mobile: frozen, 2026-11-25.
**2026-12-09 (work in a chat):** the desktop chat has **Background work** for one task of a saved conversation, a recurring instruction for the conversation, and the scheduled jobs (`/sessions/background`, `/sessions/{session_id}/background`, `/sessions/{session_id}/heartbeat`). mobile: frozen, 2026-11-25.
**2026-12-09 (jobs):** the desktop Jobs page shows the state of the scheduler, the missed runs, the kept runs of every job (`GET /api/jobs/runs`), what reached each destination (`GET /api/jobs/deliveries`) with the text that was not sent, and the jobs and changes that a chat proposed (`POST /api/jobs/proposals/{proposal_id}`). mobile: frozen, 2026-11-25.
**2026-12-09 (goals):** the desktop Company Room offers **add task completion check** where a goal says how it is verified. mobile: frozen, 2026-11-25.
**2026-12-09 (sessions):** the desktop Sessions page filters by source, tool calls and read status (`GET /sessions/page`), copies a conversation up to a chosen message, moves one between projects (`/sessions/{session_id}/branch`, `PUT /sessions/{session_id}/project`), and turns the pages of a search. mobile: frozen, 2026-11-25.
**2026-12-09 (chats from Hermes):** **Move chats from Hermes** on the desktop Sessions page reviews a report, chooses a Workshop project and gives the command to run; the page itself imports nothing. mobile: frozen, 2026-11-25.
**2026-12-09 (profiles):** **Profiles** at the top of the desktop opens another local profile in a tab of its own (`GET /api/admin/local-profiles`). mobile: frozen, 2026-11-25.
**2026-12-09 (local models):** the desktop compares local models by provider, context and memory, orders the local models that answer when the first cannot, and chooses the model of each background task (`/api/admin/local-fallbacks`, `/api/admin/task-models`). mobile: frozen, 2026-11-25.
**2026-12-09 (daily spend):** the desktop Provider Quota page lists what each model call of a day cost (`GET /api/llm/daily-spend`). mobile: frozen, 2026-11-25.
**2026-12-09 (memory):** the desktop keeps an editable fact in the profile apart from search memory, holds what a model would write until the owner decides, and lists what a removal takes with it before it is approved. mobile: frozen, 2026-11-25.
**2026-12-09 (skills):** the desktop chat takes up to five skills in an order the owner sets, and the Marketplace shows the kept versions of a skill and the files changed here. mobile: frozen, 2026-11-25.
**2026-12-09 (backups):** the desktop Backup page downloads an archive and verifies one by its name (`GET /api/admin/backup/download`, `POST /api/admin/backup/verify`). mobile: frozen, 2026-11-25.
**2026-12-09 (Workshop):** a correction written on a Workshop task goes back to the desktop chat it belongs to, for review before it is sent. mobile: frozen, 2026-11-25.
**2026-12-24 (D08, D41):** the desktop MCP page shows beside each server where it is from, the scopes and the account of its sign-in, its health with the last failure and the price of its calls, and says when a server does not support ping. mobile: frozen, 2026-11-25.
**2026-12-24 (H162):** an owner token kept in the browser keeps the desktop page open, with the sign-in screen behind a corner control, and a backup is downloaded with that token or a session through a ticket that works once (`POST /api/backup/download`). mobile: frozen, 2026-11-25.
**2026-12-24 (H206):** the desktop memory map keeps an edit or a deletion over a restart, says when a change could not be written down, and lists the properties of an entity that it leaves as they are. mobile: frozen, 2026-11-25.
**2026-12-24 (H248):** the desktop Settings page names the value that the selected posture puts in effect beside the one that is saved. mobile: frozen, 2026-11-25.
**2026-12-24 (H253):** the desktop Backup page names the key that opens a new backup, which the owner has to keep, and offers no download of an archive that is not encrypted. mobile: frozen, 2026-11-25.
**2026-12-24 (H261):** the desktop Model Setup and Model Panel choose the local server of a background task, and show to which provider, model and address a failed one was sent, when and why (`/api/admin/task-models`, `/api/model/auxiliary`). mobile: frozen, 2026-11-25.
**2026-12-24 (H272):** a credential setting on the desktop takes `{{secret:NAME}}` instead of the key itself, and the Secrets page says so. mobile: frozen, 2026-11-25.
**2026-12-24 (H300):** a stopped desktop chat that is opened again says of each tool call that needed a yes whether it still waits, never ran or was started. mobile: frozen, 2026-11-25.
**2026-12-24 (H363):** the desktop Integrations page has **check the cache discount** for a Claude route (`POST /api/admin/integrations/proof` with `cache`), and Daily spend shows the tokens read from the provider's cache and written to it. mobile: frozen, 2026-11-25.
**2026-12-24 (H369):** the desktop Integrations page shows the higher price that a vendor asks for a long request, and says when the list of models and prices is old. mobile: frozen, 2026-11-25.
**2026-12-24 (H390):** the desktop Context meter shows the last compaction of a conversation and whether its record is unchanged, and the chat says what stood in for a summary. mobile: frozen, 2026-11-25.
**2026-12-24 (H395):** what is written in the desktop chat after **Stop** waits, unsent, until the hub has answered the Stop. mobile: frozen, 2026-11-25.
**2026-12-24 (H394, H415):** the desktop chat says under a reply why no whole answer came and what to do about it. mobile: frozen, 2026-11-25.
**2026-12-24 (H451):** the desktop Jobs page names the process that owns the scheduler of the profile, how that was proved and its last heartbeat. mobile: frozen, 2026-11-25.
**2026-12-24 (H452):** the desktop Jobs page marks what will stop a job before it starts, such as a missing script or folder, and says how to repair it. mobile: frozen, 2026-11-25.
**2026-12-24 (H464):** the desktop **Background programs** page says of a program that ended while the hub was not running whether what it had started was ended too, or was left alone because the hub cannot tell whose it is. mobile: frozen, 2026-11-25.
**2026-12-24 (H467):** a card on the desktop board has **Terminate run** and **Stop the worker and reassign**, and a stopped one says after how many failed attempts and by whose limit (`POST /api/kanban/runs/{run_id}/terminate`, `reclaim_first` in `POST /api/kanban/tasks/{task_id}/reassign`). mobile: frozen, 2026-11-25.
**2026-12-24 (H496):** the desktop Posture page keeps a key of its own for one guest and removes it (`PUT`/`DELETE /api/security/guest-credentials`). mobile: frozen, 2026-11-25.
**2026-12-24 (H502):** the desktop MCP page names a variable in a server's saved entry that cannot be delivered, with the reason, and takes it out of the entry. mobile: frozen, 2026-11-25.
**2026-12-24 (H550):** the desktop MCP page says in words why a sign-in at a server failed. mobile: frozen, 2026-11-25.
**2026-12-24 (H583):** before a picture is sent to a cloud model, the desktop chat says when the owner's OpenRouter limits do not hold for the chosen provider. mobile: frozen, 2026-11-25.
**2026-12-24 (H673):** the desktop Context meter says how much the model reads at once, where that number comes from, and marks it **estimated** when nobody reported it. mobile: frozen, 2026-11-25.
**2026-12-24 (microphone):** a desktop page opened over plain http says that the microphone needs HTTPS and opens the steps, and the Support Voice page says why speech recognition or Kokoro did not load. mobile: frozen, 2026-11-25.
**2026-12-24 (accounts):** the desktop's connected accounts say when a Google sign-in lacks a permission, or which variables have to be set first, and renew a sign-in (`POST /api/oauth/refresh`). mobile: frozen, 2026-11-25.
**2026-12-24 (approvals):** the desktop's approval cards say in words what more kinds of request do, among them invitations of a room, a deleted or renamed file, a restore and an update that is rolled back. mobile: frozen, 2026-11-25.
**2026-12-24 (readings):** the desktop shows the time to the first accepted action, the evidence behind a node of the System Map, the date of each news item, a skill that changed after its approval, the look of the Ledger in the Design Manifest, and a job whose default channel cannot receive its result. mobile: frozen, 2026-11-25.
**2026-12-24 (model download):** the desktop Model Setup page shows a model download that waits for the owner's yes, or that was accepted and has not started. mobile: frozen, 2026-11-25.
**2026-12-24 (finished file):** the desktop Publish Readiness page reads the size and length of a chosen file in the browser and says whether its package is ready; nothing is uploaded (`POST /api/creative/publish/package`). mobile: frozen, 2026-11-25.
**2026-12-24 (what no driver does):** **Desktop Allowlist** on the desktop marks the actions that are refused because no driver performs them yet. mobile: frozen, 2026-11-25.
**2026-12-25 (H118):** a channel that was turned off and still runs is named on the desktop Channels page, and its switch stops it (`POST /api/admin/channels/{channel_id}/deactivate`). mobile: frozen, 2026-11-25.
**2026-12-25 (H495):** Nerva Workspace refuses a text that holds a masked value out of its place, and says to type the value again. mobile: frozen, 2026-11-25.
**2026-12-25 (H646, H669):** the desktop Context meter says how many of the names, numbers, dates, files and links of a conversation were in its last request, and what in that request differed from the one before. mobile: frozen, 2026-11-25.
**2026-12-27 (H013):** the desktop Restart / Update page shows who asked for the last restart and which process answers since. mobile: frozen, 2026-11-25.
**2026-12-27 (counting):** Today's receipt on the desktop marks a task that ended without doing its work as **not counted**. mobile: frozen, 2026-11-25.
**2026-12-27 (what a card keeps):** the desktop says on the card of a file change that the old copy is kept, names on the Backup page what a backup leaves out and what the last restore did not bring back, and shows the provider limits on the card of a picture made through OpenRouter. mobile: frozen, 2026-11-25.
**2026-12-27 (Nous Portal):** **show older** lists the requests of the account back to the first one of the period (`before` in `GET /api/admin/nous-portal/usage`). mobile: frozen, 2026-11-25.
**2026-12-28 (H405):** the line under a desktop reply says when code that was changed in the conversation is not checked, and which check failed. mobile: frozen, 2026-11-25.
**2026-12-28 (H479):** a hook on the desktop Webhooks page takes a Python script that drops or rewrites its deliveries (`transform`). mobile: frozen, 2026-11-25.
**2026-12-28 (H623):** the desktop Restart / Update page says how this copy of Nerva was installed and gives the commands that update it. mobile: frozen, 2026-11-25.
**2026-12-28 (T-0.24):** the talk key of the desktop pages is Ctrl+Shift+M (Cmd+Shift+M on a Mac), and the floating window says what it does. mobile: frozen, 2026-11-25.
**2026-12-28 (rooms):** the desktop Rooms page deletes a room, or this hub's copy of a room that another hub holds (`DELETE /api/rooms/{room_id}`), and the Comms page says why a file of a reply was not sent. mobile: frozen, 2026-11-25.
**2026-12-28 (moved text):** unsent text brought from another desktop window keeps the agent it was written to, and the chat asks who gets it when the message box holds words for another agent. mobile: frozen, 2026-11-25.
**2026-12-28 (agent page):** the desktop page of an agent shows the channel, heartbeat, policy and plugins that the hub holds for it, and says when its HEARTBEAT file keeps it from being scheduled; the Voice button says when speech recognition is not ready. mobile: frozen, 2026-11-25.
**2026-12-28 (Move in):** the desktop **Move in** page names an assistant that was found and not read because its folder is a link. mobile: frozen, 2026-11-25.
**2026-12-28 (what a model setting does):** the desktop says what a saved provider key alone sends, that **set default** also fixes the server, which models were unloaded for a load, and that remote MCP servers are switched off before it asks to start one. mobile: frozen, 2026-11-25.

## When you add a NEW hub endpoint

1. Land it for the browser as usual.
2. Add a row here with **mobile = ⬜** (or ➖ with a reason).
3. Decide: does the mobile app need it? If yes → `H18.x` task. If "eventually" → leave the
   Task cell empty (it's now visible in this ledger, not lost).

Keeping this list honest is task **H18.10** — the always-open umbrella in ORIZONT 18.


<!-- models-context-2026-09-15 -->
Model/session context: backend clock and request shaping apply across channels. Existing /admin metadata exposes compatible provider/model, explicit cache/effort capability toggles, per-model vocabularies and Ollama num_ctx. Dedicated mobile/HUD model controls remain a UI gap; no new routes or mobile controls are claimed.

### H178 native floating chat — 2026-09-15

Desktop-only: Tauri tray/main controls open a frameless chat using the existing HUD
conversation and authentication; geometry recovery and handoff are implemented.
Mobile retains its normal chat. macOS host validation covers the bounded window
surface; Windows/Linux, compositor-exclusive overlays, transparency/frost, click-through,
global shortcuts, move-to-pointer and underlying-window capture remain unverified or unimplemented.
See `desktop/README.md`; full Hermes H178 remains partial.

### 2026-09-15 — H146/H449 advanced automations
HUD Jobs now provides custom action creation/edit, visual schedule controls, sixteen typed
blueprints, repeat limits, per-job channel/history delivery, diagnostics and notepad editing.
Native mobile authoring remains a gap; use the responsive web HUD. New admin operations are
GET /api/jobs/doctor, GET /api/jobs/incidents, POST /api/jobs/tick and
PUT /api/jobs/{job_id}/notepad. Mobile has no new adapter and no live delivery was enabled.

H146 followup: the topbar Automations entry now opens a roomy dedicated Jobs workspace;
Console integration remains. Custom creation uses a native modal with initial focus,
Tab containment, Escape/cancel and focus restoration. Browser proof uses mocked job reads;
no live channel was enabled. Generated OpenAPI types now include all four added job routes.

2026-09-15 — H12.26 binary attachments: desktop Artifacts supports opt-in upload,
validated authenticated delivery, pin/delete. Native mobile attachment controls
remain a parity gap; existing text Canvas is unchanged.

2026-09-15 — H515/H518 desktop supports configured local backend/model selection, reference blending, 2× bicubic upscale, unified gallery and ZIP export. Native mobile generation/gallery parity remains open; no cloud or device validation claimed.

2026-09-15 — H684: existing admin GET /api/jobs/doctor includes health and persistent execution/delivery outcomes. Responsive web Jobs renders the report. Native mobile has no dedicated health view; that parity gap remains. Diagnosis triggers no repair or delivery.

H129 (2026-09-15): responsive HUD routes are bookmarkable at /v2/<mode> and /v2/console/<panel>. Pixel 7 Chromium navigation is verified with a stubbed backend. This does not add native mobile navigation or a cross-profile route registry.

### 2026-09-27 — H487/H513 approval grouping and provider consent

Responsive web Decision Inbox and legacy Actions accept bounded human reasons and
group verified owner submissions. Individual approval remains single-use; explicit
group rejection uses a current membership snapshot. Telegram shows group counts and
collects a reason after rejection. Native mobile has no new grouping/reason controls.

The responsive web Security Posture panel displays provider data-handling policies,
persistent warnings, and audited configuration-bound unattended-use consent/revocation.
Native mobile has no consent-management surface; use the web panel. No native-device
acceptance or external provider call is claimed by this offline increment.

Approval-judge consent is a separate responsive-web row, keyed to its configured
model, destination and credentials. It does not enable remote judging. Native mobile
still uses the web panel for consent management; no native acceptance was run.

Video analysis (H277, 2026-10-02) adds a separate consent row to the responsive web
Security Posture panel and uses existing Decision Inbox task approvals. Configured
video fallbacks have separate consent/revoke controls in that web panel. Native
mobile has no video source picker, role editor, or dedicated video-consent control;
use the responsive web panel for consent. The primary transient-retry and valid-empty
full-chain retry settings have no native editor. Their additional send budgets are
shown through the existing server-generated task approval notice. Native-device and live video-provider acceptance
remain unverified.

OpenRouter native video (2026-10-04) uses those same responsive-web task/role
consent surfaces. Provider privacy preferences are server-side and bound to the
approval; there is no new native mobile editor or video picker. Offline tests do
not establish native-device or live/model acceptance.

Local auxiliary model selection (H277, 2026-10-02) runs on the server for session
titles, recall rewriting, conversation review, compression and governed acquisition
capability/plan generation. Existing results reach the same clients; the six
`JARVIS_AUX_*_MODEL` environment settings have no native editor. Acquisition uses
its existing governed server workflow; no new native acquisition UI is claimed. A structured LM Studio temperature rejection can now recover on these nonstreaming server calls; no native configuration control or device proof was added. This adds no native-device or live-model acceptance claim.

The optional governed image empty-retry budget is shown by the responsive-web
composer before sending and by the local describe/screen panels. A changed budget
invalidates old destination confirmations and unattended role grants. Native mobile
has no editor or verified rendering for this server setting; native acceptance is
still open. The existing Telegram role retains its local-only boundary.
Native vision responses now prefer normalized visible text and can use structured
reasoning when that text is absent, including thought text from Gemini video. The
existing responsive-web answer surfaces receive this server-normalized text; no
new native UI or native-device acceptance is claimed. Normalization adds no model
call or consent grant.

The responsive-web image composer now displays provider-policy warnings alongside
the reviewed destination and successful answer. Its request-scoped remote
acknowledgment is unchanged. Native image-policy warning parity remains open;
the local embedding guard has no new native control or remote-consent surface.

The responsive-web Decision Inbox displays an optional task approval deadline.
Authoring is the existing owner-authenticated task API; omitted deadlines preserve
indefinite waiting. Native deadline authoring/display is not added in this slice.
Expired tasks and failed unanswered-approval outcomes remain visible through the
existing task/work-run APIs. No native-device acceptance is claimed.

Responsive-web image description and screen reflex now show policy warnings and
require a local VLM on the Nerva server. The obsolete remote acknowledgment in
the legacy describe panel is removed. Status exposes a sanitized origin; failed
or empty inference is not a successful answer. Native equivalents of these policy
warnings and controls remain open; this slice has no native-device acceptance.

Responsive-web Trust includes separate allow/revoke controls for Telegram image
descriptions with unknown or training policies. This acknowledgment neither grants
remote image access nor changes household camera consent. Native role controls and
live Telegram/device acceptance remain open.

The camera-description model-data role was removed with camera intelligence (2026-11-25).


Explicit OpenRouter image analysis (H277, 2026-10-02) is available through the
responsive-web composer and native VLM backend, with live upstream routing
controls bound to each preview/request. Native mobile image intake and these
provider controls remain a gap; existing mobile chat does not gain image routing.
Responsive-web image drafts additionally support distinct per-turn training/cost
confirmations with audit and destination binding; native mobile has no equivalent
image intake or confirmation controls yet.
Signed OpenRouter video is not delivered.

Explicit DeepInfra image analysis uses the same responsive-web composer and
confirmation controls. Its Refresh vision destination button can refresh the
server-side model catalog. This adds no native image intake or native mobile
provider configuration; native-device and live-provider acceptance remain open.

Nous account lifecycle now has owner-only server routes and a terminal device-code
flow. No responsive-web or native-mobile login controls are added in this
prerequisite. Account login does not enable a model route. Explicit Nous vision
now uses the responsive-web image composer with account-bound recommendations,
Chat/Messages inference and the existing destination/training/cost confirmations.
UI account management, native image intake and native-device acceptance remain open.

Opt-in automatic image selection now works in the responsive-web composer:
the chosen OpenRouter, Nous or DeepInfra provider appears with its model and
destination before consent, and a changed choice invalidates that consent.
The composer has no actual selected main conversation route, so this first
candidate is absent. Native mobile image intake and provider controls remain
open; this web flow does not imply native mobile parity.
The web composer now prepares a short-lived, one-use destination review for
the current image question and agent. Editing either clears its confirmation;
a changed destination or reused review is refused before image egress. This
still uses the configured vision route, not the selected chat backend. Native
mobile has no matching review flow.

Selected main image conversation turns (H277, 2026-10-02) now use the
responsive-web composer to commit the reviewed question, an image-count marker,
and the selected model's answer to the shared session. Reload restores the
answer and bounded provider provenance from server memory; image bytes remain
transient. Explicit standalone and auxiliary image descriptions still use the
separate transient route. Native mobile has no image composer, reviewed
destination flow, or equivalent history rendering. This gap remains under
H18.10 pending a native client request; the web behavior is not native parity.
# H595 code interruption checkpoint (2026-10-05)

The existing authenticated chat endpoints accept a same-session new message while
code runs and return the prior tool's interrupted result after teardown. No route
or mobile schema was added. Native mobile producer/interaction acceptance is not
verified in this batch. The responsive HUD now submits typed follow-ups during a text stream and keeps
separate reply ownership and cancellation. This browser behavior does not
establish native-mobile producer or interaction parity.


## FAL image provider (2026-10-06)

The existing authenticated media generation route and registered image tool now
accept `cloud=true, backend=fal`. Generation and model-bounded edits from FAL
media URLs produce the same opaque local artifacts after approval. Native mobile
has no FAL configuration, model picker or reference URL entry UI; this backend
addition does not establish native interaction parity.


## OpenAI/Codex image providers (2026-10-06)

The shared authenticated media API now supports approved OpenAI Image2 tiers and
native Codex image generation/edit from saved artifact IDs. The desktop Images
HUD selects OpenAI, Codex and FAL models/references. Native mobile has no equivalent
provider/model/reference controls or managed Codex OAuth flow; these remain gaps.
No mobile device or live subscription generation was validated.

## Additional image providers and Krea continuation (2026-10-06)

Krea Enhance now has an additive authenticated `enhance_task_id` operation and
`enhance_available` task field. The responsive HUD proposes a separate 2x pass,
keeps the original preview, displays the bound source in Decision Inbox and
resumes interrupted Enhance jobs through a fresh GET approval. Validated 4K
Enhance pixels have proof-bound download/gallery/export admission. Native mobile
generation/gallery/Enhance producer parity and device acceptance remain open.

The existing authenticated media API supports OpenRouter, Krea, xAI and dynamic
DeepInfra catalogs through separate approved tasks. Krea recovery queues a fresh
GET for an existing job; DeepInfra discovery queues a catalog GET before image
generation becomes available. The responsive Images HUD exposes these controls.
Native mobile has no equivalent provider/catalog/continuation interface. No
native-device or live-provider acceptance is claimed.

The 2026-10-09 local HUD contrast candidate moves secondary browser text away from
the decorative `--ink-3` token. It changes no native API or interaction; native
screens use their own theme and require separate contrast/device evidence. See
`docs/hud-muted-text-contrast-20261009.md` at the repository root for measured
browser scope and exclusions; no full native accessibility claim is made.

Browser accessibility readiness (2026-10-09): the HUD Admin EstopCard exposes its pending state to assistive technology and its browser scan. This changes no native endpoint or control; native device accessibility remains separately unverified.

## Named compatible endpoints (H367, 2026-10-29)

The owner desktop HUD has Console → Admin → Custom Endpoints and the CLI has `nerva provider custom`. Ten admin-only routes under `/api/admin/llm/custom-endpoints` manage named entries, activation/clear, validation and endpoint credentials. Native mobile has no corresponding configuration or secret-entry surface; this remains owner desktop administration. The generated desktop route manifest includes the new panel, with floating chat routes unchanged. Local source/frontend tests do not establish a native GUI, physical-device or live endpoint result.

Endpoint options and prices, and the cost of a reply at the owner's own price (H276, H633): mobile: frozen, 2026-11-25.

## Governed fresh-profile browser sessions (2026-10-29)

As of 2026-11-22, Windows can host owner-approved Chrome actions and recover
interrupted sessions. Browser controls remain in the desktop Operator.

The desktop Operator exposes owner-approved start/act/close and grounded refs with bounded admin-only session/task projections. Native mobile has no equivalent browser session controls and no owner-profile access. The local Mac Chrome fixture verifies source behavior, not physical-device/live-Hub acceptance. Advanced browser/profile/engine requirements remain separate.


H396 whole-turn outcome (2026-10-29 local source): browser cockpit/focus chat now reads
one request-owned JSON/SSE outcome and live progress for consolidated source reasons,
pending-tool WARNING, distinct proposal/queue/execution counts, observed or explicitly
estimated output flow and path-free failed-unsuperseded file attempts. Signed task/turn
origins and effect-boundary verification support the footer; late approvals cannot
rewrite a closed turn. Native mobile retains its validated latency-only H18.33 strip.
The new explanation, tool/output accounting and mutation footer are an explicit native
surface gap; no physical-device/live-Hub acceptance is claimed.

Browser observations (2026-10-29 local source): Operator queues separate approved
console/get_images reads and renders bounded untrusted completed-task observations.
The owner-only task projection retains strict session/registration/Kernel checks;
reads do not fetch image bytes or authorize actions. Native mobile has no corresponding
observation or session controls. Vision/dialog/JS/CDP, saved profiles and the other
advanced browser requirements remain open.


2026-11-12 local continuation v5: shared chat handlers add owner /egress, /reload-mcp, /diff and /profile, plus /version. No dedicated native-mobile or HUD maintenance panel was added; live-device acceptance remains unrun. /diff session and saved-config MCP reread remain unsupported. Native provider menu descriptions are sanitized before truncation and unsafe command identifiers are withheld. See docs/hermes/evidence/2026-11-12-local-continuation.md for tested scope.

2026-11-12 local continuation v6: owner shared chat now exposes failed-channel `/platform` controls and `/update` approval intake. No dedicated HUD/native-mobile maintenance UI was added; no device/live-channel acceptance is claimed. Update intake still refuses in strict Kernel mode until exact registration exists, and requester progress/restart notifications remain open.

2026-11-12 local continuation v7 supersedes the v6 strict-intake limitation: exact hub.update mediation is implemented with current signed/human/AUTO execution checks; no dedicated maintenance UI or live-device proof is added. /pause recovery spelling and confirmed Slack/Discord disconnect controls share the existing chat surfaces. Requester update progress/restart notification and other recorded gaps remain.

2026-11-12 local continuation v8 supersedes the earlier saved-MCP reread gap: shared owner chat now previews and confirms exact saved-config reconciliation. Boot load-set and owner disconnect intent persist; new servers remain disconnected. The confirmation is one-time and expires; no permanent always preference or dedicated native mobile/HUD panel is implemented. Provider/device reconnect acceptance remains unrun.

2026-11-12 local continuation v9: owner chat `/diff session [--stat]` now reads the earliest retained full-project terminal checkpoint against current allowed project files. Explicit approximation/exclusions and missing/corrupt-history refusals; no Git required. Existing chat command surface only; no dedicated checkpoint-diff UI or live mobile/device acceptance claimed.

2026-11-12 local v10: existing owner `/update` chat/approval flow now reports pending-or-running when the shared queue atomically refuses another executable update card. No dedicated UI change; requester progress and post-restart notification remain open, and no live mobile/device acceptance is claimed.

2026-11-12 local v11: keyed channel replies and Telegram/Discord attachments now withhold transport when a durable claim cannot be obtained; shared-database claims and recovery are conditional/atomic. Recent keyed evidence has a500protected-row quota for24h, with new keyed claims refused on capacity. Existing receipts API remains; no new receipt panel/mobile UI or live device acceptance in this slice.

2026-11-12 local v12: HUD Admin Channels now has a lazy owner-only Delivery receipts disclosure with recent50 metadata rows, retained counts, explicit uncertain outcomes and manual refresh. It reads the existing authenticated endpoint, bounds response data, hides stale results on failed refresh and has no send/retry/clear controls. This closes the HUD receipt-reading gap only; native mobile receipt UI, live device/platform acceptance and dead-target-clear UI remain open.

2026-11-12 local continuation v13 (H084 prerequisite): ephemeral restart admission/drain counts existing work and refuses fresh job/subagent/turn starts before claims or budgets; emergency commands retain owner checks. No restart endpoint/command or mobile/HUD restart behavior added. Worker admission, signed completion, physical restart and requester notification remain open; full restart is not claimed.

2026-11-12 local v14 (H084 prerequisite): worker admission covers ordinary/consent/owner-once claims, and original Telegram owner-DM command provenance carries bot-scoped provider identity through paired inbox to registry. No restart command/effect or new HUD/mobile endpoint yet; signed completion and requester notice remain open.

2026-11-12 local v15 (H084): original owner Telegram /restart now creates an exact signed human-approval card. Atomic DONE completion precedes a one-use physical claim, bounded drain and late authority checks; a different boot may attempt one fixed keyed same-owner availability notice. No real restart or Telegram send was performed. Service-manager/provider acceptance remains open; this is a chat-only command with the existing approval surface, no new HUD/mobile endpoint. Supersedes the v14 command/completion/notifier implementation gaps; full H084 remains partial.

2026-11-12 local v16 (H084): bounded private Telegram restart phrases route to the fixed owner command before pending input and conversation context. Original inbox text is preserved and signed in v2 source tickets; historical v1 literal commands remain verifiable. Only the verified original human control intent receives scoped manual classification for signed intake; generic taint and human approval stay enforced. Group prose and other services are unchanged. Historical boot cleanup works with execution disabled without granting a stop or send. Full real ingress/Kernel/approval/DONE pipeline uses a mocked stopper; live acceptance remains open.

2026-11-12 local v25: Mobile Status adds an opt-in Delivery receipts disclosure backed by the existing owner-guarded endpoint. It validates and projects at most50 metadata rows, explains retained counts and uncertain delivery states, and offers refresh/close only. No fetch before opening; connection/credential changes remount closed and erase owner data. Refused refresh, close and unmount clear/abort/fence stale results. No resend or dead-target mutation. Native TypeScript and full mobile Jest are now verified locally; real device/platform acceptance remains open.

Local V51 signed-extension restart routing is a backend lifecycle change shared by chat command surfaces. Mobile's existing extension inspection remains read-only; admin activation/revoke and persistence warnings are available through the existing API/CLI, not new mobile controls. No device acceptance or mobile mutation parity is claimed for this lot.

H697 local continuation (2026-11-13, V53): browser startup and desktop conversation invalidation now share recovery only for the exact requested-session-missing 404. Existing authenticated `/memory` supplies a replacement; request/selection/turn generations fence late responses, and transient/authorization/history refusals preserve selection. Native mobile terminal-pull recovery is not implemented by this change; its existing scoped session persistence remains separate. Reclaimed-session push integration and live desktop/device acceptance remain open.


2026-11-13 local V55 (H624/H695): existing updater status/receipts expose `data_restore_staged` separately from `data_restored`; private archive identity stays hidden. Required data restoration is confirmed only by an exact successful backup result. The existing host-maintenance surfaces retain their scope; no new HUD/mobile restoration control or live device acceptance is claimed.


2026-11-13 local V56 (H624/H695): updater receipts distinguish `stash_restored`; refused or failed automatic owner-stash replay provides recovery guidance through the existing maintenance status. No new HUD/mobile controls or live device proof; host-only maintenance scope remains.


2026-11-13 local V57 (H695): host updater/bootstrap refuse unsafe POSIX venv mutation with named diagnostics through existing logs/errors. No new HUD/mobile controls. Windows ownership is explicitly unchecked; device/native ACL acceptance remains open.


2026-11-13 local V59 (H697, still partial): mobile now offers explicit Start new chat after an exact selected-session-missing response. The unsent message persists until Add to draft or Dismiss; adding preserves newer composer text and never sends automatically. A per-turn server marker confirms successful governed /new before selection changes. Older hubs without that marker preserve the old selection and show guidance. Authorization, busy/corrupt/network errors and stale owner/selection responses cannot trigger recovery. Native device acceptance, automatic terminal-pull and reclaimed-session push remain open.


2026-11-13 local V60 (H141/H195, still partial): mobile History adds a local filter over loaded recent conversations by title, summary, session identifier and agent. Search scope is explicitly limited to the loaded recent list (the current API returns up to 20 rows); it is not full-history or transcript search. Clearing restores the list, refresh retains the query, closing or changing connection resets it, and choosing a match still explicitly resumes its lineage target. Browser search/paging, full-history indexing and live native acceptance remain separate.


2026-11-13 local V61 (H141/H195, still partial): web Sessions now exposes all loaded recent rows instead of silently truncating the list to12. Local title/summary/identifier/agent filtering has explicit loaded-list scope, clear and no-match states; tab changes reset the query and query changes dismiss pending rename/delete confirmation. Existing governed session actions remain explicit. The API still returns up to20 rows; full-history transcript indexing/pagination and device acceptance remain separate. Mobile loaded-list search was already implemented in V60 and is unchanged.


2026-11-13 local V62 (H141/H195, still partial): owner web history now loads older sessions beyond20 through a bounded keyset API. Pages retain archive/lineage filtering and deterministic date+ID ordering; local search covers all loaded pages. Failed later pages retain the list and support retry; stale requests cannot cross tabs/reload. Guests and older hubs retain the recent-list fallback. Mobile pagination, full-text indexing and live device acceptance remain open; pagination is not a fixed historical snapshot. Existing mobile GET/sessions stays unchanged; web initial owner-route refusal can use the independently authorized legacy recent list.


2026-11-13 local V63 (H141/H195, still partial): mobile History adopts the existing owner keyset API and explicitly loads older conversations. Local search includes all loaded pages; retry preserves rows after later failures. Initial401/403/404/405 alone falls back to the legacy recent list. Refresh, close, connection changes and explicit resume fence late responses. No backend or Windows changes; physical-device acceptance and full-text indexing remain open. Guest/older-server fallback remains recent-only; no live device or deployment claim.

2026-11-13 local V64 (H141/H195, still partial): owner web Sessions adds per-row retained-text preview and explicit JSON download without resuming, changing the default session or unarchiving. The admin-only read uses existing identity, turn-lease, import and rewind fences; bounds and automatic secret redaction fail closed. Only retained user/assistant text is included, not compacted archives, tool/media/system content. Mobile preview/export, full-archive export and live device acceptance remain separate.

2026-11-13 local V65 (H141/H195, still partial): mobile History adds explicit retained-transcript preview separate from resume and user-initiated JSON save to the app documents folder. It uses the existing owner-only V64 read with strict exact-session/schema/UTF8-size validation and a field whitelist. Close, search, refresh, resume and connection changes retire private preview/save status. The UI states retained-only automatic redaction; full compacted archives, external sharing and real-device acceptance remain separate.

2026-11-13 local V66 (H141/H195, still partial): web and mobile history add conjunctive agent/date filters over loaded metadata and adjacent local-day group labels without reordering keyset results. All/exact/unassigned agents and all/last7days/last30days/unknown dates are explicit; reset, pagination and retained-transcript privacy fences are preserved. This is loaded-history navigation; full-text/source filters, server-wide filtering and live device acceptance remain separate. Legacy complete archive export is blocked by missing instance/branch provenance and incomplete capture; old logs must not resurrect rewound messages.

2026-11-13 local V67 (H005, still partial): `nerva sessions transcript ID [-o PATH]` exports the owner-authorized V64 retained-current-history JSON with strict identity/schema/UTF8 bounds and a field whitelist. Stdout contains JSON only; diagnostics are generic on stderr. File output is owner-only and create-only, published from a flushed temporary file without clobbering existing files or symlinks. Existing opt-in training `sessions export` is unchanged. Full historical capture/archive, JSONL and other session administration remain separate. This is CLI parity with existing web/mobile retained JSON, with no endpoint or UI change.

2026-11-13 local V68 (H005, still partial): CLI session organization adds rename, pin/unpin, archive/unarchive and archived listing through existing protected routes. Inputs are checked before requests, titles use backend normalization, and strict exact-session/action receipts prevent false success. Malformed success receipts report that the change may have applied; no automatic retry. JSON output includes only known receipt fields. Existing lineage/import ownership, transcript/trajectory exports and default listing are preserved; delete/prune and full historical capture remain separate. CLI parity only; existing web/mobile behavior and endpoints unchanged.

2026-11-13 local V69 (H005, still partial): `sessions history` adds bounded owner keyset traversal beyond the recent20 list, with exact-agent/unassigned, age and loaded metadata query filters. Explicit result/page caps, cursor continuation and stop reasons distinguish exhausted pages from a partial scan. Strict bounded whitelisted pages, dedup/order preservation and buffered output refuse malformed/repeated cursors or late failures without false completion. Default recent listing and existing session mutations/exports remain unchanged. Filtering is client-side within the scanned pages; source/tool-call filters, interactive browse and fixed snapshot isolation remain separate. CLI-only parity; existing UI/endpoints unchanged.

## HUD themes and colour scheme (2026-11-23, local, theme contract v1)

`GET/PUT /api/preferences/appearance` gains the seven Nerva themes as `look` values (`ledger`, the new default, plus `presence`, `briefing`, `workbench`, `threshold`, `console`, `atlas`; `obsidian` and `graphite` stay as Classic) and a new `scheme` field (`dark`, `light`, `system`; default `dark`). The browser HUD renders every theme in both schemes and switches them from the Ctrl K search sheet (the former command palette's rows) and the Personalisation page (Console panel `appearance`). Native mobile 🟡 follows `look` (default `ledger`, as in the browser): each of the seven Nerva themes renders in its own dark palette, converted to hex from the dark block of `frontend/src/theme/themes/<id>.css`, and Classic renders as before. Native's colour roles are the HUD v2 roles, so they map the way the browser's legacy bridge maps them (theme contract §6, 2026-11-23): native emphasis, links, tabs and Send take the theme's emphasis ink (`--n-emph`), the user's bubble and a chosen row take `--n-emph-wash`, and a theme's own accent colour (Ledger's vermilion and the others) stays reserved for what waits on the owner, for which native has no role, so it does not appear natively. The status colours come from the theme and stay apart from each other and from the text ink (contract §3). The Classic accent choice applies to Classic only. Native ignores `scheme` and always draws the dark palette (Briefing's Night included); it has no light palette, no theme picker and no change of type scale, typefaces or shapes per theme. It still reads the shared document and never writes it. `frontend/native-tests/transport.test.tsx` is the palette drift guard: it fails with the hex to paste into `mobile/src/theme.ts` whenever a theme's dark block moves. Native tests cover the new defaults, every theme id, the palettes and their status colours; no device, simulator or contrast acceptance on native is claimed (see `mobile/docs/h135-native-appearance.md`). The installable browser HUD's manifest (`frontend/public/manifest.webmanifest`) now gives Ledger · Carbon's ground, `#0e1210`, as its splash and title-bar colour instead of Classic navy, once the served bundle is rebuilt; the page's own `theme-color` follows the chosen theme after load.

## HUD structure: the Ledger frame (2026-11-24, local, Phase B)

The browser HUD's HUD v2 shell (top bar and badges, ticker, sixteen-mode rail, roster and context columns, command palette, Ambient, the Console overlay, the fixed CONSOLE and WORLD buttons) is replaced, in every theme, by the **Ledger frame** (`docs/design/hud-next/PHASE_B_PLAN.md`; `docs/design/HUD_V2_REMAINING.md`, "The HUD's structure"): a masthead of nine areas with Ctrl K search, EN | RO, the scheme, Glance and **Stop all agents**; a running head of six signals (egress, local route, microphone, model, data on screen, audit chain) plus the approval mode and the interrupts; a running foot; and **Home** as Today: the day (a verdict computed from real readings, today, while you were away), the conversation and **the docket**, where blocked requests are signed with friction by risk tier (one click at tier 0, two steps at tier 1, a typed phrase at tiers 2 and 3; no key signs). The Decision Inbox page grades its decisions the same way. Routes are unchanged; `/v2/console` is All pages and each `/v2/console/<id>` a page of its area. Four HUD ids are new (`work`, `timeline`, `artifacts`, `glance`), and the desktop app's native route allowlist (`desktop/src-tauri/hud-routes.json`, generated from `frontend/src/hud-modes.ts`) carries them. No endpoint is added or changed: the frame reads existing routes it did not read before (`/autonomy/mode` and `/autonomy/interrupts`, `/api/security/audit/verify`, `/autonomy/observer`, `/api/dashboard/today`, `/heartbeat/status`, `/api/status/slots`, `/api/subagents`, `/autonomy/tasks?status=running`, optionally `/api/admin/network/calls`) and posts the global stop to the existing `POST /api/security/kill-switch`. The cockpit's cognition trace and its `GET /api/cognition/stream` subscription were retired (see the cognition row above).

Native mobile ⬜ has none of this structure and keeps its own tabs. What it lacks: the nine areas and Ctrl K; the running head's signals with their basis and check time; the computed verdict and the day; the docket and its tiered friction (native approves with one tap at every tier, except `toolrpc.desktop_run`, which it cannot approve); the Work overview, the Timeline, Glance; and the stop (native reads the kill switch and the emergency stop, and engages neither). Native decisions still go through the same hub routes and the hub's own checks. **Mobile: frozen, 2026-11-25.** The owner deferred the native Ledger shell until the desktop finish line.

*Verified (2026-11-24, HUD structure rows above):* Vitest, the Ledger render matrix and the fixture-backed Playwright lanes, run on Windows in Chromium only (the cached headless shell 1228) against the built bundle and an isolated fixture hub. Not run: CI, Firefox, WebKit, a device or the native app; the native "none of this structure" statement comes from reading `mobile/`, not from a device run.

2026-11-26 local Workspace reports list width: the desktop list's next-run header and date may wrap at 768–1180 px so its table fits a split window. No route, data or native mobile capability changes; native mobile remains frozen pending the desktop finish line.

2026-11-27 local Capture Inbox & Kanban drawer parity: desktop HUD `CapturePanel` adds redacted JSON export (`GET /api/capture/export`) and transcript sync (`POST /api/transcripts/ingest` → `PassiveCapture.sync_transcript` when opted into `JARVIS_PASSIVE_CAPTURE` + `files`), and desktop Kanban `TaskDrawer` wires durable task log tailing (`GET /api/kanban/tasks/{task_id}/log`), worker run liveness inspection (`GET /api/kanban/runs/{run_id}/inspect`), and governed interrupted-run termination (`POST /api/kanban/runs/{run_id}/terminate`). Mobile: frozen, 2026-11-25.

2026-12-05 local WP-18 MCP consent duration & per-chat spend ceiling: desktop HUD `McpPanel` and `GET /api/admin/mcp` surface per-tool price status (`metered`, `free`, `unknown`) and optional `max_chat_spend_usd`, while `MCPServer` enforces fail-closed one-use (`once`) vs conversation-bound (`session`) runtime consent grants (cleared on disconnect/reopen) and atomic per-chat spend reservations with secret-redacted audit entries. Mobile: frozen, 2026-11-25.

2026-12-05 local WP-18 portable chat recovery: v2 portable transcript exports (`GET /sessions/{id}/transcript?transfer=true`) and single-chat restore (`POST /sessions/import`, desktop HUD `SessionRestore` / `SessionsPanel` and `nerva sessions restore`) preserve optional `archive_origin` (`manual`, `auto_idle`, `imported`), resolve optional `project_id` against local Workshop boards (attaching when present and detaching cleanly when absent), and surface unopened restored/continued SQLite seeds in owner-only `POST /sessions/search` before opening and across hub restarts. Mobile: frozen, 2026-11-25.

2026-12-05 local WP-18 procedure portability, local cache usage & Workshop keyboard skip link: desktop HUD `.procedure.json` transfer and `GET /api/skills/procedures/revision` surface separable `prior_hashes`, `source_files`, and `runtime_dependencies`; `turn_usage` reports inclusive LM Studio/Ollama `cache_hit` tokens; and desktop `/v2/workshop` adds a focusable `Skip to board` link above multi-board chip selectors targeting `#workshop-canvas`. Mobile: frozen, 2026-11-25.

2026-12-06 local F40 runtime settings refresh, Windows `/debug` private report, Workspace `error_reason` persistence & unbounded seed search: `locked_settings_write` refreshes `orch.load_runtime_settings()` immediately before the 15s watcher tick, `/debug` saves owner-private SDDL-hardened diagnostic reports on native Windows NTFS, Workspace `messages` (`_SCHEMA_V8`) persists `error_reason` across reloads so saved failed turns explain specific causes (`thinking_exhausted`, `no_local_model`, `data_policy_unacknowledged`), and `POST /sessions/search` scans past 200 unopened SQLite seeds without duplicate hits. Mobile: frozen, 2026-11-25.

2026-12-06 local F41 WriteBack multi-account/`return_to` HTTP/HUD wiring, MCP runtime consent routes & Kanban dashboard adapters: `POST /api/integrations/writeback` and desktop `WritebackDigestPanel` forward optional `account_id` and `return_to` (`client_id`/`session_id`); `POST /api/admin/mcp`, `POST/DELETE /api/admin/mcp/{name}/consent`, and desktop `McpPanel` wire `require_tool_consent`, `max_chat_spend_usd`, `tool_costs`, and `once`/`session` consent grant/revoke controls; and `agents/core/kanban/dashboard_api.py` replaces HTTP 503 stubs with scoped `archive_safe` board export/import (`POST /api/kanban/boards/{slug}/export`, `POST /api/kanban/boards/import`), atomic parent-reopen descendant invalidation, read-only `POST /api/kanban/dispatch?dry_run=true` previews, and `/api/kanban/config`, `/api/kanban/orchestration`, and `/api/kanban/model-options`. Mobile: frozen, 2026-11-25.

2026-12-06 local F44 Kanban CLI transfer, dry-run dispatch & Nerva CLI diagnostic hints: `nerva kanban boards export`, `nerva kanban boards import` (with collision suffixing and running-task parking), and `nerva kanban dispatch --dry-run` share `agents/core/kanban/transfer.py` and `dispatcher.preview_board()` with the HTTP surface, and CLI/diagnostic hints emit `nerva kanban` / `nerva project`. Mobile: frozen, 2026-11-25.

2026-12-07 local F52 durable Chat image attachment retention & explicit delete (`B01`): persistent `ConversationMemory` stores owner-reviewed active image handles under `data_root()/composer_vision` (`0o700`/`0o600`, 7-day TTL, 64 MiB cap) across hub restarts and session resumes without writing image bytes into conversation snapshots, integrates TTL expiry and forget-me erasure in `retention.py` and `data_purge.py`, and exposes owner-only `DELETE /api/vlm/composer/active-images/{handle}` and `DELETE /api/vlm/composer/active-images` wired in desktop HUD `ComposerImages` (`Saved locally` / `Salvat local`, single `Delete` / `Șterge`, and `Clear saved images` / `Șterge imaginile salvate`). Mobile: frozen, 2026-11-25.

2026-12-07 local F53 HUD Jobs Unread Results Inbox & `"Continue in Chat"` (`HX-13`): `JobOutputs` tracks bounded per-run `job_run_inbox` read state (`read_at`) and `continued_session_id` across restarts without resuming paused schedules; admin `GET /api/jobs` adds `unread_inbox_count`, and admin `GET /api/jobs/inbox`, `POST /api/jobs/inbox/{run_id}/read`, and `POST /api/jobs/inbox/{run_id}/continue` seed or reuse a private cited conversation for `agent` runs (refusing `script` / non-agent runs with HTTP `409`), wired in EN/RO in desktop HUD `JobsPanel`. Mobile: frozen, 2026-11-25.

2026-12-23 job delivery targets (H146, H199, H449): the desktop job editor ticks the channels the hub reports in `GET /api/jobs/doctor` (`delivery_targets`), and `nerva jobs create|edit --deliver` takes the same names. mobile: frozen, 2026-11-25
2026-12-23 H072 background work from chat: `/bg` with its reply in the owner's Telegram DM, `/agents`, and one notice for finished background sub-agents. mobile: frozen, 2026-11-25

2026-12-24 agent run history: `GET /api/agents/history` gives what the runs cost and how many have no known price, and the desktop shows both. mobile: frozen, 2026-11-25
2026-12-23 local H035/H493 credential boundary: `security.credential_bindings`, `security.refuse_raw_child_keys` and `security.raw_key_servers` in the admin settings, and `credential_boundary` in `GET /api/admin/network/calls` shown by the desktop HUD network monitor (bound keys, their addresses, MCP servers that hold a real key or were not started because they would). Mobile: frozen, 2026-11-25.
2026-12-23 local H076 runtime choices: `/model`, `/reasoning` and `/personality --once` set the model, effort and personality of one message or one conversation, and `/model` alone shows what is in force; per-channel choices are the setting `llm.channel_overrides`. mobile: frozen, 2026-11-25.

2026-12-24 H268 / H632 configuration by name: desktop Settings → Configuration and `nerva config set|unset|reload|effective|map` change one key, channel value, variable or setting, say whether it needs a restart, and show where every value and persona file comes from. mobile: frozen, 2026-11-25
2026-12-24 kernel evidence: `GET /api/metrics/kernel` adds `evidence` (days in a row that count towards making the kernel the default), and the desktop Kernel Metrics panel shows it with both switches, what went around the kernel and whole denial reasons. mobile: frozen, 2026-11-25
2026-12-24 Howard's imports: the owner sets the names chat exports use for them (`memory.export_owner_names` in /admin), and /admin and the desktop Provenance panel show how many messages the last import read and how many are the owner's. mobile: frozen, 2026-11-25.
2026-12-23 local H547/H618 MCP negotiation and client tokens: the desktop MCP panel shows the agreed protocol version, and lists and revokes the tokens issued to MCP clients. Mobile: frozen, 2026-11-25.
2026-12-23 local H036/H250 named profile management: `nerva profile describe`, `rename`, `export`, `import` and `delete` run only in the terminal of the computer that holds the profiles. mobile: frozen, 2026-11-25.
2026-12-23 local H029/H150/H205 MCP server management: desktop HUD `McpPanel` and `nerva mcp list|add|test|edit|connect|refresh|tools|logs|revoke|remove|logout` test, edit, reconnect, refresh the tools of, read the masked failures of and revoke one MCP server over `/api/admin/mcp`, each failure under its class (auth, configuration, outage). mobile: frozen, 2026-11-25.
2026-12-23 H436 / H437 history search: `nerva sessions search` pages message text from the terminal through `POST /sessions/search`, and the model's `session_search` tool lists, reads and scrolls conversations. mobile: frozen, 2026-11-25
2026-12-23 ordered fallback models across providers (H374, H031): `GET` and `PUT /api/admin/local-fallbacks` accept cloud rows, and `GET` and `PUT /api/admin/llm/builtin-models` back `nerva model --pick`. Desktop Model Setup and the CLI edit the order. Mobile: frozen, 2026-11-25.
2026-12-24 H606/H635 rests of failed models and fallback lists per background task: `GET/PUT /api/admin/local-fallbacks?task=` and `DELETE /api/admin/local-fallbacks/rests`, desktop Model Setup and `nerva config fallbacks`. Mobile: frozen, 2026-11-25.
2026-12-23 H144/H379 Model Panel: desktop `ModelPanel` edits main, background and ensemble model roles with per-model usage, and owner `GET/PUT /api/model/auxiliary` chooses an acknowledged cloud route per background task. Mobile: frozen, 2026-11-25.
2026-12-24 H141 delete, restore and import several chats: `POST /sessions/prune/review`, `POST /sessions/prune`, `GET /sessions/deleted` and `POST /sessions/deleted/{set_id}/restore`, used by the desktop Sessions panel and `nerva sessions prune|undelete`. mobile: frozen, 2026-11-25

2026-12-24 GitHub pull request reviews from a webhook (H648): the desktop WEBHOOKS card and `nerva webhook subscribe --deliver github_review --repo OWNER/NAME` set up a hook that drafts a review of each pull request; the draft waits in the Decision Inbox and nothing is posted without approval. mobile: frozen, 2026-11-25
2026-12-24 H458 ready-made automations: `/blueprint` and `/suggestions` in chat, a link that fills in the desktop job form, suggested automations accepted once. mobile: frozen, 2026-11-25
2026-12-24 H645 network lists for programs: `security.child_network_hosts` and `security.child_network_open` in the admin settings, and `child_network` in `GET /api/admin/network/calls`, shown by the desktop network monitor. mobile: frozen, 2026-11-25
2026-12-24 desktop only: the Comms page shows a channel thread's messages in full, with what Nerva sent to the chat, before a reply, and the Console's secret, prompt A/B, prompt commit and Data Space forms say why the hub refused and keep what was typed. mobile: frozen, 2026-11-25.
2026-12-24 local H348 umbrella skills: a consolidation moves jobs, bundles and related skills to the umbrella or keeps the skill active; the desktop Decision Inbox lists applied consolidations, undoes one and retires what stayed. mobile: frozen, 2026-11-25.

2026-12-23 H203/H641 profile scope and profile files: every desktop HUD page (Glance and the floating window too) shows `Applies to` / `Se aplică la` when there is more than one profile, every HUD write and chat turn names that profile (`X-Nerva-Profile`), and Settings has `Export or import a profile` / `Exportă sau importă un profil` (`GET /api/profile-scope`, `GET /api/admin/profile-bundle`, `POST /api/admin/profile-bundle/preview`, `POST /api/admin/profile-bundle/import`). Mobile: frozen, 2026-11-25.

2026-12-24 H158/H208 provider connections: the desktop Integrations page shows the models in use, proves with one test message that a model uses its saved key or address (`POST /api/admin/integrations/proof`), sets the local server addresses (`PUT /api/admin/integrations/local`), takes the owner's own Google, Spotify or Nous app (`PUT`/`DELETE /api/admin/integrations/apps/{service}`) and disconnects Google and Spotify (`POST /api/oauth/{service}/disconnect`). mobile: frozen, 2026-11-25

**2026-12-24 (H604):** Trust → Skill curator marks a damaged archive and offers its deletion instead of a restore, and says when the hub stopped in the middle of a restore. mobile: frozen, 2026-11-25.
2026-12-23 local H424/H443/H488 memory write review: with `memory.write_approval` on, graph edits, consolidation, folder and Drive indexing, new message exports, notes for the vault, situation awareness, the nightly reflection and the names a chat turn mentions wait for the owner like model memory writes; captured text and untrusted conversations wait whatever the switch says. Decided in the desktop Long-Term Memory panel, `/memory` and `nerva memory pending|approve|reject|approval`. Mobile: frozen, 2026-11-25.
**2026-12-24 (AUD-18):** the plugin list shows FAILED, with the reason, for a plugin that could not start. mobile: frozen, 2026-11-25.

**2026-12-24 (AUD-15, AUD-18, TASK-4):** the console gives up a read after 30 seconds, asks again within seconds after the hub was away, and takes another user token on the page when the hub refused the last one. mobile: frozen, 2026-11-25.
**2026-12-24 (AUD-18):** the memory page's search card says when the embedding model's vectors do not fit the store, and what to set. mobile: frozen, 2026-11-25.
2026-12-24 screen shortcut (T-0.65): one rebindable key in the desktop HUD opens the browser's screen picker, sends the picture to the local vision model and shows the answer over the page. mobile: frozen, 2026-11-25.
2026-12-24 bank export and health source: the desktop Finance page lists the owner's bank accounts from admin `GET /api/finance/accounts` (masked numbers, or the reason the export cannot be read), and the Health page says live only after the Apple Health bridge answered. mobile: frozen, 2026-11-25

2026-12-24 SW-01/SW-06 daily trial: `nerva trial record|return-path|remove|list|report` keeps the owner's trial results in the selected profile's folder and applies the roadmap's rule to them. Command line only, no route and no screen. mobile: frozen, 2026-11-25
2026-12-24 H260 an agent's own model and on/off switch, for every surface or one: `PUT /api/admin/agents/{id}` keeps it across restarts and `GET /api/admin/agents/{id}/config` shows each surface's value and what it inherits, in the desktop's agent dossier and `nerva agents config`. mobile: frozen, 2026-11-25.
2026-12-24 MCP servers started at their first use (H556): Console, MCP Servers says that a server starts at its next use, or why a failing one is down and when it is tried again. mobile: frozen, 2026-11-25
2026-12-23 transcript coverage (`H317`): desktop search and Console → Sessions find and page through every kept message of a long conversation. mobile: frozen, 2026-11-25
2026-12-23 who said what (`H435`): the owner's session list names who spoke on which surface and keeps website visitors, webhooks and foreign MCP clients in a view of their own, and people on the user token keep to conversations of their own (`memory.guest_conversations`). mobile: frozen, 2026-11-25
2026-12-24 H147 the Skills page of the desktop Console: find, open, edit, create, uninstall and update skills, preview and scan one before its install, and configure the toolsets (`GET /api/skills/installed`, `GET /api/skills/updates`, `POST /api/skills/taps/preview`, `GET /api/tools/toolsets`). mobile: frozen, 2026-11-25
2026-12-23 H332 skill package check: desktop Marketplace, Marketplace Admin and Pending skills show what the install-time scan found in a skill package, and whether it is refused or held for review; the Decision Inbox shows the same beside a proposed skill batch or change (`GET /api/skills/install-scans`, `scan` in the install and preview answers). Mobile: frozen, 2026-11-25.

**2026-12-24 (Howard's model):** `/admin` and the desktop settings choose the Ollama model that answers as Howard (`llm.howard_model`); when it is not installed another local model answers and a note under the reply says so. mobile: frozen, 2026-11-25.
2026-12-24 H445 memory map: `GET /api/learning/graph` gives entities, the facts it keeps and the skills in one payload, oldest first; the desktop map edits, forgets and archives a learned entry by its id. mobile: frozen, 2026-11-25.
**2026-12-24 (D13):** Runtime details shows the hub's port, process and who started it, and the session list names the process that holds a live session. mobile: frozen, 2026-11-25.
2026-12-24 local H548/H549/H355 reviewed MCP installs: the desktop MCP panel and `nerva mcp install|add|choose` list a server's tools, their cost in the prompt and what the scan refuses before anything is saved, and install only the chosen ones. mobile: frozen, 2026-11-25.
2026-12-24 local H066/H192 file edits without asking for a while: the desktop composer's Options asks for it, and the frame shows the folder, the chat, the time left and Stop on every page, as Glance and the floating window do (`/api/permissions/chat-edits`). mobile: frozen, 2026-11-25
2026-12-24 H482 command rules: the desktop Permissions panel and `nerva approvals suggest|rules|allow|revoke` show the terminal commands that run without asking, propose narrow ones from the owner's own approvals, and file a card for one (`/api/permissions/command-rules`). mobile: frozen, 2026-11-25
2026-12-24 H343 project skills: the desktop Pending Skills panel and `nerva skills project` trust a project's own skills and approve one, and show why an installed skill is held after its files changed (`/api/skill-projects`). mobile: frozen, 2026-11-25
2026-12-24 provider key pools (H033, H372): the desktop CLOUD AUTH PROFILES panel and `nerva auth list|status|add|remove|reset|strategy|logout` show each provider's keys with why one rests, and add, remove or reorder them over the admin `/api/llm/auth-profiles…` routes. mobile: frozen, 2026-11-25
**2026-12-24 (P4 export packs):** the desktop Creative panel makes the YouTube, Instagram and README files from one approved video, and refuses a file that does not fit its pack. mobile: frozen, 2026-11-25.
2026-12-24 tool calls in a chat room (D18): the desktop Rooms panel shows which agent, or which child of it, completed which tool, the outcome and a masked summary without the arguments (`GET /api/rooms/{id}/history`). mobile: frozen, 2026-11-25

**2026-12-24 (SW-02):** Long-Term Memory lists each fact that `nerva import` queued, with the file it came from, to approve or reject (`GET /api/memory/proposals`, `imported` and `imports` in the answer). mobile: frozen, 2026-11-25.

**2026-12-24, tool offer cost (H664)** — mobile: frozen, 2026-11-25. The Inspector panel shows about how many
tokens each offered tool's definition costs, and the whole offer.
2026-12-24 SW-05 a copy to try schedules on: `nerva backup restore-clone ARCHIVE --profile NAME` makes a new profile with every job paused and without channel keys or the owner chat. Command line only, no route and no screen. mobile: frozen, 2026-11-25
2026-12-24 local H345 skill sharing: desktop HUD device sync panel and `nerva sync` offer a skill to the owner's other hubs or an organisation's mirror, and review, approve or reject what was offered here. mobile: frozen, 2026-11-25.
2026-12-24 H155 profile management: the desktop Profiles screen lists and changes the jobs, skills and sessions of any running profile on this computer. mobile: frozen, 2026-11-25.
2026-12-24 browser run recording: the desktop Operator panel asks for a video of one approved browser run, and lists, plays and deletes the kept ones (`GET /api/browser/recordings`, `GET|DELETE /api/browser/recordings/{name}`). mobile: frozen, 2026-11-25.
2026-12-24 agent readiness (D12): each card on the desktop Agents page says whether the agent can answer, names the machine, key, engine or model that is missing or that its last turn failed, and links to the page that fixes it (`readiness` in `GET /api/agents`). mobile: frozen, 2026-11-25

2026-12-24 security posture (H500): the desktop Posture panel lists each known-compromised release found in the hub's packages, an MCP server's command or an extension, with its steps, and stops its start-up warning (`POST /api/security/advisories/ack`). mobile: frozen, 2026-11-25.
2026-12-24 H155 profile management: the desktop Profiles screen lists and changes the jobs, skills and sessions of any running profile on this computer. mobile: frozen, 2026-11-25.
**2026-12-24 (H045, H605):** the desktop Consolidate panel corrects and deletes what Qdrant keeps, as it does for SQLite, and each row says where the memory came from and when it was saved; Memory Write names the store that waits for a restart. mobile: frozen, 2026-11-25.
2026-12-24 workbook formulas: a chat or Canvas table with calculable formulas offers "Download Excel with formulas" on the desktop next to the plain Excel download (`formulas` in `POST /api/canvas/export`), and the Workshop table and Excel editor accept powers, brackets, medians and rankings. mobile: frozen, 2026-11-25.

**2026-12-24 (H337):** the desktop Skills Import panel marks the upstream procedures Nerva recommends and says why one is not offered; an excluded one cannot be installed (`GET /skills/imported`, `GET /skills/hermes/catalog`). mobile: frozen, 2026-11-25.

**2026-12-24 (H425):** the desktop removal review and its approval card list the situations, timeline facts and search copies that go with a tracked memory. mobile: frozen, 2026-11-25.
2026-12-24 local H345 skill sharing: desktop HUD device sync panel and `nerva sync` offer a skill to the owner's other hubs or an organisation's mirror, and review, approve or reject what was offered here. mobile: frozen, 2026-11-25.

**2026-12-24 (H403):** every desktop page says when a background review finished, what it did and in which conversation, until the owner dismisses it (`GET /api/learning/review-notices`, `POST /api/learning/review-notices/{id}/read`). mobile: frozen, 2026-11-25.
2026-12-24 changed checkouts of a chat (D05): the desktop Sessions preview lists the Git checkouts and branches a conversation and its sub-agents changed, with what is there now, and opens Code Review on that folder (`GET /sessions/{session_id}/checkouts`). mobile: frozen, 2026-11-25
**2026-12-24 (SW-02, switched off):** the MCP panel marks a server that `nerva import` brought from Hermes and says how to turn it on (`imported` in `GET /api/admin/mcp`); an imported schedule is a paused job in the Jobs panel. mobile: frozen, 2026-11-25.

2026-12-24 weekly review: the Weekly review automation hands its agent the week's tasks from the board and the approval queue, sorted into completed, carried over, blocked and next actions. mobile: frozen, 2026-11-25.
2026-12-24 approval floors (H484): the desktop Rooms panel sets the least a room asks (`POST /api/rooms/{id}/approval-mode`), and an approval card names the room, hub or administrator policy that made it wait. mobile: frozen, 2026-11-25.
2026-12-24 sub-agents that wait for an approval (H491): the desktop Sub-agents panel shows which request a sub-agent waits for and can end the wait (`waiting` and `pending_approvals` in `GET /api/subagents`). mobile: frozen, 2026-11-25.
2026-12-24 task mediation check (DRA-59): `nerva doctor` says in the row `task_mediation` whether `JARVIS_TASK_MEDIATION=enforce` would work on this install, and the hub warns at start when the Action Kernel it needs is off; no route or screen. mobile: frozen, 2026-11-25.
**2026-12-24 (D08):** the desktop MCP panel shows beside each server its origin, granted scopes, signed-in account, health with the last failure, price and revoke (`oauth.account` and `last_failure` in `GET /api/admin/mcp`). mobile: frozen, 2026-11-25.
**2026-12-24 (H481, H483):** a card for a terminal command names what the command would do and whether it can be undone, on the Docket, the Decision Inbox, Telegram and `nerva approvals list` (`command_risk` in `GET /autonomy/approvals` and `GET /autonomy/tasks`). mobile: frozen, 2026-11-25.

2026-12-24 tasks from a document: Workshop → Review meeting notes or a document suggests the obligations of a pasted policy or memo, each with its source sentence, line and page (`source: "document"` on `POST /api/workshop/transcript/preview`). mobile: frozen, 2026-11-25.
**2026-12-24 (H289, H431, H432, H600):** the desktop **Remember for search** page lists the places search memory can be kept and moves it from one to another (`GET /api/memory/providers`, `POST /api/memory/provider/move`, admin). It also takes back the owner's yes to a service on another computer (the `memory.provider_consent` setting). mobile: frozen, 2026-11-25.
2026-12-24 changed functions in a review: the desktop Code Review panel lists, for each changed Python file, the functions and classes whose text differs, and the calls from one changed function to another with what they pass (`functions` and `data_flow` in `GET /api/code-review/diff`). mobile: frozen, 2026-11-25.
2026-12-24 coach cards: the desktop Coach panel makes a question card from a fact, grades a typed answer, and exports and imports the deck with its due dates (`POST /api/coach/card`, `POST /api/coach/answer`). mobile: frozen, 2026-11-25.

2026-12-24 (SW-03): desktop Chat attaches .txt, .md and .csv files, offers **Ask again** and Model setup under a question no model answered, and names the attachments an encrypted draft copy could not keep. mobile: frozen, 2026-11-25.
**2026-12-24 (H207):** the desktop **Settings** page finds a field by any words of its name, opens at the one its address names (`#setting=category.key`) and names what a save stored. mobile: frozen, 2026-11-25.
**2026-12-24 (H434):** the desktop **Context meter** names the context engine in use and what it does with the older messages (`engine` in `GET /sessions/{session_id}/context`); the choice is on the Settings page (`memory.context_engine`). mobile: frozen, 2026-11-25.
**2026-12-24 (H634):** the desktop Local Models panel measures an installed local model on the hub's computer (context that works, memory, speed), marks an unsafe one and says why it is refused (`GET`, `POST`, `DELETE /api/models/local/measure`). mobile: frozen, 2026-11-25.
**2026-12-24 (SW-02, exact restore):** the Backup panel and `nerva backup restore --exact` can also remove the files made since a backup; the approval card says how many and names the first ones (`exact` in `POST /api/admin/backup/restore`). mobile: frozen, 2026-11-25.
**2026-12-24 (H210):** the desktop HUD names a full disk, a missing answer or a refusal in words with details to copy, and a page that breaks or does not start reloads itself at most twice in five minutes, then says why. mobile: frozen, 2026-11-25.
**2026-12-24 (H244):** an agent's desktop page shows the picture the owner gave it, the folder of its persona and its skill count (`picture`, `path`, `description`, `skill_count` in `GET /api/agents`; `GET /api/agents/{id}/picture`, `PUT`/`DELETE /api/admin/agents/{id}/picture`, admin). mobile: frozen, 2026-11-25.
**2026-12-24 (H349):** the desktop **Device sync** panel shows for each installed skill whether the next push takes it, why, and its counts, and can send the used ones (`skill_decisions` in `GET /api/sync`, `PUT /api/sync/used-skills`, admin). mobile: frozen, 2026-11-25.
**2026-12-24 (storyboard):** the desktop Creative panel plans a storyboard from the scenes of a brief: their order, their times and their captions per language (`scenes` in `POST /api/creative/plan`). mobile: frozen, 2026-11-25.
**2026-12-24 (H685):** exporting and importing a Kanban board on the desktop page names the archive, the new board and what waits there (`archive`, `board`, `renamed`, `held`, `warnings` in the answers of `POST /api/kanban/boards/{slug}/export` and `/import`). mobile: frozen, 2026-11-25.
**2026-12-24 (H693):** the desktop **Search saved messages** window says when the search index was damaged, is still being filled or cannot be used, and that the matches then come from the saved conversations (`index` in `POST /sessions/search`). mobile: frozen, 2026-11-25.
**2026-12-24 (H647):** the desktop Marketplace and Pending Skills pages say what a skill package may do or needs (`privileges`, `added_privileges`, `changed_code` in `install-preview`, `privileges` in `GET /api/skills/pending/{name}`), and a ZIP is read with `POST /api/skills/marketplace/zip-preview` (admin) before it can be installed. mobile: frozen, 2026-11-25.
**2026-12-24 (SW-04):** the desktop MCP page and `nerva mcp add|edit --ask-before-changes` turn on asking before each tool that can make changes (`require_tool_consent` in `POST /api/admin/mcp/reviews` and `PATCH /api/admin/mcp/{name}`, both already there). mobile: frozen, 2026-11-25.
**2026-12-24 (media approval):** a present or a restore from the desktop **Media Director** panel waits as a card on the Decisions page and runs once when it is approved (`task_id` in the answers of `POST /api/media/present` and `POST /api/media/restore/{device_id}`). mobile: frozen, 2026-11-25.
**2026-12-24 (H498):** the desktop **Agents** panel names what an administrator pinned for an agent, and the file (`managed` in `GET /api/admin/agents/{id}/config`). mobile: frozen, 2026-11-25.
**2026-12-24 (H455):** the desktop job editor offers the chat that asked and every connected channel (`delivery_routes` in `GET /api/jobs/doctor`), and a delivery names its place and why it was chosen (`requested`, `resolved_from`, `route` in `GET /api/jobs/deliveries`). mobile: frozen, 2026-11-25.
**2026-12-24 (H319):** the agent can also suggest a resume, one run now or the removal of a scheduled job; the owner decides in the desktop **Scheduled jobs** panel (`operation_proposals` in `GET /api/jobs`, `resume`, `remove` and `run` in `POST /api/jobs/proposals/{id}`, admin). mobile: frozen, 2026-11-25.
**2026-12-24 (GAP-0):** the desktop first-run window and Onboarding page open each first-run step and record that it was opened, and Observe says how long the first accepted action took or has been awaited (`activation` in `GET /api/metrics/north-star`). mobile: frozen, 2026-11-25.
**2026-12-24 (H460):** a `/loop` wakeup answers in the Telegram topic it was set in, and a desktop chat's wakeup marks the conversation unread in **Background work**. mobile: frozen, 2026-11-25.
**2026-12-24 (H074):** `/blueprint` asks for each value in a chat, and `/suggestions` lists, accepts and dismisses what an agent proposed; the desktop **Scheduled jobs** panel says whether a proposal's result is delivered (`deliver` in `proposals` of `GET /api/jobs`). mobile: frozen, 2026-11-25.
**2026-12-24 (H284):** every date on the desktop pages is written in the hub's `general.timezone` (`timezone` in `GET /dashboard`) and the page's language, and Settings offers the zone names. mobile: frozen, 2026-11-25.
**2026-12-24 (learning state):** the desktop **Self-improvement** and **Cognition** pages say whether the learning loop is on, when it last reviewed a turn and why the last one was not reviewed (`cognition` in `GET /api/self-improvement/status`, `last_outcome`, `last_review_at` and `daily_budget` under `review` in `GET /api/cognition/learning`). mobile: frozen, 2026-11-25.
**2026-12-24 (H360):** the desktop **Integrations** panel tries a cloud provider and model before it is chosen (`POST /api/admin/integrations/{entry_id}/try`, admin; `nerva model --try` in a terminal). mobile: frozen, 2026-11-25.
**2026-12-24 (H563):** the desktop **Mesh peers** panel shows the address at which peers reach this hub and why (`listener` in `GET /api/a2a/peers`). mobile: frozen, 2026-11-25.
**2026-12-24 (H359, H680):** the desktop **Integrations** panel finds a model by name across providers (`GET /api/llm/catalog`, `POST /api/llm/catalog/refresh`, admin) and offers Ramp Router and Tencent TokenPlan once a key is saved. mobile: frozen, 2026-11-25.
**2026-12-28 (H138, H185):** the desktop page **Terminal** runs approved commands with their output as it comes, typing, tabs and a size, and finds them again after a reload (`/api/terminal/*`). mobile: frozen, 2026-11-25.
**2026-12-24 (H302):** the desktop page **Background programs** lists what an approved command left running, reads its output, stops it and asks for it again (`/api/processes`). mobile: frozen, 2026-11-25.

**2026-12-28 (H588):** the same page shows a program that runs on a machine declared for SSH, goes on with its output after a break, and says when its machine does not answer. mobile: frozen, 2026-11-25.
**2026-12-24 (H073):** Company Room lists the goals that repeat and pauses, resumes or ends one; a goal is proposed with the time it comes back. mobile: frozen, 2026-11-25.
**2026-12-24 (H364):** the desktop composer and `nerva chat --model/--provider` choose a model for one message (`model` and `provider` in `POST /chat`, `POST /chat/stream` and the cloud-history preview; `GET /api/chat/models`, owner). mobile: frozen, 2026-11-25.
**2026-12-24 (H377):** the desktop **Integrations** panel shows each cloud provider's models with price and abilities (`model_facts`, `chosen_model` in `GET /api/admin/integrations`; `POST /api/admin/integrations/{entry_id}/models`), chooses the Gemini and Claude model there too, and asks the provider whether it has the chosen model (`model` in `POST …/test`); `nerva model` does the same. mobile: frozen, 2026-11-25.
**2026-12-24 (H081):** a chat reply that a crash or an outage cut off is sent again, and the desktop **Delivery receipts** say how many wait and for how long (`kept` on a row and `resend` in `GET /api/channels/deliveries`). The mobile receipts screen still says that automatic resend is off, that no message bodies are stored and that receipts never trigger redelivery; correct those three sentences when the freeze ends. mobile: frozen, 2026-11-25.
**2026-12-24 (H438, H218):** the desktop **Sessions** panel deletes or archives chats by the shared filter, counts them (`POST /sessions/find`, `POST /sessions/stats`, admin), asks for an approval to erase the copies of a delete (`POST /sessions/deleted/{set_id}/purge`) and sets the automatic archive and the default project folder (`GET /sessions/defaults`); `nerva sessions list|pinned|stats|archive|delete` and `/sessions find|stats|pin|archive` in chat do the same. mobile: frozen, 2026-11-25.
**2026-12-24 (H642):** the desktop **Move in** page reads what Hermes, OpenClaw, Claude Code or Codex keeps on this computer, brings the ticked lines over waiting for approval, and undoes an import (`GET /api/admin/migration/sources` and `/runs`, `POST /api/admin/migration/plan`, `/apply` and `/runs/{id}/undo`, admin). mobile: frozen, 2026-11-25.
**2026-12-24 (H459):** the Jobs page says what starts the hub for its next job while it is not running, and when. mobile: frozen, 2026-11-25.
**2026-12-24 (H159):** another device signs in to the desktop page with a one-time code (`POST /api/auth/code`, admin; `code` in `POST /api/auth/login`) or with the owner's account at an identity provider (`GET /api/auth/providers`, `POST /api/auth/oidc/start`, `GET /api/auth/oidc/callback`), and its live connections open with single-use tickets. mobile: frozen, 2026-11-25.
**2026-12-24 (H362):** a reply that uses tools on a cloud model appears while the model writes it, in every client of `POST /chat/stream`; the event format is unchanged. mobile: frozen, 2026-11-25.
**2026-12-24 (H187):** the desktop **Integrations** panel says where the key to the stored secrets is, moves it into the computer's keychain and back, and moves keys out of `.env` (`GET /api/admin/stored-secrets`, `PUT /api/admin/stored-secrets/key-place`, `POST /api/admin/stored-secrets/move`, owner). mobile: frozen, 2026-11-25.
**2026-12-24 (H352):** the desktop **Marketplace** offers an approved skill to a GitHub repository by pull request, shows what the repository decided and takes it back (`/api/skills/publishing`, admin; `nerva skills publish`). mobile: frozen, 2026-11-25.
**2026-12-24 (H107, H109):** a Telegram reply carries files (photo, video, voice note, document), voice notes carry their length, and `channels.max_inbound_voice_seconds` limits a received one. mobile: frozen, 2026-11-25.
**2026-12-24 (H394):** a turn that got no answer says why, what helps and where to pay under the desktop reply, in the owner's Telegram chat and in `nerva chat` (`outcome.failure` in `POST /chat` and the end event of `POST /chat/stream`). mobile: frozen, 2026-11-25.
**2026-12-24 (H245):** the desktop **Remote Members** page invites another hub to keep a copy of a room or stand in for it, and shows how the copy stands (`PUT /api/room-peers/links/{id}/follow`, `POST …/sync`, admin); the **Rooms** page renames a room, stops an answer and asks again (`PATCH /api/rooms/{id}`, `POST /api/rooms/{id}/stop|retry`, user). mobile: frozen, 2026-11-25.
**2026-12-24 (H085):** the desktop **Remote Members** page gives a chat of this hub's bot to another hub, hands a conversation over and takes it back (`PUT /api/room-peers/links/{id}/chats`, `GET|POST /api/room-peers/conversations`, `POST …/{id}/back`, admin). mobile: frozen, 2026-11-25.
**2026-12-28 (H658):** the desktop **Remote Members** page opens a room of another hub: what is said there since this hub joined, and a line to write in (`GET|POST /api/room-peers/links/{id}/messages`, admin; `nerva rooms read|say`). mobile: frozen, 2026-11-25.
**2026-12-28 (H475):** the **Rooms** page says why a room that another hub may have taken over takes no message, and takes a room over from a silent hub only on the owner's word that it is off (`holder_off` in `POST /api/rooms/{id}/promote`, `standing` in `GET …/replica-state`); **Remote Members** sets how long the silence has to be (`wait_seconds` in `PUT /api/room-peers/links/{id}/follow`, admin). mobile: frozen, 2026-11-25.
**2026-12-24 (H342):** **Skill setup** on the desktop lists the scripts of a skill, says what each is given and runs one in the closed sandbox (`GET /api/skills/scripts/{name}`, `POST /api/skills/scripts/{name}/run`, admin; the `skill_run` tool for an agent). mobile: frozen, 2026-11-25.
**2026-12-24 (H108):** a Telegram video note, GIF, audio file and the owner's location are read, a file over the size limit is refused with the limit, and a video is described from its beginning to its end. mobile: frozen, 2026-11-25.
**2026-12-24 (H335):** the desktop **Skills** page asks for a website, a SKILL.md address, a skills.sh or a ClawHub skill as a source, searches those two registries (`POST /api/skills/registries/search`, owner), and shows what each installed skill is locked to (`GET /api/skills/lock`, owner). mobile: frozen, 2026-11-25.
**2026-12-24 (H370):** **Daily spend** lists the requests to each cloud provider at its own counts, what is not confirmed and what the daily limit has set aside, and asks OpenRouter for the day's charge (`GET /api/llm/daily-spend`, `POST /api/llm/daily-spend/check`, admin). mobile: frozen, 2026-11-25.
**2026-12-24 (H382):** the desktop **Integrations** panel stores the key of a local model server (`lm_studio_key`, `ollama_key` in `PUT /api/admin/integrations/local`), and **Local models** shows the free memory, refuses a load that does not fit and unloads models for it when asked (`make_room` in `POST /api/llm/load`; `memory` in `GET /api/models/local`). mobile: frozen, 2026-11-25.
**2026-12-24 (H366):** the **ChatGPT plan** row of **Integrations** names the signed-in account and says when the sign-in has ended; the chat renews it by itself (`GET /api/admin/chatgpt-plan`, owner). mobile: frozen, 2026-11-25.
**2026-12-24 (H246, H121, H478, H562, H038):** the desktop **A2A approval inbox** lets an agent answer a peer's task, puts it into a chat and sends the owner's answer, asks a peer, sets where a peer is told the outcome, and lists and cancels what was asked of others (`POST /api/a2a/inbox/{id}/decide|take|answer|stop`, `POST /api/a2a/peers/{id}/ask`, `PUT /api/a2a/peers/{id}/callback`, `GET /api/a2a/sent`, `DELETE /api/a2a/sent/{key}`, admin). A task is also a card in Approvals. mobile: frozen, 2026-11-25.
**2026-12-24 (H018, H070):** `nerva send` shows Telegram's receipt and takes a `--key` that keeps a repeated script from sending twice; `nerva channels trial telegram` and **delivery check** in the desktop Channels panel send test messages and files and say what Telegram confirmed (`POST /api/admin/channels/{channel_id}/trial`, admin). mobile: frozen, 2026-11-25.
**2026-12-24 (H427):** with `memory.compression_extract_facts` on, the local model reads older messages for facts before they are compressed, and the facts wait in **Long-Term Memory**. mobile: frozen, 2026-11-25.
**2026-12-24 (H414):** the desktop **MODELS · USAGE** cards show how long each model takes to begin and how fast it writes (`GET /api/models/pace`, admin). mobile: frozen, 2026-11-25.
**2026-12-24 (H480):** `nerva send --attach` and `attachments` in `POST /api/channels/send` (admin) send files to the owner's private Telegram chat from a script. mobile: frozen, 2026-11-25.
**2026-12-24 (H375, H599):** a preset of several models answers one message (`/moa`, `/model moa:<preset>`, `provider: "moa"` in `POST /chat` and `POST /chat/stream`, `committees` in `GET /api/chat/models`), and the `committee` notice says what each model did and cost. mobile: frozen, 2026-11-25.
**2026-12-24 (H246):** the desktop **Browser Broker** page lists the browsers the owner attached with `nerva browser attach`, what runs or waits in each, and takes one over, hands it back, stops its plan and detaches it (`/api/browser/broker/sessions/{id}/takeover|handback|plan/stop`, admin). mobile: frozen, 2026-11-25.
**2026-12-24 (H336):** the desktop **Skills Import** panel reads and installs a Hermes skill that carries code: it is fetched, scanned and waits in Pending Skills (`POST /api/skills/taps/preview`, `POST /api/skills/catalog/install`, admin). mobile: frozen, 2026-11-25.
**2026-12-24 (H281):** the desktop network monitor names the declared proxy, says whether it can read the traffic and marks the requests it carried (`way_out` and `via` of `GET /api/admin/network/calls`, admin). mobile: frozen, 2026-11-25.
**2026-12-24 (H468, H167):** a card in review is sent back with what has to change, reopened or accepted on the desktop board, and taken from its worker with a reason (`POST /api/kanban/tasks/{task_id}/review`, admin; also `nerva kanban request-review|request-changes|reopen-review` and `/kanban`); the local model estimates, specifies and splits a card (`POST /api/kanban/estimate`, `/tasks/{task_id}/estimate|specify|decompose`). mobile: frozen, 2026-11-25.
**2026-12-24 (H619):** the desktop **Skills** page makes a skill from a document for the agents the owner names, shows it whole before it is installed, and withdraws it from every conversation (`/api/skill-documents`, admin). mobile: frozen, 2026-11-25.
**2026-12-24 (H353):** the desktop **Acquisition** page lists the capabilities Nerva generated for itself, shows their source and tests, approves (signed, sandbox-only install) or rejects them, and creates the signing key (`GET /api/acquisition/proposals`, `GET /api/acquisition/proposals/{id}`, `POST /api/acquisition/proposals/{id}/decision`, `POST /api/acquisition/signing-key`, admin). mobile: frozen, 2026-11-25.
**2026-12-24 (H068):** a long Telegram turn says that it still works and, after `/verbose tools`, which tools it uses; an approved reply is written in place. mobile: frozen, 2026-11-25.
**2026-12-24 (H471):** a warning of a stuck card has its buttons on the desktop board, on the card and in the list of the whole board (`POST /api/kanban/tasks/{task_id}/diagnostic-action`, admin; `nerva kanban diagnostics` prints the commands). mobile: frozen, 2026-11-25.
**2026-12-24 (H580):** files an answer hands over stand under it in the desktop chat and in a job's runs, and `nerva chat` saves them (`GET /api/chat/attachments/{file_id}`, owner). mobile: frozen, 2026-11-25.
**2026-12-24 (H421):** the desktop console page **Outside Agents** adds and removes coding agents that are not Nerva's, gives one a task and shows what each run made (`GET /api/outside-agents`, `PUT`/`DELETE /api/outside-agents/{name}`, `POST /api/outside-agents/{name}/run`, `GET /api/outside-agents/runs/{run_id}`, admin). mobile: frozen, 2026-11-25.
**2026-12-24 (H469):** the desktop board routes the cards of a split by what each agent is for, holds them until they are read, plans cards in Triage by itself when that is turned on, and shows the daily limit (`/api/kanban/orchestration`, `POST /api/kanban/tasks/{task_id}/specify|decompose`, admin; also `nerva kanban specify|decompose`). mobile: frozen, 2026-11-25.
**2026-12-24 (H470):** the desktop board makes a swarm of workers, a verifier and a synthesizer and shows where it stands (`POST /api/kanban/swarm`, `GET /api/kanban/swarm/{root}`, admin; also `nerva kanban swarm`). mobile: frozen, 2026-11-25.
**2026-12-24 (H412):** `@url:https://…` puts a web page into a chat message, and a reply shows what a compaction or a page read is doing before the first words (`status` events of `POST /chat/stream`). mobile: frozen, 2026-11-25.
**2026-12-24 (small defects):** the Creative panel says how many inputs, platforms and targets it takes, without naming a line of code. mobile: frozen, 2026-11-25.
**2026-12-24 (H417):** the desktop **Usage and cost** page shows measured insights for a period (`GET /api/analytics/insights`, admin; also `nerva insights`), and a skill is learned with the owner's edits: the local model drafts it (`POST /api/skills/procedures/draft`, admin; also `/learn` and `nerva skills learn`) and it can be changed while it waits for review (`POST /api/skills/pending/{name}/edit`, admin). mobile: frozen, 2026-11-25.
**2026-12-25 (H083, H092, H100):** the Channels panel has a **connection check** beside the delivery check (`POST /api/admin/channels/{channel_id}/trial` with `steps`, admin; `nerva channels trial telegram --all`), and the desktop's foot and `nerva status` name a channel that lost its connection (`gateway.trouble` of `GET /status`). mobile: frozen, 2026-11-25.
**2026-12-25 (H385):** the owner uses his Nous Portal account as a chat model on the desktop **Integrations** page and with `nerva portal`: allow, sign in, choose, try, see what used it, withdraw (`/api/admin/nous-portal/*`, admin). mobile: frozen, 2026-11-25.
**2026-12-28 (H041):** the same row turns web search and page reading through that account on and off, and the proxy for programs on this computer (`GET /api/admin/nous-portal/tools`, `POST /api/admin/nous-portal/tools/{tool}` and `/proxy`, admin; also `nerva portal tools` and `nerva portal proxy`). mobile: frozen, 2026-11-25.
**2026-12-25 (H472):** `/kanban notify-subscribe <card>` in the desktop chat or the owner's Telegram chat tells that conversation how a card goes on, or wakes it when the card ends or stops (`--delivery-mode notify|wake|notify+wake`); the card on the desktop board shows it. mobile: frozen, 2026-11-25.
**2026-12-25 (H111):** the desktop's Channels panel says who is answered in each chat and topic and at what hours, and what was left unanswered (`GET`/`PUT /api/admin/channels/rules`, admin). mobile: frozen, 2026-11-25.
**2026-12-25 (H105):** a Telegram message that takes a while is marked while Nerva works on it and when its turn ends (answered, waiting for a person, not done). mobile: frozen, 2026-11-25.
**2026-12-25 (H520):** the desktop chat takes BMP, TIFF, AVIF and SVG pictures too, and says when the model read smaller copies because its server refused their size. mobile: frozen, 2026-11-25.
**2026-12-25 (H525):** the desktop's Support Voice page lists every voice with what it is and asks for, shows and revokes the consent to one that can sound like a person (`GET/POST /api/permissions/voices`, admin; the voice settings say what the voice of a speech command is). mobile: frozen, 2026-11-25.
**2026-12-25 (H071):** the Channels panel has a **voice check** (`POST /api/admin/channels/{channel_id}/trial` with `steps: ["voice"]`, admin; `nerva channels trial telegram --steps voice`). mobile: frozen, 2026-11-25.
**2026-12-25 (H188, H601):** a Google or Spotify sign-in begins with `POST /api/oauth/{service}/connect` (admin; also `nerva accounts connect`) and the desktop rows wait for its outcome; `nerva accounts test-spotify` checks playback on a device. mobile: frozen, 2026-11-25.
**2026-12-25 (GAP-0):** the desktop's first-run window proposes one harmless action, the Morning brief; a yes runs it once and shows the result, its audit entry and the time since installation (`GET`/`POST /api/onboarding/first-yes`, admin). mobile: frozen, 2026-11-25.
**2026-12-25 (H581):** a board card that was parked until a date is asked for on its date on every board, and when something on the card is in the way its history says what; `nerva kanban watch` and `nerva kanban tail <card>` follow a board in the terminal (`GET /api/kanban/events`, admin; the desktop board has the socket of that address). mobile: frozen, 2026-11-25.
**2026-12-25 (H106):** `/model` in the owner's Telegram chat shows the models to tap, and a tap sets the one that answers that conversation. mobile: frozen, 2026-11-25.
**2026-12-25 (H139, H522):** the desktop chat keeps whole files for a chat (`/api/chat/attachments`, admin), offers the pictures a message names (`POST /api/chat/attachments/named-image`, admin), says how a picture reaches the agent (`llm.image_input_mode`) and takes a learning request from a link. mobile: frozen, 2026-11-25.
**2026-12-27 (H402):** the card of a sub-agent's command or edit names the sub-agent's own copy of the project and its branch (`GET /api/autonomy/tasks/{task_id}/preview`, admin). mobile: frozen, 2026-11-25.
**2026-12-27 (settings without a row):** Memory → Local documents names, reads and takes off folders; a refused setting says what is wrong with it. mobile: frozen, 2026-11-25.
**2026-12-27 (H400, H401):** finished background sub-agents write their results into the conversation that started them, once, also after a crash; one that a stop of the hub cut off can go on once from the desktop's Sub-agents panel (`POST /api/subagents/{id}/resume`, admin; also `/delegations resume <id>`). mobile: frozen, 2026-11-25.
**2026-12-27 (H143):** the Usage page lists tokens and cost of a period by day and by model with the source of the token counts and what is not certain (`GET /api/analytics/insights`, admin). mobile: frozen, 2026-11-25.
**2026-12-27 (H047):** the Usage page shows how often each tool failed, by day, and whether the hub's records are being kept (`GET /api/analytics/insights`, `GET /api/analytics/monitoring`, admin; `nerva monitoring status`). mobile: frozen, 2026-11-25.
**2026-12-27 (H048):** the Context meter compares the estimate with the provider's own count of the same request and gives the range over the last ones (`comparison` in `GET /sessions/{session_id}/context`, admin; also `/context` and `nerva prompt-size`). mobile: frozen, 2026-11-25.
**2026-12-27 (H129):** a conversation and Cinema have an address of their own on the desktop, and the page title names the profile where an installation has several. mobile: frozen, 2026-11-25.
**2026-12-27 (H181):** a desktop browser can announce a reply, a question or a waiting decision, and a click returns to that conversation or card once. Off by default, set per browser under Personalisation. mobile: frozen, 2026-11-25.
**2026-12-27 (H682):** the owner finds any command or skill from any Telegram chat by typing the bot's name and a word, with the arguments kept, and `/commands <words>` searches the same list in the desktop chat and in Telegram. mobile: frozen, 2026-11-25.
**2026-12-25 (H575):** the desktop's Documentation page has the manual with a page for each thing Nerva does, all guides in groups, and a search over them (`GET /api/help/search`). mobile: frozen, 2026-11-25.
**2026-12-27 (H306, H538, H616):** a browser plan can answer a page's native dialog, read or run a script and have the visible page looked at by the image model of this computer; the desktop's Operator panel shows an open dialog and asks for the answer (`GET /api/browser/sessions` and `GET /api/browser/tasks/{task_id}` carry `dialog`, admin). mobile: frozen, 2026-11-25.
**2026-12-27 (H524):** the model makes a sound clip on request (`text_to_speech`) that stands in the desktop chat as a player and on Telegram as a sound message, and the voice settings take a speech server with the OpenAI API and the voice `auto`. mobile: frozen, 2026-11-25.
**2026-12-27 (H311, H519):** an agent looks at a picture it names (a file, a web address, an image Nerva made) or at a part of it, with the tool `vision_analyze`; the desktop approval card for `vision_analyze_cloud` names the image model elsewhere, the picture and the question. mobile: frozen, 2026-11-25.
**2026-12-27 (H194):** the desktop chat lists what a reply did in order (tool calls, thinking, approvals decided in place; `GET /sessions/{session_id}/turns/{exchange}/events`, admin) and goes back to a message in a copy, edited or answered again (`POST /sessions/{session_id}/revise`, admin). mobile: frozen, 2026-11-25.
**2026-12-27 (H197):** the desktop's Sub Agents page draws the sub-agents as a tree with their batches, says what each one is doing, follows an open transcript and lists the files one touched (`files` in `GET /api/subagents/{spawn_id}/transcript`, admin). mobile: frozen, 2026-11-25.
**2026-12-27 (H608):** a sub-agent can be given limits of its own (seconds, model turns, dollars) from the desktop's Sub Agents page, which shows what each one used and which one is stalled, and lets one that was stopped at its time limit or in a stall go on once (`limits` in `POST /api/subagents/spawn` and `/batch`, `POST /api/subagents/{id}/resume`). mobile: frozen, 2026-11-25.
**2026-12-27 (H290):** Integrations has **State of your keys**: every tool that needs a key or a sign-in with its state (not set, set, working, expired, revoked, refused, unreadable) and the step that mends it (`GET /api/admin/credentials`, admin; offline `nerva config env --credentials`). mobile: frozen, 2026-11-25.

**2026-12-27 (H042, H016):** `nerva hub start|status|stop|restart` runs the hub in the background and `nerva service` controls it as a service of this computer, also one for each profile and on Windows; terminal only, no route. mobile: frozen, 2026-11-25.
**2026-12-27 (H222):** the hub's computer shows a sign in front of every window while a microphone is open there, a browser tab says it in its title, and the voice settings give the reason when no sign can be shown (`cue` in `GET /api/voice/mic` and `GET /api/voice/listening`). mobile: frozen, 2026-11-25.
**2026-12-27 (H174):** the desktop's Restart and update page lists what an uninstall would remove and keep, and asks for it with an approval card (`GET` and `POST /api/admin/ops/uninstall`, admin). mobile: frozen, 2026-11-25.
**2026-12-27 (H286, H416):** the Usage page shows the limits of one answer as the hub enforces them (`GET /api/analytics/turn-limits`, admin; `nerva limits`), and an answer that reaches one ends with what it has. mobile: frozen, 2026-11-25.
**2026-12-27 (H515):** for a picture made on this computer the hub unloads the chat model and loads it again after; the desktop's Images page says what became of it. mobile: frozen, 2026-11-25.
**2026-12-27 (H190):** the desktop's Command center page has sessions, system, usage and maintenance as tabs; Maintenance lists each upkeep operation with whether it can be undone. mobile: frozen, 2026-11-25.
**2026-12-27 (H683):** `/cancel` ends the answer being written in a conversation, and `/delete` as a reply takes an answer back from a Telegram chat. mobile: frozen, 2026-11-25.
**2026-12-28 (H142):** the Files page moves a file or a folder to another approved folder (`POST /api/files/move`, admin; a `files.move` card, which the phone can decide), and an upload may replace the file that has its name, which goes to the trash. mobile: frozen, 2026-11-25.

**2026-12-28 (H184):** the Files page puts a file or a folder in the trash of the hub's computer (`POST /api/files/trash`, admin; a `files.trash` card, which the phone can decide) and, on that computer, shows it in the file manager (`POST /api/files/reveal`, admin). mobile: frozen, 2026-11-25.

**2026-12-28 (H198):** the Artifacts page shows one type at a time in pages of 24, with pictures in place and the text of a PDF by page (`GET /api/artifacts/{artifact_id}/text`, user). mobile: frozen, 2026-11-25.

**2026-12-27 (H308, H541, H216):** the desktop's Conversation page has a preview pane: the page the hub's own browser has open, with its words and the controls that ask for the next step (`/api/browser/preview*`, `POST /api/browser/sessions/{session_id}/steps`, admin), or a file of an approved folder, also a picture, a sound or a video (`GET /api/files/media`, admin). mobile: frozen, 2026-11-25.
**2026-12-27 (H409):** outbound webhooks: signed lifecycle events to addresses the owner registers, in the desktop WEBHOOKS card (`/api/outbound-webhooks`, admin) and `nerva webhook outbound`. mobile: frozen, 2026-11-25.
**2026-12-27 (H044, H043):** Host readiness shows the steps to a working desktop operator and lets the hub try whether it really sees the screen (`setup` in `GET /api/host/probe`, `POST /api/host/desktop-access`, admin); `nerva desktop` starts the desktop app, terminal only. mobile: frozen, 2026-11-25.
**2026-12-27 (H527, H611):** talking over a spoken answer stops it on the desktop page and on the hub's own loudspeaker, Nerva's own voice in the microphone does not, and what was said is the next question. mobile: frozen, 2026-11-25.
**2026-12-28 (small-board-jobs):** the desktop page **Heartbeats** shows what each check of a round said when the owner runs one (`POST /heartbeat/{agent_id}/run` answers with `result`), and two settings let a round ask for the weather and the news and send what it found. mobile: frozen, 2026-11-25.
**2026-12-28 (heartbeat-is-delivered):** the desktop page **Heartbeats** shows each agent's next run and what its last round said and whether it was sent (admin `GET /heartbeat/last`). mobile: frozen, 2026-11-25.
**2026-12-28 (H419):** a committee preset has one budget for an answer (`max_seconds`, `max_output_tokens`, `max_cost_usd` in `PUT /api/llm/moa/presets/{name}`), and a saved reply keeps who advised, who wrote and what they used (`committees` in `reply_usage`). mobile: frozen, 2026-11-25.
**2026-12-28 (small-memory):** the desktop **Remember for search** page gives up a Qdrant that is gone for good, so that deletions stop waiting for it (`POST /api/memory/provider/gone`, admin; `nerva memory provider --gone HOST:PORT`). mobile: frozen, 2026-11-25.
**2026-12-28 (H388):** the model is told how the place where a reply is read shows it: the desktop's chat, a terminal, the hub's microphone or the window at `/os/`. The app gets the text of the desktop's chat; it draws the same Markdown except tables. mobile: frozen, 2026-11-25.
**2026-12-28 (H607):** a page or search result that the model reads carries the dates it states and when it was read; `python -m agents.core.web_benchmark` compares the search services. mobile: frozen, 2026-11-25.
**2026-12-28 (H316):** an agent that may use tools can ask a question in the chat as shipped (`clarify` event of `POST /chat/stream`, `GET /chat/pending`, `POST /chat/pending/{prompt_id}/answer`). The phone app does not show it: the turn goes on after a minute without an answer. mobile: frozen, 2026-11-25.
**2026-12-28 (H204):** the desktop's Skills page switches a skill or a tool group for every agent or for one, and shows its tools, its provider and which agents are offered it (`GET /api/capabilities/hub`, `GET /api/capabilities/hub/scope`, `POST /api/capabilities/toolsets/switch`). mobile: frozen, 2026-11-25.
**2026-12-28 (H114):** a channel, a chat or a topic has its own personality, skills and level of detail, and the Channels page shows what is in force in each and where it comes from (`GET`/`PUT /api/admin/channels/profiles`). mobile: frozen, 2026-11-25.
**2026-12-28 (H643, H011):** the owner's checkpoint list names the branch and groups the file changes of one message or sub-agent (`branch`, `covers`, `files` in `GET /api/admin/backup/checkpoints`); undo works in git worktrees. mobile: frozen, 2026-11-25.
**2026-12-28 (H630):** the first-run window chooses a local model, runs a first task and shows the optional integrations with their state (`GET /api/onboarding/command-center`, `POST /api/onboarding/posture`, admin). mobile: frozen, 2026-11-25.
**2026-12-28 (H630, H007):** the first-run window chooses a local model, runs a first task and shows the optional integrations with their state (`GET /api/onboarding/command-center`, `POST /api/onboarding/posture`, admin); `nerva setup` does the same in a terminal. mobile: frozen, 2026-11-25.
**2026-12-28 (H282):** the desktop **Usage and cost** page saves what each turn of the last fourteen days did and cost as an OpenTelemetry file, and names the collector when traces are sent to one (`GET /api/admin/traces/kept`, `GET /api/admin/traces/export`, admin; `nerva traces list|export`). mobile: frozen, 2026-11-25.
**2026-12-28 (H115):** a job set in a chat of the desktop can deliver its result into that conversation, and the brief goes to the places in `autonomy.brief_channels`. The phone app has no screen for either choice. mobile: frozen, 2026-11-25.
**2026-12-28 (H474):** a chat can work in a git worktree of the project, from a fetched commit, and go on in it later (`/worktree new|use|remove`, `nerva chat -w`, `POST /sessions/worktree`). mobile: frozen, 2026-11-25.
**2026-12-28 (H442):** the owner's checkpoint list also holds folders of SSH machines (`root` is `ssh://NAME/folder`), and a restore puts their files back after an approval. mobile: frozen, 2026-11-25
**2026-12-28 (H532):** one talk key on every desktop page, stop phrases that end a voice conversation and short tones, from the owner's `voice` settings (`GET /api/voice/config`, `stop` in `POST /api/voice/stt`). mobile: frozen, 2026-11-25.
**2026-12-28 (H134):** the owner's own theme and the page layout on the desktop's **Personalisation** (`GET`/`PUT`/`DELETE /api/preferences/appearance/theme`, `layout` and `own_theme` in `/api/preferences/appearance`). mobile: frozen, 2026-11-25.
**2026-12-28 (H307, H539, H612):** the desktop Operator page plans keys, drags, the other mouse clicks, values and scrolling in one named window, and the owner takes the desktop over and hands it back there (`GET /api/desktop/session`, `POST /api/desktop/takeover`, `POST /api/desktop/handback`, admin). mobile: frozen, 2026-11-25.
**2026-12-28 (H517):** a picture, video or search program that Nerva does not know is registered by its address, and one list shows the backends of all seven kinds (`GET`/`POST /api/admin/media/backends`, `DELETE` and `POST …/use` of one). mobile: frozen, 2026-11-25.
**2026-12-28 (H625, H573):** a container has the `nerva` command, keeps skills, texts and the backup key in its volume, and every way to run Nerva has its start, stop, restore and removal on one page. mobile: frozen, 2026-11-25.
**2026-12-28 (H055, H564):** the desktop **Code intelligence** page finds where a name is defined (`POST /api/codeintel/lsp/definition`, admin) and shows the sandbox of macOS and Windows, too. mobile: frozen, 2026-11-25.
**2026-12-28 (H091):** the desktop **Channels** card shows the messengers that extensions add, takes their keys and turns each on or off (`GET /api/admin/channels/packages`, `PUT`/`DELETE …/{channel_id}/secret`, `POST …/{channel_id}/enable|disable`, admin). mobile: frozen, 2026-11-25.

**2026-12-28 (H212):** colour themes made for VS Code, installed, used and removed on the desktop's **Personalisation** (`/api/preferences/appearance/themes`). mobile: frozen, 2026-11-25.
**2026-12-28 (H656):** the agents of a room discuss a topic among themselves, led by the hub, with a limit and a stop (`POST /api/rooms/{room_id}/discussions`, `nerva rooms discuss`, the Rooms page). mobile: frozen, 2026-11-25.
**2026-12-28:** on Windows the desktop **Operator** page also plans the volume, sound off and on, the brightness, the media keys, the lock and the display, and **Desktop Allowlist** says which of them only Windows has (`GET /api/desktop/allowlist`). mobile: frozen, 2026-11-25.
**2026-12-28 (TASK-2):** what only the first page (`/v1`) had is on the desktop pages: denying a request asked several times at once, a chat box for a web page, the recent turns and their erasing, who is stopped and why, what the guardrails did, adding a fact, ranking all memory items and the names in the messages. mobile: frozen, 2026-11-25.
**2026-12-28 (H516):** the desktop Creative page renders a storyboard into one video and shows what each scene waits for (`GET`/`POST /api/creative/render`, `GET /api/creative/render/{render_id}`, `POST /api/creative/render/{render_id}/continue`). mobile: frozen, 2026-11-25.

**2026-12-28 (T-0.47):** the desktop Creative page shows the linked records of a plan, makes a video of its scenes, and says which stages and files still match (`provenance` in `POST /api/creative/plan` and `GET /api/creative/render/{render_id}`). mobile: frozen, 2026-11-25.
**2026-12-28 (H528, H529):** a long Telegram answer is read aloud to its end; the Voice support page shows who says what in a recording, and when, and `voice.stt_engine` takes a transcription server of your own. mobile: frozen, 2026-11-25.
**2026-12-28 (H219):** the owner chooses where terminal commands run on the desktop's **Execution targets** (`GET /api/environments/targets`, `PUT /api/environments/chosen`, `PUT /api/environments/targets/{name}`, `POST /api/environments/try`, admin). mobile: frozen, 2026-11-25.
**2026-12-28 (H219):** the owner chooses where terminal commands run on the desktop's **Execution targets** (`GET /api/environments/targets`, `PUT /api/environments/chosen`, `PUT /api/environments/targets/{name}`, `POST /api/environments/try`, admin), and what a command may use there (H280, `POST /api/environments/targets/{name}/session/end`). mobile: frozen, 2026-11-25.
**2026-12-28 (H028, H148):** the desktop **Extensions** page lists the installed extensions, reads one at a Git address, asks for its install card, agrees, activates, updates and removes (`GET /api/plugins/extension-packages`, `GET`/`DELETE …/{extension_id}`, `POST …/git/preview|install`, admin). mobile: frozen, 2026-11-25.
**2026-12-28 (H356):** the desktop **Extensions** page keeps the owner's sources of extensions and searches them (`GET`/`POST /api/plugins/extension-sources`, `POST …/{name}/refresh`, `DELETE …/{name}`, admin). mobile: frozen, 2026-11-25.
**2026-12-28 (H231, H243):** the desktop message box and Quickbar complete slash commands and their arguments (`POST /api/commands/complete`), and the Quickbar resolves a slash line as the chat does. mobile: frozen, 2026-11-25.
**2026-12-28 (H232):** the desktop Ctrl+K sheet chooses a conversation, a model and a skill for the next message with the keyboard. mobile: frozen, 2026-11-25.
**2026-12-28 (H617):** the desktop's **Personalisation** resets the look in one step and names the choices that an administrator made (`pinned` in `GET`/`PUT /api/preferences/appearance`). mobile: frozen, 2026-11-25.
**2026-12-28 (H663):** the desktop shows short tips beside its parts while the owner is not busy, and one switch ends them and the tips of the agents (`tips` in `/api/preferences/appearance`; `POST /api/canvas/post` answers 409 for a tip then). mobile: frozen, 2026-11-25.
**2026-12-28 (H576):** the desktop chat shows a PDF, notebook, OpenDocument, EPUB or RTF file by page before a passage is sent, with what its text leaves out (`POST /api/canvas/office-preview`, `pages`). mobile: frozen, 2026-11-25.
**2026-12-28 (H602, H533):** a bar on every desktop page names an open microphone, with its stop; the Voice support page says whether the wake word is ready and sets up its model (`/api/voice/wake`), and a page's wake word is heard by the hub (`POST /api/voice/wake/feed`). mobile: frozen, 2026-11-25.
**2026-12-28 (H610):** the desktop **Extensions** page lists what every plugin may do and what an update added (`GET /api/plugins/permissions`, `POST /api/plugins/permissions/{plugin_id}/review`, admin). mobile: frozen, 2026-11-25.
**2026-12-28 (H571, H637):** the desktop **Extensions** page goes back to an earlier version that Nerva kept (`POST /api/plugins/extension-packages/{extension_id}/rollback`, admin), names the publisher who signed a pack and says how often an extension's observer failed. mobile: frozen, 2026-11-25.
**2026-12-28 (H558, H559):** a program over MCP follows approvals and conversations and answers cards (`events_poll`, `events_wait`, `approval_respond` with a `request_id`), and the desktop **MCP servers** page makes a token for only that or only reading (`scopes` in `POST /api/mcp/token`, `route_tools` in `GET /api/admin/mcp/inbound`). mobile: frozen, 2026-11-25.
**2026-12-28 (H056, H542):** `nerva acp` works in Neovim and Emacs, closes a conversation (`session/close`) and offers it the tools of `llm.editor_tools`; `GET /api/acp/sessions` names each conversation (admin). mobile: frozen, 2026-11-25.
**2026-12-28 (H357):** the desktop Integrations page lists who does each kind of work, who else could and what is missing (`GET /api/admin/backends`, admin). mobile: frozen, 2026-11-25.
**2026-12-28 (H535):** a TV or a tablet that has `/screen` open is an output device; the desktop's Media director page adds, pairs and unpairs it and says what it does now (`GET|POST|DELETE /api/media/screens`). mobile: frozen, 2026-11-25.
**2026-12-28 (H534):** the desktop's Voice support page pairs room satellites, switches the hub's port for them on and off and says why it is closed (`GET|POST|DELETE /api/voice/rooms`, `GET /api/voice/wyoming`). mobile: frozen, 2026-11-25.
**2026-12-28 (H241):** the desktop's **Background work** window lists and stops the programs of the open conversation (`session_id` on `/api/processes` and its stop). mobile: frozen, 2026-11-25.
**2026-12-28 (H236):** the desktop redirects a running answer (`now` in `POST /chat/steer`), and Sessions stops a reply that another device started, closes a conversation (`POST /sessions/{id}/close`) and shows its usage. mobile: frozen, 2026-11-25.
**2026-12-28 (H226):** `nerva chat` answers an approval card while its turn waits, takes the `sudo` password with the yes (`POST /autonomy/tasks/{id}/sudo-password`, admin), and the audit log names the surface of each decision (`X-Nerva-Client`). mobile: frozen, 2026-11-25.
**2026-12-28 (H227):** the desktop **Inspector** looks at one saved conversation (`session` in `GET /api/admin/inspector`). mobile: frozen, 2026-11-25.
