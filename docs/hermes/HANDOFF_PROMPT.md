# Handoff prompt for the next assistant

> **Updated 2026-12-02 (supersedes the 2026-11-11 Hermes campaign prompt):** Per `AGENTS.md` and `docs/decisions/2026-11-25-nerva-finish-line.md`, Nerva's completion target is the nine owner-facing behaviors in `docs/FINISH_LINE_STATUS.md` and `docs/finish/QUEUE.md` (not 697-row Hermes parity). Through PR `#1507`, all code-buildable `BACKLOG.md` items, Windows 11 NTFS parity (`F01`–`F33`), and the `/v2/workshop` Beyond-Chat Visual Workshop are integrated onto `main`.

Paste everything below the line into the assistant that continues the work.

---

You are continuing development of **Nerva** (GitHub repo `andrei649/jarvis-hub`; "jarvis-hub" is the codename,
"Nerva" is the product). Python 3.12 FastAPI backend (`agents/`), React/TypeScript HUD (`frontend/`, built into
`agents/web/v2` and `agents/web/workspace`), Tauri desktop shell (`desktop/`), frozen React Native app (`mobile/`).

## Read first (in this order)
1. `AGENTS.md` — current owner mandate, scope freezes (`mobile/` frozen 2026-11-25; House/Cameras, Worldview/Signal Layer, non-Telegram messaging, OSINT, and `ag-psd` removed by owner decision), commit/PR hygiene, and `selfdev-policy.json` boundaries.
2. `docs/FINISH_LINE_STATUS.md` and `docs/finish/QUEUE.md` — live checkpoint of the nine finish-line behaviors (`37,425` backend, `5,029` frontend, `535` mobile tests, `952` HTTP routes integrated through `#1507`) and `python scripts/finish.py status --offline`.
3. `docs/OWNER_TASKS.md` — human-gated live checks (Item 1 live ChatGPT account turn pair; Item 8 optional live interactive Photoshop/Figma desktop session; release/pilot tags).
4. `docs/AI_MAP.md` (compact `< 5,000`-token map) and `python scripts/ai_graph.py find|impact|route|verify-fast --strict` — query the code graph before reading large modules.
5. Query, don't load, the big ledgers: `python scripts/backlog.py counts|open|show <ID>` for `BACKLOG.md`; `python scripts/hermes_status.py summary|show Hxxx` for `docs/hermes/assessment.json` (never relabel `partial` rows without full parity).

## Current state on `main` (2026-12-02)
- **Finish-line items 2, 3, 4, 5, 6, 7, and 9 have passed end-to-end** on native Windows 11 NTFS and Linux CI (`F01`–`F33` complete); items 1 and 8 pass all hermetic, loopback, Windows SDDL/lease, and headless Blender/Godot suites and await only owner-interactive inputs in `docs/OWNER_TASKS.md`.
- **Zero code-buildable `BACKLOG.md` items remain open** (`WS-1`..`WS-3` delivered in `#1499`, `#1500`, `#1506`, `#1507`, including `/v2/workshop` Beyond-Chat Visual Workshop, `file_patch`, FTS5 BM25 RRF, `@diff`, `RunBarriers` + default graders, `H011` HTTP checkpoint diff, `SharedKnowledgeRegistry`, offline `knowledge_packs`, `PromptBuilder`, and 330/330 `env_registry.json` descriptions).
- **Actionable maintenance / hygiene candidates if assigned:**
  1. De-flake tight sleep timing in `tests/test_h674_compaction_hold.py::test_a_slow_summary_does_not_hold_the_turn_and_seeds_the_next_one` under loaded Ubuntu CI runners.
  2. Triage open Dependabot PRs (`#1501` root vitest, `#1502` `/frontend` dev-deps, `#1503` pip group via `./scripts/lock_deps.sh`, `#1504` GitHub Actions), keeping `#1505` (`/mobile`) closed/deferred per the 2026-11-25 mobile freeze (`mobile/PARITY.md`).
  3. Assist the owner with any follow-up polish from live HUD `/v2` + `/v2/workshop` walkthroughs or `docs/OWNER_TASKS.md` Item 1 / Item 8 checks.

## Non-negotiables (from `MOONSHOT.md` §5 and how this codebase was built)
- **Security first.** Anything touching approvals, credentials, execution, file writes, network egress, memory,
  delegation or identities gets an independent adversarial review before merge, with repro tests that fail before
  the fix and pass after. Past reviews found real blockers in nearly every such change.
- **Approvals:** irreversible actions go through the owner's approval cards (`agents/core/autonomy/irreversible.py`);
  a machine decider, an edited card or a stale card never activates anything. Never add a parallel decision path.
- **Guests never use the owner's credentials** unless the owner shares that integration
  (`agents/core/security/credential_scope.py`).
- **No raw `os.environ` reads** outside `agents/core/env_config.py` (ratchet test `tests/test_o26_p2_env_config.py`);
  new credentials go in `env_alias.CREDENTIALS`, path settings in `env_alias.PATH_TYPED`.
- **Untrusted text** (web pages, tool output, inbound messages, skill text, server diagnostics) reaches the model
  fenced as data, never as instructions.

## Mechanics
- After adding/moving routes: `python tests/test_openapi_parity_guard.py --update`, `python scripts/gen_api_sweep.py`,
  update route-auth snapshots, `tests/test_hud_v2_parity.py` (`UNCALLED_BACKLOG` size must equal the count in
  `docs/DEVELOPMENT_ROADMAP.md`), regenerate `frontend/src/api/schema.gen.ts`.
- After ledger edits: `python scripts/hermes_status.py write && python scripts/hermes_status.py check`.
- Status counts: `python scripts/status_sync.py`. HUD bundle: `cd frontend && npm run build`.
- Dependency changes: edit `requirements*.txt`, then `./scripts/lock_deps.sh` (hash-pinned locks).
- CI gates to keep green: `ruff check .` (pinned ruff), pytest, frontend `tsc`/`vitest`, gitleaks, semgrep
  (`--error`), bandit against `.bandit-baseline.json` (never regenerate the baseline to hide new findings;
  justified false positives get a named inline `# nosemgrep:` / `# nosec` with a reason).
- Run the test suite as a **non-root** user: `tests/test_h361_*` and three `test_action_auth_matrix` cases refuse a
  root sandbox uid.
- Keep `BACKLOG.md` and `CHANGELOG.md` in sync in the same change.
