# Comparative Capability Parity Unfreeze & Delivery Plan (`F51`–`F58`)

- **Owner Directive Date:** `2026-12-07`
- **Base SHA (`main`):** `25a3b79f42229b4f64baa479271752912ce890ca` (all 7 post-merge GitHub Actions workflows green, including 2.5h `test (windows-latest)` in run `47723352071` and `HUD E2E` in run `47723352180`)
- **Queue Slices:** `F51` (this persisted plan) and `F52`–`F58` (`item: decizie:2026-12-07` in [`docs/finish/QUEUE.md`](../finish/QUEUE.md))
- **Next Action for Any Resuming Agent:** Run `python3 scripts/finish.py status`, locate the first slice in `F52`–`F58` whose `stare` is `urmeaza` (or `in-lucru`), and execute the [Continuation Protocol](#continuation-protocol-for-any-agent-or-session) below.
- **Generated At:** `2026-12-07T07:50:00Z`

---

## 1. Owner Intention & Scope Decision (`2026-12-07`)

Following the completion of all buildable `BACKLOG.md` items and Nerva-side `WP-01`..`WP-18` stabilization waves (`PRs #1501`–`#1505` and `#1511`–`#1530` / `F38`–`F50`), the owner authorized **unfreezing and delivering the 7 remaining local-first comparative capability packages** where Nerva was still marked `Partial` or `Gap` relative to **ChatGPT**, **Claude**, **Google Antigravity**, **OpenCode / OpenClaw**, and **Nous Hermes Agent (`v0.23.6`)** in:

- [`docs/research/2026-12-02-ai-app-capabilities.md`](../research/2026-12-02-ai-app-capabilities.md) (40-workflow 6-product matrix)
- [`docs/research/2026-12-02-hermes-capability-refresh.md`](../research/2026-12-02-hermes-capability-refresh.md) (27 Hermes capability families)

The goal is a **single, complete desktop/web local-first candidate** so the owner can test one cohesive final build rather than testing incremental partial iterations.

### Hard Limits Preserved Without Exception (`AGENTS.md`)

1. **Own code & local-first:** Implement with Nerva's existing Python 3.12 / FastAPI / SQLite / React 19 / TypeScript stack. **No new third-party runtime dependencies** without a separate owner yes.
2. **Strict operational boundaries:**
   - **No** deployment or release tags.
   - **No** paid cloud/service activations (`live_network_llm_calls = 0` in automated proofs).
   - **No** resuming paused schedules (`jobs` / `heartbeats`).
   - **No** rewriting historical `HERMES_STATUS.md` or `docs/hermes/ledger.json`, and **no** executing the held Hermes OCI container.
   - **No** deleting existing routes, switches, panels, or tests without an explicit owner yes.
3. **Preserved product freezes & exclusions:**
   - Native `mobile/` remains frozen (`mobile: frozen, 2026-11-25` must be recorded in `mobile/PARITY.md` whenever user-facing HTTP routes or HUD capabilities change).
   - Non-Telegram messaging channels, House/Cameras, Worldview/Argus, OSINT, and browser PSD export remain excluded.
4. **Accessibility, i18n, and parity gates on every slice:**
   - Zero `<div|span aria-label>` elements without an explicit ARIA 1.2 role (`frontend/src/test/f45-kanban-locale-and-a11y.test.tsx`).
   - Button symbol glyphs wrapped in `<span aria-hidden="true">`; `aria-label` values on controls with visible text must begin with the visible text (WCAG 2.5.3 Label in Name).
   - Full English (`en`) and Romanian (`ro`) localization using standard comma-below `ș`/`ț` (`Ș`/`Ț`), never cedilla `ş`/`ţ`.
   - Rebuild committed frontend bundles (`npm --prefix frontend run build` -> `agents/web/v2/` and `agents/web/workspace/`) whenever `frontend/` changes.
   - Sync route snapshots, OpenAPI TypeScript schema, API manual, `docs/ai_graph.json`, and `project-status.json` whenever backend routes or test counts change.

---

## 2. Summary Matrix of Waves `F51`–`F58`

| Slice | Matrix / Hermes Ref | Peer Benchmark | Capability Delivered in Nerva | Primary Backend & Frontend Touchpoints |
|---|---|---|---|---|
| **`F51`** | `decizie:2026-12-07` | All 5 peers | Persist master plan, `QUEUE.md` slices `F51`–`F58`, roadmap & handoff ledger, and GitHub Tracking Issue | `docs/plans/2026-12-07-comparative-parity-unfreeze-plan.md`, `docs/finish/QUEUE.md`, `docs/WORKSHOP_ROADMAP.md` |
| **`F52`** | `B01` (`WP-18`) | OpenCode, OpenClaw, ChatGPT, Claude | **Durable Local Chat Image Attachment Retention Across Hub Restarts** + explicit single/bulk delete + `retention.py` / `data_purge.py` integration | `agents/core/routers/composer_vision.py`, `agents/core/retention.py`, `agents/core/data_purge.py`, `frontend/src/composer-images.tsx` |
| **`F53`** | `HX-13` (`D07`/`D08`) | Hermes `v0.23.6`, ChatGPT Tasks | **HUD `Jobs` Unread Results Inbox & `"Continue in Chat"`** for completed scheduled `agent` runs (deterministic refusal on `script`-only runs) | `agents/core/autonomy/jobs_outputs.py`, `agents/core/routers/jobs.py`, `frontend/src/panels/jobs.tsx` |
| **`F54`** | `D01` (`WP-10`) | Google Antigravity, Claude Cowork, OpenCode | **Editable Multi-Step Execution Plans in Workshop Board Tasks** (generate/edit steps, reorder, enable/disable, per-step steering notes before `execute`) | `agents/core/routers/workshop_tasks.py`, `frontend/src/workshop-studio/WorkshopBoardTasks.tsx`, `frontend/src/workshop-studio/api.ts` |
| **`F55`** | `C05` (`WP-05`/`WP-18`) | Claude Artifacts, Gemini Notebook, Miro | **Expanded Deterministic Local Diagrams (`sequenceDiagram`, `stateDiagram`, `erDiagram`, `mindmap`) & Click-Node `"Ask in Chat"`** grounded in `SourceRange` citations | `frontend/src/workshop-studio/SvgDiagramRenderer.tsx`, `frontend/src/pages/WorkshopPage.tsx`, `frontend/src/workshop-studio/strings.ts` |
| **`F56`** | `E04` (`WP-11`/`WP-17`) | Antigravity, Claude Code, Codex, OpenCode | **First-Class Local Git Diff, Inline File/Line Code Review & Governed PR Draft Handoff** (`FileScope`-contained, `shell=False` git, persisted review threads) | `agents/core/routers/code_review.py`, `agents/web.py`, `frontend/src/panels/code-review.tsx` |
| **`F57`** | `A04` (`WP-04`/`WP-14`) | ChatGPT Deep Research, Claude Research, Hermes `grounded-citations` | **Multi-Step Quote-Verified Deep Research Report Builder** with deterministic quote verification (`exact_match` / `normalized_match` / `unverified_quote`) + 1-click Workshop card export | `agents/core/acquisition/research.py`, `agents/core/routers/research_reports.py`, `agents/web.py`, `frontend/src/pages/WorkshopPage.tsx` |
| **`F58`** | `HX-18`, `HX-22` (`E03`) | Hermes `v0.23.6`, Google Antigravity | **Visible Human Browser Takeover Lease (`Take over` -> `Hand back`) & Origin-Bound Password-Blind Credential Vault Fill** | `agents/core/browser_broker.py`, `agents/core/routers/browser_broker.py`, `frontend/src/panels/browser-broker.tsx` |

---

## 3. Continuation Protocol (For Any Agent or Session)

If this campaign is resumed in a fresh session (Antigravity, Claude Code, Codex CLI, or OpenCode):

1. **Inspect current state on `main`:**
   ```bash
   git fetch origin
   git status -sb
   python3 scripts/finish.py status
   ```
   Verify which slice `F52`..`F58` is the first with `stare: urmeaza` in [`docs/finish/QUEUE.md`](../finish/QUEUE.md), and check open PRs/issues via:
   ```bash
   gh pr list -R andrei649/jarvis-hub --state open --limit 10
   gh issue list -R andrei649/jarvis-hub --state open --limit 10
   ```
2. **Create one clean feature branch per slice from `origin/main`:**
   - `F52`: `feat/f52-durable-chat-image-retention`
   - `F53`: `feat/f53-jobs-unread-inbox-and-continue`
   - `F54`: `feat/f54-workshop-editable-task-plans`
   - `F55`: `feat/f55-workshop-diagrams-and-node-chat`
   - `F56`: `feat/f56-local-git-diff-code-review`
   - `F57`: `feat/f57-quote-verified-deep-research`
   - `F58`: `feat/f58-browser-takeover-and-blind-vault`
3. **Query the code graph before reading or editing:**
   ```bash
   python3 scripts/ai_graph.py impact <module_path>
   ```
4. **Implement backend + frontend + unit/integration tests** per the slice specification in Section 4 below.
5. **Run mandatory parity & generated-artifact synchronization (serially, never concurrently):**
   - If HTTP routes or OpenAPI schemas changed:
     - Update route/auth/OpenAPI snapshots if needed and run:
       ```bash
       python3 -m pytest tests/test_route_parity_guard.py tests/test_openapi_parity_guard.py tests/test_route_auth_matrix.py tests/test_openapi_ts_typegen_gate.py tests/test_api_sweep_current.py -q -p no:cacheprovider
       ```
     - Record new HUD consumer wiring or remaining status in `docs/design/HUD_V2_REMAINING.md` and `mobile: frozen, 2026-11-25` in `mobile/PARITY.md`, plus `desktop/src-tauri/hud-routes.json` if a new Console panel is registered.
   - If `frontend/` changed:
     ```bash
     npm --prefix frontend run typecheck
     npm --prefix frontend run typecheck:e2e
     npx --prefix frontend vitest run <targeted_test_files>
     npm --prefix frontend run build
     ```
   - Rebuild the code graph and sync project status counters (**always pass `--reuse-test-counts` on cloud VMs** and update `tests.backend` / `tests.frontend` in `project-status.json` by the exact JUnit/Vitest delta of new tests added, verifying exact count on Ubuntu CI if needed):
     ```bash
     python3 scripts/ai_graph.py build
     python3 scripts/status_sync.py --reuse-test-counts --reuse-js-counts
     ```
   - Run static security & lint checks:
     ```bash
     ruff check .
     bandit -r agents -ll -b .bandit-baseline.json -q
     ```
   - Flip the slice's `stare: urmeaza` -> `stare: gata` (and fill `ramura:` and `nota:`) in `docs/finish/QUEUE.md`, then run the slice proof:
     ```bash
     python3 scripts/finish.py prove F5x
     ```
6. **Push, open PR, verify green CI, squash-merge, and update the Tracking Issue:**
   - Push branch and open PR (`gh pr create --base main --head <branch> --title "..." --body "..."`).
   - Watch CI runs via REST (`gh run list --branch <branch>` / `gh run watch <run_id> --exit-status --interval 60`). If `Tracked backend test count matches this run` reports a delta on `test (ubuntu-latest)`, run `python3 scripts/finish.py counters --log <log>` or set the exact reported count in `project-status.json` and re-run `status_sync.py --reuse-test-counts --reuse-js-counts`.
   - Once `CI` (`test (ubuntu-latest)` + `hud-v2-build`), `Security`, `Lockfiles`, and `H011` are all green, squash-merge to `main` (`gh pr merge <num> --squash --delete-branch`), pull `main`, and check off `[x] F5x` on the GitHub Tracking Issue.

---

## 4. Detailed Engineering Specifications (`F52`–`F58`)

### `F52` · Durable Local Chat Image Attachment Retention Across Hub Restarts (`B01` / `WP-18`)

- **Comparative Gap Closed:** In `WP-18` ([`docs/WORKSHOP_ROADMAP.md`](../WORKSHOP_ROADMAP.md) L101; [`docs/research/2026-12-02-ai-app-capabilities.md`](../research/2026-12-02-ai-app-capabilities.md) `B01`), Nerva retained text answers across hub restarts during the screenshot follow-up trial, whereas OpenCode and OpenClaw also retained the attached screenshot image itself for follow-up visual turns after restart.
- **Backend Changes:**
  1. `agents/core/routers/composer_vision.py`:
     - Replace process-ephemeral-only active-image storage with durable owner/principal-scoped local storage under `data_path("composer_vision")` (`0o700` directory, `0o600` raster + JSON sidecar files; atomic write-replace; no symlinks; strict `[A-Za-z0-9_-]{1,64}` `image_id` and `session_id` path containment).
     - Enforce bounded local quotas: configurable TTL (default `7` days), max images per session (e.g. `16`), and global byte cap (e.g. `128 MiB`) with oldest-first eviction so disk usage cannot grow unbounded.
     - Rehydrate active session/composer images automatically after hub restart so follow-up vision questions in the same chat continue seamlessly without re-uploading.
     - Add explicit deletion endpoints:
       - `DELETE /api/vlm/composer/active-images/{image_id}` — deletes a single retained image + sidecar immediately and returns `{"deleted": true, "image_id": ...}` (`404` if unknown or owned by another principal).
       - `DELETE /api/vlm/composer/active-images` (optional `?session_id=...`) — purges all retained composer images for the caller's session or principal.
     - Include retention metadata (`retained_until`, `persisted: true`, `byte_size`) on `GET /api/vlm/composer/active-images`.
  2. `agents/core/retention.py` & `agents/core/data_purge.py`:
     - Register `composer_vision` in periodic TTL sweep and full/category owner data purge so privacy purge removes every retained screenshot byte on disk.
- **Frontend Changes:**
  - `frontend/src/composer-images.tsx` & `frontend/src/vision-turn.ts`:
    - Hydrate retained session images on load/reconnect, display retention badge (`Saved locally` / `Salvat local`), and render an accessible **Delete / Șterge** button per image plus **Clear images / Șterge imaginile** action wired to the new `DELETE` endpoints (WCAG 2.5.3 & ARIA 1.2 compliant).
- **Acceptance Tests & Proof:**
  - `tests/test_composer_vision.py` (extend or add `tests/test_f52_durable_composer_vision.py`): upload validated PNG -> simulate full store/router restart -> `GET /api/vlm/composer/active-images` still returns image & follow-up VLM turn reads raster bytes -> `DELETE .../active-images/{id}` removes disk file & metadata -> `data_purge` / TTL expiry cleans remaining files; cross-principal `DELETE`/`GET` denied.
  - `frontend/src/test/f52-composer-images-retention.test.tsx`: Vitest EN/RO rendering, hydration after reload, and delete callback verification.
- **Rollback:** Revert single squash-merged PR commit for `F52`.

---

### `F53` · HUD `Jobs` Unread Results Inbox & `"Continue in Chat"` (`HX-13` / `D07`–`D08`)

- **Comparative Gap Closed:** Workspace Reports supports continuing a scheduled report (`WP-13`), but the primary personal HUD `Jobs` surface (`frontend/src/panels/jobs.tsx`) lacked Hermes `v0.23.6` / ChatGPT Tasks' **Unread Scheduled Results Inbox** and one-click **"Continue in Chat"** handoff into a private chat seeded with the exact scheduled run output and provenance (`HX-13` in [`docs/research/2026-12-02-hermes-capability-refresh.md`](../research/2026-12-02-hermes-capability-refresh.md)).
- **Backend Changes:**
  1. `agents/core/autonomy/jobs_outputs.py` & `agents/core/autonomy/jobs.py`:
     - Track per-run read state (`read_at: str | None`, `continued_session_id: str | None`, `job_kind: "agent" | "script"`) in job output metadata without mutating or resuming any paused schedule.
  2. `agents/core/routers/jobs.py` (under existing `[admin_guard]`):
     - `GET /api/jobs/inbox` (`?unread_only=true&limit=50`) — lists completed job runs with unread count, summary snippet, timestamp, `job_id`, `job_name`, `job_kind`, `read_at`, and `can_continue_in_chat` (`true` iff `job_kind == "agent"` and output exists).
     - `POST /api/jobs/inbox/{run_id}/read` — marks a run output as read (`read: true` / `read: false` toggle support) idempotently.
     - `POST /api/jobs/inbox/{run_id}/continue` — for `agent` runs, creates or reuses a private owner chat session seeded with a structured citation message containing the run's full output, `job_id`, `run_id`, and timestamp, marks the run read, and returns `{"session_id": ..., "job_id": ..., "run_id": ...}`. Deterministically refuses `script`-only runs with `HTTP 409` (`{"detail": "script_run_cannot_continue_in_chat"}`).
- **Frontend Changes:**
  - `frontend/src/panels/jobs.tsx`:
    - Add an accessible **Unread Results Inbox / Rezultate necitite** section with unread count badge, **Mark read / Marchează citit** button, and **Continue in Chat / Continuă în Chat** button (disabled/explained for `script` jobs, navigating directly to the seeded chat session for `agent` jobs).
- **Acceptance Tests & Proof:**
  - `tests/test_f53_jobs_inbox_continue.py`: unread listing, mark-read persistence across reload, `agent` run continuation creating a private session with run citation and idempotent re-open across two clients, `409` refusal on `script` run, and invariant check that paused schedules remain paused.
  - `frontend/src/test/f53-jobs-inbox.test.tsx`: EN/RO inbox rendering, unread badge, mark-read, and Continue-in-Chat interaction.
- **Rollback:** Revert single squash-merged PR commit for `F53`.

---

### `F54` · Editable Multi-Step Execution Plans in Workshop Board Tasks (`D01` / `WP-10`)

- **Comparative Gap Closed:** Google Antigravity, Claude Cowork, and OpenCode Plan Mode allow users to inspect, edit, reorder, disable, and annotate steps of a structured execution plan *before* an agent executes it (`D01` in [`docs/research/2026-12-02-ai-app-capabilities.md`](../research/2026-12-02-ai-app-capabilities.md)), whereas Workshop Board Tasks (`agents/core/routers/workshop_tasks.py`) dispatched tasks immediately upon creation.
- **Backend Changes:**
  1. `agents/core/routers/workshop_tasks.py` (and underlying Workshop task store):
     - Extend task creation (`POST /api/workshop/boards/{board_id}/tasks`) with optional `mode: "immediate" | "plan_first"` (default `"immediate"` for 100% backward compatibility).
     - When `mode == "plan_first"`, generate a deterministic/local structured `plan` (`status: "awaiting_plan_approval"`, `plan_revision: int`, `steps: [{step_id, title, description, enabled, note, status}]`) without executing mutations yet.
     - `PUT /api/workshop/boards/{board_id}/tasks/{task_id}/plan` — validates `expected_revision` (optimistic CAS -> `409` on stale revision), allows editing step titles/descriptions, reordering steps, toggling `enabled: bool`, adding/removing steps, and attaching per-step owner `note` steering instructions.
     - `POST /api/workshop/boards/{board_id}/tasks/{task_id}/execute` — locks the approved `plan_revision`, executes only `enabled` steps in the owner's edited order while passing per-step `note` steering into the bounded task prompt, updates per-step status (`pending` -> `running` -> `completed` / `skipped` / `failed`), and preserves existing artifact draft-approval gates (`WP-10`).
- **Frontend Changes:**
  - `frontend/src/workshop-studio/WorkshopBoardTasks.tsx`, `frontend/src/workshop-studio/api.ts`, `frontend/src/workshop-studio/strings.ts`:
    - Add **Plan before running / Planifică înainte de rulare** toggle on task creation.
    - Render an accessible interactive **Execution Plan Editor / Editor plan de execuție** for tasks in `awaiting_plan_approval` with step text editing, **Move up / Mută sus**, **Move down / Mută jos**, enable checkbox, per-step steering note input, **Save plan / Salvează planul**, and **Approve & run plan / Aprobă și rulează planul**.
- **Acceptance Tests & Proof:**
  - `tests/test_f54_workshop_editable_plans.py` + `tests/test_workshop_tasks.py`: backward-compatible `immediate` mode, `plan_first` creation, step edit/reorder/disable/note save, `409` CAS conflict check, execution honoring disabled steps & custom order & steering notes, and hub restart persistence.
  - `frontend/src/test/f54-workshop-editable-plans.test.tsx`: EN/RO plan editor keyboard/button operations and execution trigger.
- **Rollback:** Revert single squash-merged PR commit for `F54`.

---

### `F55` · Expanded Deterministic Local Diagrams (`sequenceDiagram`, `stateDiagram`, `erDiagram`, `mindmap`) & Click-Node `"Ask in Chat"` (`C05`)

- **Comparative Gap Closed:** `SvgDiagramRenderer.tsx` supported flowcharts (`graph`/`flowchart` `TD`/`LR`/`BT`/`RL`, subgraphs, chained/`&` edges, styles), while Claude Artifacts, Miro Flows, and Google Gemini Notebook Mind Maps also support sequence diagrams, state machines, ER schemas, and interactive source-grounded mind maps where clicking a node opens a source-grounded follow-up question (`C05` & Visual Workspace comparisons in [`docs/research/2026-12-02-ai-app-capabilities.md`](../research/2026-12-02-ai-app-capabilities.md)).
- **Frontend & Workshop Changes (100% deterministic local SVG, zero external CDN/runtime deps):**
  1. `frontend/src/workshop-studio/SvgDiagramRenderer.tsx`:
     - Extend parser & deterministic SVG layout engine to render four additional Mermaid families cleanly with strict XSS-safe SVG primitives and theme CSS tokens (`var(--n-*)`):
       - `sequenceDiagram`: participant lifeline headers + vertical dashed lifelines + ordered synchronous/asynchronous/return message arrows (`->>`, `-->>`, `->`, `-->`) + `Note over/left of/right of` boxes.
       - `stateDiagram` / `stateDiagram-v2`: `[*]` start/terminal bullseyes, rounded state nodes, labeled transitions (`StateA --> StateB : event`), and composite state groups.
       - `erDiagram`: entity header + typed attribute rows (`ENTITY { string id PK }`) + crow's-foot / cardinality relationship labels (`||--o{`, `}|--||`, etc.).
       - `mindmap`: indentation-based hierarchical tree layout from root topic to branches/leaves with curved connector paths.
     - Add optional interactive node selection (`onSelectNode?: (node: DiagramNodeSelection) => void`): when provided, diagram nodes/participants/entities/topics render as keyboard-focusable (`tabIndex={0}`, `role="button"`, localized `aria-label`) SVG groups with active selection highlight.
  2. `frontend/src/pages/WorkshopPage.tsx` & `frontend/src/workshop-studio/strings.ts`:
     - When a user clicks or presses `Enter`/`Space` on a diagram node inside a Workshop card, display a compact node inspector bar showing matching attached `SourceRange` citations for that card/node and an **Ask in Chat / Întreabă în Chat** button that opens/seeds the Workshop-to-Chat handoff with the selected node label, diagram context, and attached source citations.
- **Acceptance Tests & Proof:**
  - `frontend/src/test/svg-diagram-renderer.test.tsx` & `frontend/src/test/f55-diagrams-and-node-chat.test.tsx`: deterministic rendering, node/edge counts, XSS safety, keyboard focus, EN/RO labels for `sequenceDiagram`, `stateDiagram-v2`, `erDiagram`, and `mindmap`, plus click-node `"Ask in Chat"` citation handoff in `WorkshopPage`.
- **Rollback:** Revert single squash-merged PR commit for `F55`.

---

### `F56` · First-Class Local Git Diff, Inline File/Line Code Review & Governed PR Draft Handoff (`E04` / `WP-11`)

- **Comparative Gap Closed:** Google Antigravity, Claude Code, Codex, and OpenCode provide an integrated repo diff viewer with inline file/line review comments and PR draft preparation (`E04` in [`docs/research/2026-12-02-ai-app-capabilities.md`](../research/2026-12-02-ai-app-capabilities.md)), whereas Nerva relied on raw terminal/ACP transcripts without a first-class HUD diff & line-review surface.
- **Backend Changes:**
  1. `agents/core/routers/code_review.py` (mounted in `agents/web.py`, protected by `admin_guard` + `FileScope` `require_scoped_path`):
     - Execute `git` read-only commands strictly via resolved `shutil.which("git")` with `shell=False`, explicit `cwd=repo_root`, `--no-ext-diff`, `--no-textconv`, and bounded output byte ceilings (refusing any path outside `FileScope` or any git flag injection starting with `-` on ref arguments).
     - `GET /api/code-review/diff` (`?repo_path=...&base_ref=HEAD&staged=false`) — returns parsed unified diff files, hunks, old/new line numbers, change stats, and current branch/HEAD SHA.
     - `GET /api/code-review/sessions` & `POST /api/code-review/sessions` — creates/lists persisted local review sessions under `data_path("code_review")` (`0o700` dir / `0o600` JSON) pinned to `(repo_path, base_sha, head_sha)`.
     - `POST /api/code-review/sessions/{review_id}/comments` & `PATCH /api/code-review/sessions/{review_id}/comments/{comment_id}` — adds/resolves/updates inline comments anchored to `(file_path, side: "LEFT"|"RIGHT", line_number, body, severity)`.
     - `POST /api/code-review/sessions/{review_id}/pr-draft` — compiles the diff summary + unresolved/resolved review checklist into a structured Markdown PR draft package and routes any external GitHub submission strictly through Nerva's governed `WriteBack` approval queue (`agents/core/writeback_connectors.py`) — **never** pushing or opening an external PR autonomously without explicit owner approval.
- **Frontend Changes:**
  - `frontend/src/panels/code-review.tsx` (registered in Console `Build` panels and `desktop/src-tauri/hud-routes.json`):
    - Accessible split/unified diff viewer with file list, line numbers, click-line **Add comment / Adaugă comentariu** inline thread editor, **Resolve / Rezolvă** toggle, and **Prepare PR draft / Pregătește ciornă PR** preview/WriteBack handoff in EN and RO.
- **Acceptance Tests & Proof:**
  - `tests/test_f56_code_review_router.py`: `FileScope` escape refusal (`403`), leading-dash ref argument injection refusal (`400`), real temporary git repo diff parsing (added/modified/deleted files & line numbers), inline comment CRUD & persistence across reload, and governed WriteBack PR draft generation without unauthorized network egress.
  - `frontend/src/test/f56-code-review-panel.test.tsx`: EN/RO diff rendering, inline line comment creation/resolution, and PR draft generation.
- **Rollback:** Revert single squash-merged PR commit for `F56`.

---

### `F57` · Multi-Step Quote-Verified Deep Research Report Builder (`A04` / `WP-04` / `WP-14`)

- **Comparative Gap Closed:** ChatGPT Deep Research, Claude Research, and Hermes `grounded-citations` decompose a research question into bounded sub-queries, synthesize a multi-section cited report, verify quoted evidence against fetched/local sources, and surface unverified claims transparently (`A04` in [`docs/research/2026-12-02-ai-app-capabilities.md`](../research/2026-12-02-ai-app-capabilities.md)).
- **Backend Changes:**
  1. `agents/core/acquisition/research.py`:
     - Extend `GovernedResearch` with `DeepResearchBuilder`:
       - Decomposes an owner topic into bounded sub-queries (`1..5`), collects local vault/Workspace/Workshop sources and (only when explicitly permitted by `WebsitePolicyService` and `H513` data-handling consent) governed acquisition snippets.
       - Runs a **deterministic `QuoteGroundingVerifier`** over every cited claim/quote in the report sections against the exact source text: classifies each citation as `"exact_match"` (character-exact substring with `(start_offset, end_offset, line_start, line_end)`), `"normalized_match"` (whitespace/case/punctuation-normalized match with offsets), or `"unverified_quote"` (flagged visibly, never silently dropped or fabricated).
       - Persists completed reports under `data_path("research_reports")` (`0o700`/`0o600`).
  2. `agents/core/routers/research_reports.py` (mounted in `agents/web.py`, protected by `user_guard` / `admin_guard` per route auth matrix):
     - `POST /api/research/reports` — builds and persists a multi-step quote-verified research report from local sources / governed acquisition.
     - `GET /api/research/reports` & `GET /api/research/reports/{report_id}` — lists and retrieves reports with per-citation verification badges (`exact_match`, `normalized_match`, `unverified_quote`) and summary grounding score.
     - `POST /api/research/reports/{report_id}/to-workshop` — exports the report in one click onto a target Visual Workshop board (`agents/core/workshop_studio.py`) as a structured artifact card with attached `SourceRange` citations for every verified quote.
- **Frontend Changes:**
  - `frontend/src/pages/WorkshopPage.tsx` & `frontend/src/workshop-studio/api.ts` (or dedicated Research modal/drawer in Workshop):
    - Add **Deep Research / Cercetare aprofundată** launcher accepting a question + selected local sources, displaying sub-queries, grounding verification badges (`Verified quote` / `Citat verificat`, `Normalized match` / `Potrivire normalizată`, `Unverified` / `Neverificat`), and **Import to board / Importă pe tablă**.
- **Acceptance Tests & Proof:**
  - `tests/test_f57_deep_research_reports.py`: deterministic sub-query decomposition, `QuoteGroundingVerifier` accuracy across exact, whitespace-normalized, and hallucinated/unverified quotes, strict local-only execution when cloud/egress is off (`0` outbound calls), persistence across restart, and `POST .../to-workshop` creating a Workshop card with valid `SourceRange` citations.
  - `frontend/src/test/f57-deep-research-workshop.test.tsx`: EN/RO Deep Research workflow, verification badge rendering, and Workshop board import.
- **Rollback:** Revert single squash-merged PR commit for `F57`.

---

### `F58` · Visible Human Browser Takeover Lease & Origin-Bound Password-Blind Credential Vault Fill (`HX-18` & `HX-22` / `E03`)

- **Comparative Gap Closed:** Hermes `v0.23.6` (`HX-18`, `HX-22`) and Google Antigravity (`E03`) support:
  1. An explicit UI **Human Browser Takeover Lease** (`Take over` -> agent actions return `409 human_takeover_active` while the human interacts -> `Hand back` with an optional operator note resuming governed agent access).
  2. **Origin-Bound Password-Blind Credential Fill**, allowing a browser login field on an explicitly matched HTTPS origin to be filled from the local secret vault **without the secret value ever entering LLM prompts, tool outputs, HTTP responses, transcripts, or audit logs**.
- **Backend Changes:**
  1. `agents/core/browser_broker.py`:
     - Add explicit session takeover lease state (`takeover_active: bool`, `takeover_owner: str | None`, `takeover_started_at: str | None`, `takeover_expires_at: str | None`, `handback_note: str | None`) on broker sessions.
     - While `takeover_active` is `True` (and unexpired), fence every agent/controller dispatch command on that session with `HTTP 409` (`{"detail": "human_takeover_active"}`), recording audited `takeover_started`, `blocked_during_takeover`, and `handback_completed` events.
     - Add `vault_fill_credential(session_id, *, vault_key, expected_origin, selector)`:
       - Requires `admin_guard`, principal ownership of `session_id`, and `takeover_active == False`.
       - Parses and normalizes both `session.current_url` and `expected_origin`; requires exact HTTPS scheme + hostname + port match (`403 origin_mismatch` or `403 https_required` otherwise) and SSRF block check.
       - Resolves `vault_key` strictly inside the backend from `SecretStore` (`404` if missing), dispatches a non-echoing fill command directly to the local browser transport, scrubs any secret bytes from errors/receipts, and logs only `{vault_key, origin, selector, filled: true}` — **never** returning or logging the secret value.
  2. `agents/core/routers/browser_broker.py`:
     - `POST /api/browser/broker/sessions/{session_id}/takeover`
     - `POST /api/browser/broker/sessions/{session_id}/handback`
     - `POST /api/browser/broker/sessions/{session_id}/vault-fill` (admin-guarded)
- **Frontend Changes:**
  - `frontend/src/panels/browser-broker.tsx`:
    - Render a prominent **Human takeover active / Preluare umană activă** status banner, **Take over browser / Preia browserul** and **Hand back to Nerva / Redă controlul către Nerva** controls (with optional operator note input), plus an origin-locked **Password-blind vault fill / Completare oarbă din seif** form (`vault_key` + CSS `selector` + verified `expected_origin`, with zero secret echo in DOM).
- **Acceptance Tests & Proof:**
  - `tests/test_f58_browser_takeover_and_blind_vault.py`: takeover lease blocks agent actions (`409`), handback restores dispatch and records operator note, vault-fill enforces HTTPS + exact origin match (`403` on subdomain/port/scheme mismatch or HTTP), fills via transport without secret value appearing in response, audit log, exception message, or session transcript (`assert secret_value not in ...` across every serialized surface).
  - `frontend/src/test/f58-browser-broker-takeover.test.tsx`: EN/RO takeover toggle, active banner, handback note, and password-blind vault fill UI.
- **Rollback:** Revert single squash-merged PR commit for `F58`.
