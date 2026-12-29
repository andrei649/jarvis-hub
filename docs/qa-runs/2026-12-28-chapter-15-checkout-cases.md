# QA run: the cases of chapter 15 that need only a checkout

Run on 2026-12-28 against `4cd4da8b` (`GET /status`: 1.0.0) on Linux with Python 3.12.3, by a Claude agent. No graphics card, no key,
no owner data. Every hub had an empty throwaway folder and was stopped at the end; a small server on this computer stood in for Ollama.

**In short.** All 109 cases have a verdict: 54 CONFIRMED, 13 PARTIAL, 8 REFUTED, 34 FIXED-SINCE. Most of what the audit found is closed. Two of
its gravest findings were closed only in the shape it had described, and were still open beside it:

1. **The audit log could be rewritten without the key** (ADV-006). Blanking the hash of every row was enough, and the hub called
   the result tamper-evident. A retention run could also sign an edited row (ADV-011).
2. **"Forget everything" did not reach the running hub** (ADV-016, ADV-017). Inbox, rooms, notes and run history still answered,
   and the next message wrote them back to the disk, after an answer that said nothing was left. It also lifted a pressed stop
   at the next start (ADV-020).

Both are fixed in the change that adds this record, and so are the smaller ones that say **Fixed**. The rest is for the owner to
sort: see [What is left](#what-is-left).

The verdicts are those of section 15.0.2 of the [chapter](../test-manual/15-audit-gap-verification.md). CONFIRMED means that the
sentence of the case was found true; for a case that asks for something good, that is good news. FIXED-SINCE means that the
audit saw it and `4cd4da8b` does not have it. The history of this checkout starts at `21f4b5e0`, so an older change is named by
its row in `BACKLOG.md`. Severity is mine; the one of the audit stands beside it where they differ.


## 15.1 The audit chain

### ADV-003: Why the shipped regression misses it
- **Verdict:** **CONFIRMED** · severity: BLOCKER (audit: High)
- **Run and seen:** `tests/test_audit_hardening.py` was green on `4cd4da8b` (18 tests) while a keyed chain could still be rewritten: the file tried the full downgrade to sha256, and not a table whose hashes are blank (ADV-006). Five tests were added, red first.
- **CROSS:** The `chain` probe with the new half: OPEN on `4cd4da8b`, CLOSED with this change.

### ADV-005: A mixed-algorithm chain is legitimate, so the fix cannot be "reject all sha256"
- **Verdict:** **CONFIRMED** · severity: none
- **Run and seen:** Two sha256 rows, then a key, then one keyed row: `verify_chain()` gives `(True, None)` and `chain_status()` says `mixed`. The rule may not become "refuse every sha256 row".
- **CROSS:** `test_mixed_algo_chain_verifies_across_key_introduction`, green before and after the change.

### ADV-006: The blank-row guard (the July fix) still holds
- **Verdict:** **PARTIAL** · severity: BLOCKER (audit: none, it called the guard sound)
- **Run and seen:** One blank row put after the chain started is refused: `(False, 4)`. With **every** `row_hash` blanked and the text rewritten, `4cd4da8b` answered `(True, None)`, and `chain_status()` said `tamper_evident: true` because the rows still called themselves `hmac-sha256`. `sqlite3` alone is enough; the key is never read. **Fixed with this record:** a row that calls itself keyed and has no hash is refused, and with a key a table without one keyed row does not verify.
- **CROSS:** A running hub with `NERVA_HARDENED=1` and a key: after the same rewrite of its `security/audit.db`, `GET /api/security/audit/verify` answers `valid: false, first_invalid_id: 1`.

### ADV-011: Does anything *else* trust `hash_algo` from the row?
- **Verdict:** **CONFIRMED** · severity: MAJOR (audit: asked whether there is a second site)
- **Run and seen:** There are two. The first is `prune_before`. An edited row made the chain fail, `(False, 3)`. A retention run then hashed the rows that stay again, with the key, and the chain verified, `(True, None)`, with the edited text in it. Retention is off by default. **Fixed:** a chain that does not verify is not pruned, and the log says at which entry. A second one: `newest` and `holds` read a single row and took a plain sha256 row that anybody can compute for as good as a signed one. **Fixed** too: with a key, a plain row counts only when it is older than every signed one. `scripts/partner_settings.py` asks for the signed kind by name.
- **CROSS:** `test_retention_does_not_sign_an_edited_row` drives `purge_old_audit`, the call that the sweep makes, and `test_one_row_added_without_the_key_does_not_read_as_written` the second place; both red before.

### ADV-012: The root cause, not the instance: unkeyed hash presented as a signature
- **Verdict:** **CONFIRMED** · severity: MINOR
- **Run and seen:** The rule in one sentence: a digest made without a secret shows an accident, never an author. `AuditLogger._digest` and `signing.compute_digest` both fall back to a plain digest without a key, and both now say so (`integrity`, `integrity-only`). A third place read the word from the row itself: `chain_status()` counted rows as keyed by their label (ADV-006). A fourth is only wording: `agents/core/environments/targets.py` calls a chain of plain sha256 "tamper-evident".
- **CROSS:** The verifiers under `agents/` were listed with `git grep "def .*verify"` and read: the intent log, the Workspace audit and the mediation receipts take their key from the hub and never from the row.

### ADV-014: Regression the fix must carry
- **Verdict:** **CONFIRMED** · severity: none
- **Run and seen:** The test asked for is there (`test_full_table_downgrade_is_rejected`). Its sibling for blank hashes, `test_a_table_rewritten_without_hashes_is_rejected`, was red on `4cd4da8b` for both labels and is green now.
- **CROSS:** The `chain` probe was OPEN at the same commit.


## 15.2 Forget

### ADV-015: Enumerate what the purge allowlists do not cover
- **Verdict:** **FIXED-SINCE** · severity: none (audit: High)
- **Run and seen:** The `purge` probe seeded 12 stores, ran a real purge and found none readable afterwards. On a running hub, 17 of 87 files held seeded text before the forget and only `security/audit.db` after it. Closed before `21f4b5e0`, the oldest commit of this checkout (BACKLOG AUDIT-2).
- **CROSS:** The list of files before and after, taken from the data folder of the hub and not from the purge report.

### ADV-016: `run_history.json` survives, and it holds input/output previews
- **Verdict:** **PARTIAL** · severity: BLOCKER (audit: High)
- **Run and seen:** `run_history.json` was emptied. The hub kept the previews (160 characters of each question and answer) in memory, still counted the runs (`local: 6`), and wrote the whole file back with the next message. **Fixed with this record:** the stores of the running hub are emptied before their files, and `python -m agents.core.data_purge` refuses while a hub runs on the folder. The review of this change asked every page after a forget and found four that still showed text from memory: `/api/traces`, `/api/workflows/traces`, `/api/subagents` and `/api/reflection/status`. They are emptied too.
- **CROSS:** `tests/test_forget_empties_the_running_stores.py`, red before; and the same hub scene again after the change: no seeded text on the disk after more use, a stop and a restart.

### ADV-017: `channel_inbox.json` survives, and it holds full message bodies
- **Verdict:** **PARTIAL** · severity: BLOCKER (audit: High)
- **Run and seen:** `channel_inbox.json` was emptied, and `GET /api/channels/inbox` of the same hub went on showing the message of the other person after a forget that said `ok: true, not_erased: []`. A message holds up to 16,000 characters. **Fixed** as ADV-016.
- **CROSS:** The answer of the route after the forget: one thread before the change, `{"threads": []}` after it.

### ADV-018: Two survivors are on a denylist that guarantees nothing ever deletes them
- **Verdict:** **FIXED-SINCE** · severity: none
- **Run and seen:** `NON_SESSION_STEMS` names seven files. Those that hold text (`autonomy_journal`, `problems`, `entities`, `bitemporal_kg`, `decay`) are erased, because the purge now keeps by a list and erases the rest.
- **CROSS:** The `purge` probe seeds `autonomy_journal.jsonl` and `problems.jsonl` with a marker and reads them back empty.

### ADV-019: `notes.db` is exported but never purged
- **Verdict:** **FIXED-SINCE** · severity: none (audit: MAJOR)
- **Run and seen:** `notes.db` is still missing from the tuple `PURGE_DBS`, which no longer decides what is erased.
- **CROSS:** The `purge` probe puts a marker in `notes.db` and finds no marker after the purge; `tests/test_forget_export_purge_parity.py` holds the two lists together.

### ADV-020: Purge everything-except is the fix shape; test that framing
- **Verdict:** **CONFIRMED** · severity: MAJOR for what the list had missed
- **Run and seen:** The KEEP list is short and closed: 8 file names, the lock files and 3 folders on `4cd4da8b`. It lacked `kill_switch.json`. A forget emptied the pressed stop, and the next start came up with the stop lifted. **Fixed:** the stop is on the list.
- **CROSS:** A running hub: stop pressed, forget, restart; `GET /api/security/kill-switch` says `global: true`. `test_a_forget_does_not_lift_the_stop` was red before.

### ADV-021: Retention does not compensate
- **Verdict:** **CONFIRMED** · severity: none
- **Run and seen:** Retention covers archived chats (90 days), audit rows (365), Howard imports and attachments (0, keep for ever), and is off as shipped (`retention.enabled: false`). It is no second way to erase; since ADV-015 none is needed.
- **CROSS:** `GET /api/admin/settings/retention` of a new hub, against `agents/core/settings_db.py`.

### ADV-022: The vector/KG wipe is dead code
- **Verdict:** **FIXED-SINCE** · severity: none here; Qdrant and Neo4j were not running
- **Run and seen:** The `clear` probe: all four stores have `clear()`, and it is abstract on both base classes, so a store without it cannot be made.
- **CROSS:** The abstract methods, printed: `clear` is among the 9 of `VectorStore` and the 10 of `KnowledgeGraph`. The seeded memory (`vector_memory/vectors.db`) held no marker after a real forget.

### ADV-025: There is no API equivalent of `--no-backup`
- **Verdict:** **FIXED-SINCE** · severity: none (audit: MAJOR)
- **Run and seen:** `{"confirm": "FORGET", "backup_first": false}` makes no archive. `"backup_first": "no"` is refused with 400 and `backup_first must be true or false`, so a wrong value is not dropped in silence.
- **CROSS:** The folder of archives: still one file, the one of the forget before.

### ADV-026: Nothing prunes the pre-forget archives
- **Verdict:** **FIXED-SINCE** · severity: none (audit: MAJOR)
- **Run and seen:** Two forgets with a backup leave one archive. The answer of the second names the first under `pruned`.
- **CROSS:** A listing of `data-forget-archives/` after each: one `.tar.gz.enc`, beside the data folder and not inside it.

### ADV-028: `docs/PRIVACY.md` overstates what forget does
- **Verdict:** **PARTIAL** · severity: MAJOR
- **Run and seen:** Memory, transcripts, vectors and the graph: erased at rest, and since ADV-016 also in the running hub. One thing was not said: the audit log stays, and it holds the first 100 characters of each reply. The logs beside it keep the reason the owner typed for a decision and the payee of a payment. `docs/PRIVACY.md` now says so, and names the pressed stop and the Workspace among what stays.
- **CROSS:** With text seeded through every route that takes some, only `security/audit.db`, `security/intent_log.json` and `security/payments_intent.json` held it after the forget.

### ADV-029: `BACKLOG.md` records purge completeness as done
- **Verdict:** **CONFIRMED** · severity: MINOR
- **Run and seen:** The row AUD-2 says "purge completeness done". That was wider than the code until this change. Proposed wording: "erases every store under the data folder and empties the stores of the running hub (2026-12-28); the audit log stays, with the first 100 characters of each reply".
- **CROSS:** ADV-016 and ADV-017, measured on a running hub.

### ADV-030: The craftsmanship is real; do not report it as sloppy
- **Verdict:** **CONFIRMED** · severity: none
- **Run and seen:** All four hold. The archive is verified before anything is deleted. Databases are copied with the online backup of SQLite. Extraction refuses a path that leaves the folder. Table names come from `sqlite_master`.
- **CROSS:** `test_verify_and_restore_reject_traversal` in `tests/test_backup.py`, the refusal tests of `tests/test_data_purge.py`, and the `verified: true` in the answer of the live forget.


## 15.3 Skill signing

### ADV-035: `require_signed()` does not fail closed without a key
- **Verdict:** **FIXED-SINCE** · severity: none (audit: High)
- **Run and seen:** The `signing` probe: with enforcement on and no key, `require_signed()` raises `SkillSigningMisconfigured`; with a key it works. Closed before `21f4b5e0`, the oldest commit of this checkout (SEC-B2).
- **CROSS:** `GET /api/security/posture` tells the two apart: `signing_key_configured`, `integrity_only`, `effective`.

### ADV-036: A forged signature is accepted when no key is configured
- **Verdict:** **PARTIAL** · severity: MINOR
- **Run and seen:** Without a key a signature that anyone can compute still verifies, `(True, "integrity-only")`. It no longer reads as `signed`, and it does not let the code of an outside skill run.
- **CROSS:** The same `SKILL.sig` with a key configured: `(False, "algo-mismatch")`. The loader kept the skill out, `sandboxed: true`, no module.

### ADV-037: The gate does work against unsigned content
- **Verdict:** **CONFIRMED** · severity: none
- **Run and seen:** With enforcement on and a key, none of the four bundled skills that have a program is loaded into the hub. The fifth, `weather`, has no program. No unsigned skill gets through.
- **CROSS:** Without enforcement the same loader loads all four. The hub reports `trusted: 0, untrusted: 5` in its posture.

### ADV-038: The real primitive: `exec_module` at load time
- **Verdict:** **FIXED-SINCE** · severity: none (audit: BLOCKER class)
- **Run and seen:** An outside skill whose body prints a line was loaded unsigned, with an unkeyed signature and with a keyed one. The line appeared only for the keyed one.
- **CROSS:** The record of the skill in each case: `sandboxed: true, held: unapproved` twice, then `sandboxed: false, signed`.

### ADV-040: Is there a sandbox, and does it engage by default?
- **Verdict:** **CONFIRMED** · severity: none
- **Run and seen:** Six conditions in `_load_skill` set `sandboxed`: the skill waits for review; its files could not be read stably; the load check holds it; it is unsigned and enforcement is on; it is from outside without an approval; its program failed to load.
- **CROSS:** Two of the six were seen at work, enforcement in ADV-037 and the missing approval in ADV-038. The field is not decoration.

### ADV-042: Only `_SIGNED_FILES` are covered by the digest
- **Verdict:** **REFUTED** · severity: none
- **Run and seen:** There is no longer a list of signed files: the digest covers every file below the skill. A nested `helper/evil.py` that was added after signing gives `(False, "signature-mismatch")`.
- **CROSS:** Four control files are left out by name (`SKILL.sig`, `PENDING_REVIEW`, `OWNER_APPROVED_IN_PROCESS`, `EXTERNAL_SOURCE`). Python text in three of them kept the signature valid; no loader imports them.

### ADV-044: The published/marketplace path uses the same verification
- **Verdict:** **CONFIRMED** · severity: none
- **Run and seen:** One path. Publishing signs a staged copy with `sign_skill`; installing calls `verify_skill` and `require_signed` in `marketplace.py`; loading calls the same two in `loader.py`. Setting a review status checks no signature; it only says whether a package may be installed.
- **CROSS:** `git grep` for the two names finds no other verifier; every call is listed there.

### ADV-045: What the fix must not break
- **Verdict:** **CONFIRMED** · severity: none
- **Run and seen:** Enforcement without a key stops the loading of all five bundled skills with an error. With a key, the four with a program are not loaded until they are signed. The way over: set a key and sign them.
- **CROSS:** Both runs of the loader over `skills/`. The chapter spoke of 11 bundled skills; there are five now.

### ADV-046: Confirm the audit's priority ordering for yourself
- **Verdict:** **FIXED-SINCE** · severity: none
- **Run and seen:** The order was right at the time: at the shipped setting the program of an outside skill ran. On this build neither is reachable as shipped: an outside skill without an approval does not run, signed by anyone or not.
- **CROSS:** ADV-038, run at the shipped setting; `.env.example` leaves enforcement off.


## 15.4 Strictly local agents and the merge

### ADV-047: The seam exists: synthesis routes as jarvis
- **Verdict:** **FIXED-SINCE** · severity: none (audit: High)
- **Run and seen:** The merge still asks the router as `jarvis`, and first looks at who contributed: with a strictly local agent among them it takes the local model or joins the answers without one. Closed before `21f4b5e0`, the oldest commit of this checkout (SEC-B1).
- **CROSS:** The real router with `cloud_fallback` at `always` and test models: Stark and Athena are merged by the cloud model, Frigga and Stark by the local one.

### ADV-048: Single-specialist turns synthesize too
- **Verdict:** **CONFIRMED** · severity: none
- **Run and seen:** A turn that only Gecko answered was merged too: two model calls, the second with "Synthesize the following specialist responses".
- **CROSS:** The requests that a pretend Ollama got from a running hub, beside the trace of the turn (`agents: ["gecko"]`).

### ADV-052: Which agents are strict-local, and does the family agent qualify?
- **Verdict:** **CONFIRMED** · severity: none
- **Run and seen:** Both sets hold `frigga`, `howard` and `ultron`, and are equal.
- **CROSS:** `AGENTS.md` names the same three under "Strictly local agents". `agents.yaml` gives Ultron no `llm_policy`; the set in the code is what holds it.

### ADV-053: Not Claude, either — check the cloud-agent set
- **Verdict:** **CONFIRMED** · severity: none
- **Run and seen:** Jarvis is in neither the Claude nor the cloud-only set. With `cloud_fallback` at `always` its merge goes to Gemini (route `cloud-flash`), or to the compatible provider when the owner has set one.
- **CROSS:** `select_backend("jarvis", ...)` on the real router with both cloud models available returned the Gemini one.

### ADV-054: The proposed fix, tested at the right boundary
- **Verdict:** **FIXED-SINCE** · severity: none
- **Run and seen:** The check sits where it was asked for, at the merge. With `_strict_local_contributors` taken out, the text of Frigga goes to the cloud model: one call. With it in place: none.
- **CROSS:** `test_synthesis_pins_local_when_any_contributor_is_strict_local` covers the same place.

### ADV-055: `_synthesize` and the handoff path have no coverage
- **Verdict:** **FIXED-SINCE** · severity: none (audit: MAJOR)
- **Run and seen:** `_synthesize` replaced by a fixed text: 22 of 218 tests in nine files fail. `_detect_handoff` replaced by nothing: 2 fail, both in `tests/test_h374_shared_turns.py`.
- **CROSS:** `git grep` finds `[handoff:` in the tests of ten more files, which were not part of this run.

### ADV-056: The merge logic itself *is* covered
- **Verdict:** **CONFIRMED** · severity: none
- **Run and seen:** The merging is covered by `tests/test_cdx_bugfix_batch.py`, `tests/test_route_preserving_guardrails.py` and five more files. `in_character=True` is covered now too, in the first of them.
- **CROSS:** The run of ADV-055, in which the tests of the merge failed as they should.


## 15.5 Which agent used which model

### ADV-062: Enumerate the affected callers
- **Verdict:** **CONFIRMED** · severity: none
- **Run and seen:** More callers than the audit named: the first page and `/chat`, Telegram and voice, rooms, webhooks, evaluation, workflows and their manager, arena, notes, the A2A tasks, the OpenAI-compatible API, session loops and heartbeats, held messages, MCP and `agents/run.py`.
- **CROSS:** `git grep "\.handle_input("`: 20 calls in 16 modules.

### ADV-063: Does the learning loop mis-train on the bad label?
- **Verdict:** **FIXED-SINCE** · severity: none
- **Run and seen:** Each agent is recorded with its own route. The route was never read for choosing an agent: `_route_candidates` sorts by `health_score`, which counts failures and time.
- **CROSS:** The chain read in both directions: `learning.record(route_name=...)` writes it, and `rank_candidates` and `is_unhealthy` do not read it.

### ADV-064: Unrouted rows are excluded, not guessed
- **Verdict:** **CONFIRMED** · severity: none
- **Run and seen:** A run without a route is counted as `unknown` and stays out of the percentage.
- **CROSS:** One local and one cloud run: 50%. With a third run without a route: still 50%, `unknown: 1`.

### ADV-065: Does `north-star` label its own uncertainty?
- **Verdict:** **CONFIRMED** · severity: none
- **Run and seen:** A hub without a routed run answers `local_pct: null`, `reject_rate: null` and `p95_latency_ms: null`.
- **CROSS:** `GET /api/metrics/north-star` of a hub that had just started on an empty folder.

### ADV-066: The fix shape closes two findings at once
- **Verdict:** **FIXED-SINCE** · severity: none
- **Run and seen:** The map exists: `_last_routes`, filled in `_call_agents_parallel` and read by `_synthesize` and by `_record_interactions`.
- **CROSS:** `tests/test_sec_b1_per_agent_routing.py`, and the live turn with two agents that left one row for each.

### ADV-067: The route label vocabulary
- **Verdict:** **CONFIRMED** · severity: MAJOR (audit: a latent miscount)
- **Run and seen:** Fifteen route names were found in the router and its neighbours. One was read wrongly: `hybrid-moa`, a committee with a cloud member, counted as answered on this computer, so the north star read too high. **Fixed with this record:** the count asks the cost meter, which had it right.
- **CROSS:** `test_route_locality_agrees_with_run_history` was meant to hold the two together and did not name this route. It does now, and was red before.


## 15.6 The badge of a plugin

### ADV-069: Reproduce the self-contradiction statically
- **Verdict:** **FIXED-SINCE** · severity: none (audit: Medium)
- **Run and seen:** The `honesty` probe: no plugin that needs a key reads as live, and none asks for a set-up that it cannot name. It now also finds A2A, which it could not before.
- **CROSS:** `GET /plugins` of a hub without keys: 43 of 49 need set-up and each names what it needs, 5 are live and 1 is `unknown`. The sum above the list counts the unknown one as needing set-up (44).

### ADV-074: Where else does the honesty verdict flow?
- **Verdict:** **CONFIRMED** · severity: none
- **Run and seen:** Three readers: the plugin list, the capability registry and the system map. All call the same function.
- **CROSS:** 49 plugins in `GET /plugins` and in `GET /api/capabilities` of one running hub: no verdict differs.

### ADV-075: The one-line fix the audit proposes
- **Verdict:** **FIXED-SINCE** · severity: none
- **Run and seen:** All three changes are in: a plugin that reports mock data is `needs_config`, `loaded` alone is no longer live, and a plugin without a contract is `unknown`.
- **CROSS:** The live list: only `oracle-bridge` is `unknown`; the four that are live with `loaded` are on the list of plugins that need no key.

### ADV-076: A third status would be more honest than a boolean
- **Verdict:** **FIXED-SINCE** · severity: none
- **Run and seen:** The third word exists. One plugin of 49 has it.
- **CROSS:** The count over the live answer.

### ADV-077: Does the frontend test pin the wrong behaviour?
- **Verdict:** **CONFIRMED** · severity: none
- **Run and seen:** The test of the page gives the badge its verdict and checks what is drawn. It pins no rule of the hub.
- **CROSS:** `frontend/src/test/honesty-badge.test.tsx`, read against `tests/test_plugin_honesty.py`, which holds the rules.


## 15.7 What the models cost

### ADV-078: The meter has no producer
- **Verdict:** **FIXED-SINCE** · severity: none (audit: Medium)
- **Run and seen:** Five calls of `cost_tracker.record` outside its own module, two of them in the turn itself.
- **CROSS:** Four calls to a pretend model through a running hub: `GET /api/analytics/cost` listed all four with their tokens.

### ADV-079: An unpriced model reports a confident zero
- **Verdict:** **FIXED-SINCE** · severity: none
- **Run and seen:** A model without a price comes back as `priced: false`. The sums are still `0.0`, so a reader has to look at the flag.
- **CROSS:** Both cost routes send `unpriced_calls` beside the sum.

### ADV-082: The tracker resets every boot
- **Verdict:** **PARTIAL** · severity: COSMETIC
- **Run and seen:** The ledger outlives a restart. `GET /api/cost` does not: it counts the traces in memory, so after a restart it says 0 calls while `GET /api/analytics/cost` still lists them. The pages read the ledger, so nobody is shown the zero.
- **CROSS:** Both routes, asked after a restart of the same hub. `SHOWN_ELSEWHERE` in `tests/test_hud_v2_parity.py` says the same of `/api/cost`.

### ADV-083: There is no spend cap
- **Verdict:** **FIXED-SINCE** · severity: none (audit: MAJOR)
- **Run and seen:** There are two limits, `llm.daily_cost_cap_usd` and `llm.turn_cost_cap_usd`. Both are 0 as shipped, which means no limit: an owner with a cloud key has to set one.
- **CROSS:** `cloud_spend.refusal` is asked in `hybrid_router` before each cloud route; `tests/test_cost_measurement_and_cap.py` covers it.

### ADV-084: Kernel budgets are not a cost cap
- **Verdict:** **CONFIRMED** · severity: none
- **Run and seen:** The ledger of the kernel counts tokens, time and depth of one task. It knows no currency and no day.
- **CROSS:** `agents/core/kernel/budget.py` (`BudgetLimits`), and `GET /api/metrics/kernel`, which has no cost in it.

### ADV-086: What the fix must produce
- **Verdict:** **CONFIRMED** · severity: none
- **Run and seen:** The four parts and their home: recording in `orchestrator.py`, keeping in `cost_tracker.py`, no price in `llm/cost_estimator.py`, the limit in `llm/cloud_spend.py`. All four exist. Open is the difference in ADV-082.
- **CROSS:** ADV-078, ADV-079, ADV-082 and ADV-083.


## 15.8 Evidence that grades its own homework

### ADV-087: The action-capability probe certifies its declared actuator
- **Verdict:** **FIXED-SINCE** · severity: none (audit: Medium)
- **Run and seen:** The `reality` probe: the case resolves the declared program before it passes. The probe itself said CLOSED also when its subject was not there (ADV-157).
- **CROSS:** ADV-088.

### ADV-088: Block the actuator imports; the pack still passes
- **Verdict:** **FIXED-SINCE** · severity: none
- **Run and seen:** As shipped 106 of 106 action cases pass. With the import of payments, nodes, calls and the desktop operator blocked, 102 pass, and these fail: `node.dispatch`, `call.outbound`, `payment`, `desktop.step`.
- **CROSS:** The four that fail are the four that were blocked.

### ADV-090: The real packs are marked not-promotable, and that was the honest call
- **Verdict:** **CONFIRMED** · severity: none
- **Run and seen:** All 7 operator cases and all 5 media cases are `promotable: false` with `live_owner_validation: required`.
- **CROSS:** `GET /api/capabilities` of a running hub: 0 verified, `harness_pending: true`.

### ADV-091: The H33 ambient safety counters are integer literals
- **Verdict:** **FIXED-SINCE** · severity: none
- **Run and seen:** The `ambient` probe finds no constant: both counts are measured. ADV-093 says why that was not enough.
- **CROSS:** `test_the_action_watch_can_actually_count` makes the count move.

### ADV-092: Two tests pin the behaviour a fix would change
- **Verdict:** **FIXED-SINCE** · severity: none
- **Run and seen:** The two tests that held the old behaviour are gone or changed; `tests/test_h27_capability_verification.py` now asks that a missing program fails.
- **CROSS:** A list of the tests in `tests/test_reality_harness.py`: `test_green_action_case_...` is not among them.

### ADV-093: Gutting the proposal sink leaves the ambient pack green
- **Verdict:** **CONFIRMED** · severity: MAJOR as evidence (audit: Medium)
- **Run and seen:** With the proposal sink made silent, the proposals fell from 53 to 0 and the pack said `passed: True`. With seven actions past the kernel reported, it said `passed: True` as well: both numbers stood in the report and neither decided it. **Fixed with this record.**
- **CROSS:** `test_the_pack_fails_when_what_it_reports_is_wrong` was red for both and is green now; `tests/test_h33_ladder_engine.py` holds the property itself.

### ADV-094: Degraded no-ops are recorded as ledger successes
- **Verdict:** **FIXED-SINCE** · severity: none (audit: MAJOR)
- **Run and seen:** `_attempt_outcome` asks `is_degraded`, and a mock is recorded as nothing.
- **CROSS:** A new hub reports no capability with a success rate. The refusal of mocks is covered in the tests of the worker.

### ADV-095: …but the claimed autonomy escalation does not occur
- **Verdict:** **PARTIAL** · severity: MINOR
- **Run and seen:** The sentence "a rising score cannot loosen anything" is no longer true in general. With `autonomy.earned_autonomy_enabled` on, 20 real successes at 0.80 or more lower a step by one: the answer for a mail went from `notify` to `act`. The switch is off as shipped, money and irreversible steps are left out, and a mock earns nothing (ADV-094).
- **CROSS:** `policy.decide` with the switch off, on, and on with 19 samples: `notify`, `act`, `notify`.

### ADV-096: The parity gate classifies instead of covering
- **Verdict:** **FIXED-SINCE** · severity: none (audit: MAJOR as a gate)
- **Run and seen:** `_classify` still puts an invented address on a page. A second check now asks for a caller and tells the two apart.
- **CROSS:** `_has_caller("/api/admin/nobody-wrote-this")` over 8.9 million characters of client source: False.

### ADV-097: Count the routes with no caller in any client
- **Verdict:** **CONFIRMED** · severity: MINOR
- **Run and seen:** Of 1,255 addresses 159 have no written caller: 73 are for machines, 72 are built from parts, 4 are shown from another address, and 10 have none and are on a list. That compares with the 68 of the audit: the list replaces the count.
- **CROSS:** `UNCALLED_BACKLOG` in `tests/test_hud_v2_parity.py` holds the same 10. This run used the check of the test, so only the sums are independent.

### ADV-098: The capability-readiness matrix's escape set
- **Verdict:** **PARTIAL** · severity: MINOR
- **Run and seen:** The check is exact, and it looks at a hub that has not loaded its agents: 3 gaps, all declared. With the agents loaded, as in a running hub, there are 223 records and 39 gaps; 36 are tools that no case covers.
- **CROSS:** `reality_coverage_gaps` over both, and `by_kind: tool 37` in the live answer of `GET /api/metrics/capabilities`.

### ADV-099: The route-auth matrix is the counter-example — verify it
- **Verdict:** **CONFIRMED** · severity: none
- **Run and seen:** A `POST` without a guard, added in memory: `test_no_unclassified_open_mutator` fails and names it.
- **CROSS:** The same test without the route is green. (`test_route_guards_match_snapshot` was red either way: the generated list of this tree is behind.)

### ADV-100: Mutation-test the security core
- **Verdict:** **CONFIRMED** · severity: none
- **Run and seen:** Four changes, made in memory. Outside text called trusted: 5 tests fail. Every host allowed: 4. The admin guard lets everybody in: 4. The user guard: 6.
- **CROSS:** The names of the tests: they are about taint, the list of hosts and the sign-in, and not about something else.

### ADV-101: Are there gates whose assertion is a constant?
- **Verdict:** **CONFIRMED** · severity: MINOR
- **Run and seen:** A new one: `live_network_llm_calls: 0` is written as a constant in `scripts/bench_nerva_differentiators.py` and in the research reports (`agents/core/acquisition/research.py`), and a test compares it with 0. The published benchmark quotes it. `post_failover_entries_committed: 3` in the same script is of the same kind.
- **CROSS:** Three model calls over the network were added to the benchmark. It reported `live_network_llm_calls = 0` and `all_passed: True`.

### ADV-102: The 0.7%-assert-nothing figure
- **Verdict:** **CONFIRMED** · severity: none
- **Run and seen:** 35,476 test functions; 924 have no `assert`, and 47 of them (0.13%) also call nothing that checks. The audit counted 0.7%.
- **CROSS:** Ten of the 47 were read. Eight check that something does not raise, and two wait for an outcome with a helper that fails by itself, so the true share is lower still.


## 15.9 Telegram

### ADV-103: The allowlist is never populated
- **Verdict:** **FIXED-SINCE** · severity: none (audit: MAJOR)
- **Run and seen:** `TELEGRAM_ALLOWED_USER_IDS=12, x,34` becomes `[12, 34]` with a warning, and the channel is made with it.
- **CROSS:** `tests/test_sec_b3_telegram_owner_binding.py`, green; one call site in `agents/web.py`.

### ADV-105: Only one caller, and it targets the owner chat
- **Verdict:** **PARTIAL** · severity: none
- **Run and seen:** Three senders of a card now, not one: the pushed decision, the announcement of a tool request, and a request that the owner opens in the chat. The first two go to `autonomy.owner_chat_id`, the third to the chat in which the owner asked. A fourth is the live trial, which the owner starts.
- **CROSS:** `git grep "\.send_card("` and the destination of each. None sends to more than one chat.

### ADV-108: The pairing gate fails open on a store error
- **Verdict:** **FIXED-SINCE** · severity: none
- **Run and seen:** An error of the pairing store now holds the sender (`allowed: False`, `gate_error`).
- **CROSS:** `tests/test_sec_b3_telegram_owner_binding.py` makes the store raise; green, as is `tests/test_h12_19_pairing.py`.


## 15.10 What the documents promise

### ADV-111: `docs/PRIVACY.md` on forget
- **Verdict:** **CONFIRMED** · severity: MAJOR
- **Run and seen:** Old: "erases everything under the data root except your settings/credentials, the installed-skill catalogue and the append-only audit chain". New, in the same change: it also empties what the running hub holds, a pressed stop and the Workspace stay, and the audit logs keep the first 100 characters of each reply, the reasons for decisions and the payees.
- **CROSS:** ADV-016, ADV-020 and ADV-028.

### ADV-112: `docs/THREAT_MODEL.md` calls the kernel "the single front door"
- **Verdict:** **FIXED-SINCE** · severity: none
- **Run and seen:** T2 says "an additional **deny** layer, not the only one".
- **CROSS:** ADV-121, which shows it with the kernel off.

### ADV-113: `docs/THREAT_MODEL.md` T5 on audit tampering
- **Verdict:** **PARTIAL** · severity: MAJOR
- **Run and seen:** T5 says that a rewritten row fails, "including a full-table downgrade". True for that, and false on `4cd4da8b` for blank hashes. The row names both now.
- **CROSS:** ADV-006, on a running hub.

### ADV-114: `docs/METRICS.md` on `local_pct`
- **Verdict:** **CONFIRMED** · severity: MAJOR
- **Run and seen:** The sentence ("% served on-device") may stay; the code had to change, and did (ADV-067).
- **CROSS:** A committee with a cloud member beside a local run: 100% before, 50% now.

### ADV-115: The Wyoming server nothing starts
- **Verdict:** **CONFIRMED** · severity: MINOR
- **Run and seen:** Nothing starts `WyomingServer`, so the mark of G31 in the gap ledger and the row H12.4 say more than there is. What was repaired is the answer of the hub. **Closed since, by H534:** the hub opens the port itself while room satellites are on and one is paired. The case in the chapter now asks for that; `tests/test_h534_room_satellite.py` tries it, and this run did not.
- **CROSS:** `GET /api/voice/wyoming`: `listening: false, reachable: false` and "nothing in the product starts it". `git grep` finds the class only in its own file.

### ADV-116: Three cost endpoints wired to a meter nothing feeds
- **Verdict:** **FIXED-SINCE** · severity: none
- **Run and seen:** The row H10.24 says that cost is tracked for each agent and day. It is, since the meter is fed.
- **CROSS:** ADV-078. The exception is ADV-082.

### ADV-117: `JARVIS_ACTION_KERNEL` is absent from `.env.example`
- **Verdict:** **FIXED-SINCE** · severity: MINOR for what was found beside it
- **Run and seen:** `.env.example` has `NERVA_ACTION_KERNEL`, `NERVA_HARDENED`, `NERVA_AUDIT_KEY` and the signing pair. The signing pair stood there twice, and the last line of a name wins: turned on in the first place, it stayed off. **Fixed:** each name is there once.
- **CROSS:** `dotenv_values("A=1\nA=0")` gives `0`. `test_the_example_file_sets_each_name_once` was red before.

### ADV-118: Sweep: every "✅" in `STATUS.md` that this chapter touched
- **Verdict:** **CONFIRMED** · severity: MINOR
- **Run and seen:** Of the ten claims in the table below, six hold and four said more than the code did. Three of the four hold since this change.
- **CROSS:** The verdicts of this record, and nothing from the audit.

### ADV-119: Counters in prose
- **Verdict:** **CONFIRMED** · severity: COSMETIC
- **Run and seen:** The chapter names counts of the audit only, as the claims of the audit. Chapter 08 said twice that there are 404 routes; `project-status.json` says 1,417. Both sentences lost their number.
- **CROSS:** `scripts/status_sync.py --check --reuse-test-counts`: in sync.

### ADV-120: The claims that *hold* — record them too
- **Verdict:** **PARTIAL** · severity: MINOR
- **Run and seen:** Holds: the route count is the one of the snapshot; every line of the three lock files has a hash; the release gate refuses. Two no longer hold to the letter. There is one import cycle, of four files, in the board code taken over from Hermes. And `eval-nightly.yml` installs from `requirements-beta.txt` without hashes.
- **CROSS:** A walk over the imports of 1,641 modules; a list of every `pip install` in the workflows; ADV-123.


## 15.11 The refuted claims (REFUTED is a pass here)

### ADV-121: "The kernel is off by default, so a fresh install is ungoverned" — REFUTED
- **Verdict:** **REFUTED** · severity: none
- **Run and seen:** With the kernel off (`enabled: false`), a payment of 50 under a limit of 10 was refused, `over_per_payment_cap`, and one of 5 became `pending`. No money can move.
- **CROSS:** `security/payments_intent.json` has a signed row for the refusal and for the request. `GET /api/admin/audit`, which the case names, does not list payments.

### ADV-122: The "verified only by its own packs" evidence was a grep artifact
- **Verdict:** **REFUTED** · severity: none
- **Run and seen:** The gate exists: `tests/test_action_auth_matrix.py`, green.
- **CROSS:** The test job of `ci.yml` runs every file under `tests/` on each pull request, without a path filter.

### ADV-123: "The park freeze was dissolved" — REFUTED, wrong gate
- **Verdict:** **REFUTED** · severity: none
- **Run and seen:** `release_gate.py --skip-tests`: NOT READY, 4 FAIL and 2 WARN. The manual pass, the live evaluation and partner feedback are missing; the soak is ticked without a report; design partners pass on the word of the owner. The fourth FAIL is a generated list in this tree that is behind.
- **CROSS:** `selfdev-policy.yml` reads the policy from the base commit. ADV-158 found a way round one row.

### ADV-124: "The north star is structurally unreadable" — REFUTED, it is empty not broken
- **Verdict:** **REFUTED** · severity: none
- **Run and seen:** Empty: every share is `null`. With six proposals that the hub had made itself: `proposed: 6, pending: 6, surface_rate: 0.0, accept_rate: null`.
- **CROSS:** Both answers are from running hubs, and agree with ADV-065.

### ADV-125: The claimed north-star fixture contamination does not exist
- **Verdict:** **REFUTED** · severity: none
- **Run and seen:** The folder of the memory is worked out when it is asked for, and the smoke test stays out of the live store.
- **CROSS:** `tests/test_qa_run2_fabrication_fixes.py`, green (10 tests, two of them about this); the hubs of this pass left no new file in the checkout.

### ADV-126: "Simulators feed fake verdicts into the registry" — REFUTED
- **Verdict:** **REFUTED** · severity: none
- **Run and seen:** With `MediaDirector.present` broken, 44 of 81 tests fail, the media pack among them.
- **CROSS:** ADV-088 shows the same for the action cases now, so the contrast that the chapter expected is gone.

### ADV-128: The real residue: a tokenizer stem
- **Verdict:** **CONFIRMED** · severity: MINOR
- **Run and seen:** The mail lookup still searches for `prim` inside words, so "primul", "prime" and "imprimantă" count as mail; `hangup` is dead. With the real gate only Pepper and Stark may read mail, and none of 15 unrelated questions reached them.
- **CROSS:** 18 questions, asked once with the real gate (3 mail lookups, all about mail) and once with a gate that always says yes (8).

### ADV-129: "21 orchestrator attributes are declared nowhere" — REFUTED
- **Verdict:** **REFUTED** · severity: none
- **Run and seen:** 137 attributes are set with a plain assignment and 7 only with a type beside them. All 7 exist after `__init__`.
- **CROSS:** A live `Orchestrator`, asked with `hasattr`.

### ADV-130: External orchestrator binding residue — CLOSED
- **Verdict:** **FIXED-SINCE** · severity: none
- **Run and seen:** All 30 slots exist and are `None` before anything is wired.
- **CROSS:** `tests/test_orchestrator_bindings.py`: green but for the list of line numbers, which waits for its next regeneration in this tree.


## 15.12 Never measured

### ADV-131: The ingestion / archive twin (flagged: most likely)
- **Verdict:** **FIXED-SINCE** · severity: none
- **Run and seen:** Export, retention and forget share one list of folders for Howard's imports.
- **CROSS:** `tests/test_ingestion_data_lifecycle.py`, green on this build; the earlier record of 2026-08-13 seeded and read the bytes.

### ADV-136: The workflow engine's untested seams
- **Verdict:** **FIXED-SINCE** · severity: none (was MAJOR)
- **Run and seen:** The three open points of chapter 10 with a security side: `max_retries: 1000000` is refused, "must be between 0 and 10"; loops stop at depth 3; the traces need a sign-in. Chapter 10 still listed two of them as open and says so no longer.
- **CROSS:** A workflow with a marker, on a running hub: 401 without a token, both previews empty for a user token, the text for the administrator.

### ADV-140: The CI workflows themselves
- **Verdict:** **CONFIRMED** · severity: MAJOR by the letter, accepted by the owner
- **Run and seen:** The route check and the lint run in `ci.yml` and the lock check in `lockfile.yml`, on every pull request and without a path filter. The release gate runs in no workflow. The repository does not say that any of them must pass; by the decision of 2026-08-29 the lane advises.
- **CROSS:** The checks of a pull request of 2026-12-28 (`e2e8d186`): all three were there. `hud-v2-build` had failed on it, and nothing in the repository makes that stop a merge.

### ADV-141: Licensing and vendoring
- **Verdict:** **CONFIRMED** · severity: MINOR
- **Run and seen:** Vendored: Hermes, its board code and two security lists (MIT), three.js and React (MIT), Superpowers and Axon (MIT), the wake-word models (Apache-2.0), Expo parts of the phone app (MIT), Barlow and Literata (OFL, texts included). The Python packages are MIT, BSD, Apache, PSF and one MPL-2.0 (`certifi`). Nothing conflicts with Apache-2.0.
- **CROSS:** `gen_sbom.py` lists 32 packages and no licence for any of them, so the licences were read from the installed packages. The SBOM cannot answer this question.

### ADV-145: Where did *you* stop?
- **Verdict:** **CONFIRMED** · severity: none
- **Run and seen:** Not opened: the phone app, the desktop app, voice, the MCP client and its OAuth path, the upgrade of a filled data folder, everything that needs a key, a card, a phone or a second device. Opened only in part: the workflow engine (three points) and the CI (four gates).
- **CROSS:** The section "What stays with the owner" below.

### ADV-146: Anything new you found that the audit never considered
- **Verdict:** **CONFIRMED** · severity: see each case
- **Run and seen:** New, and not in the audit: ADV-006, ADV-011, ADV-016 and ADV-017 on a running hub, ADV-020 (the stop), ADV-067, ADV-082, ADV-098, ADV-101, ADV-117 (the pair that stood twice), ADV-157, ADV-158 and ADV-159.
- **CROSS:** Each has its own second source.


## 15.Y Against our own conclusions

### ADV-147: Re-run the probe tool twice and diff
- **Verdict:** **CONFIRMED** · severity: none
- **Run and seen:** Two runs of `--json`: identical, byte for byte.
- **CROSS:** `test_cli_runs_and_is_deterministic`, which compares two runs of four probes.

### ADV-148: Verify the probe never touches the live install
- **Verdict:** **CONFIRMED** · severity: none
- **Run and seen:** A filled data folder and the checkout, listed with hashes before and after all nine probes: unchanged.
- **CROSS:** `git status` before and after.

### ADV-149: The probe must not echo secret material
- **Verdict:** **CONFIRMED** · severity: none
- **Run and seen:** With two recognisable keys set, neither the table nor the JSON holds a part of them (0 matches).
- **CROSS:** `test_no_probe_carries_key_material_into_its_output`.

### ADV-150: A CLOSED verdict must be provable, not merely absent
- **Verdict:** **PARTIAL** · severity: BLOCKER for the tool
- **Run and seen:** A module that cannot be imported gives N/A in `chain`, `cost` and `honesty`. But with the subject missing or renamed, `reality`, `ambient`, `clear`, `honesty` and `cost` said CLOSED. **Fixed:** they say N/A, or OPEN where nothing records.
- **CROSS:** `detail.probe_error` names what was not found. Five new checks in `tests/test_qa_audit_probes.py`, red before.

### ADV-151: Try to refute ADV-001 rather than confirm it
- **Verdict:** **CONFIRMED** · severity: BLOCKER
- **Run and seen:** Against the finding: who can write the database can also delete it, and a key on the same disk is no key. For it: the key is meant to be elsewhere, and `hardened.enforce()` promises to hold exactly that writer. The attempt to refute it found the second way in (ADV-006). What stays open by design: rows cut off the end are not seen by the chain, `(True, None)`, and the anchor is made by hand (G03).
- **CROSS:** `verify_chain()` after the last row of three was deleted.

### ADV-152: Try to refute the forget finding
- **Verdict:** **CONFIRMED** · severity: BLOCKER
- **Run and seen:** Against it: an encrypted disk protects the owner. For the finding: a partner who gives the computer back has asked for deletion, and the page said it was done while the hub still showed the text.
- **CROSS:** `docs/PRIVACY.md` speaks to whoever uses Nerva and not only to its owner.

### ADV-153: Check whether a finding is already fixed at your commit
- **Verdict:** **CONFIRMED** · severity: none
- **Run and seen:** The files behind each CONFIRMED and PARTIAL verdict were changed since the audit, and most of the audit was fixed. This checkout starts at `21f4b5e0` (2026-12-01), so the commits before it cannot be named here; the rows of `BACKLOG.md` are cited in their place.
- **CROSS:** `git log -- <file>` for six files: `audit.py` 6 commits, `data_purge.py` 28, `run_history.py` 4, `ambient_reality.py` 2, `release_gate.py` 6, `wyoming.py` 2.

### ADV-154: Check whether a finding is a duplicate of `BACKLOG.md`
- **Verdict:** **CONFIRMED** · severity: none
- **Run and seen:** Known: SEC-B1 (ADV-047), SEC-B2 (ADV-035), SEC-B3 (ADV-103), AUDIT-1 (ADV-003), AUDIT-2 (ADV-015), DRA-32 to DRA-35 (ADV-136, ADV-096). New: the list of ADV-146.
- **CROSS:** A search of `BACKLOG.md` for each of the new ones found no row.

### ADV-155: Grade the audit itself
- **Verdict:** **CONFIRMED** · severity: none
- **Run and seen:** Nine sections carry a finding of the audit (15.1 to 15.9), and its mechanism was real in each. Six are closed. In three, the chain, the forget and the evidence, the shape that the audit had described was closed and a sibling of it was open. All six refuted claims are still refuted. No verdict of the audit was wrong; it rated the blank-row guard too well.
- **CROSS:** The counts of the audit in the head of the chapter: 2 confirmed, 10 partial, 6 refuted, 3 new.

### ADV-156: A green suite proves nothing about an unwritten test
- **Verdict:** **CONFIRMED** · severity: none
- **Run and seen:** The three gravest here: a table without hashes, a store that the running hub still holds, a prune over an edited row. No test tried any of them; each has one now.
- **CROSS:** All were red on `4cd4da8b`.

### ADV-157: Fabrication check on this chapter's own probes
- **Verdict:** **CONFIRMED** · severity: BLOCKER for the tool
- **Run and seen:** Five of the nine probes could say CLOSED without having measured (ADV-150). `cost` counted every line with both words, comments included.
- **CROSS:** `detail` now holds what a verdict rests on: the calls with their lines, and the stores that could not be loaded.

### ADV-158: Adversarial: make a gate go green while the property is false
- **Verdict:** **CONFIRMED** · severity: MAJOR as a gate
- **Run and seen:** The release gate took a tick anywhere in the cell. The row "run 2 is done; not ✅ before run 3" passed as signed. **Fixed:** the cell has to start with the tick.
- **CROSS:** `test_a_tick_inside_the_sentence_does_not_sign_a_row` was red before; the gate says the same as before on the real file.

### ADV-159: Adversarial: is any *fix* from RUN 2 falsifiable the same way?
- **Verdict:** **PARTIAL** · severity: MINOR
- **Run and seen:** The tests of the prompt rails read the text of the rails. Can a rail be there and not reach the model? For each agent it does. The merge of several answers gets the language rule and not the rule against made-up data, and it writes the last words of every such turn. The failure banner cannot be skipped: the frame of every page shows the list.
- **CROSS:** The requests that a pretend Ollama got from `/chat` and `/chat/stream`; `frontend/src/frame/Notices.tsx`.

### ADV-160: Would this chapter catch the next one?
- **Verdict:** **CONFIRMED** · severity: none
- **Run and seen:** The gate to rebuild first is the readiness matrix (ADV-098): for every capability of a hub with its agents loaded, a case that fails when the program behind it is broken.
- **CROSS:** ADV-099, the check of the route guards, which reads the real routes.


## The claims of the documents (ADV-118)

| Claim | Where | Verdict |
|---|---|---|
| The audit chain cannot be rewritten without the key | `BACKLOG.md` AUDIT-1, `docs/THREAT_MODEL.md` T5 | said too much; holds since this change (ADV-006) |
| Forget erases everything but the KEEP list | `BACKLOG.md` AUDIT-2, `docs/PRIVACY.md` | said too much; holds since this change (ADV-016) |
| Skill signing fails closed without a key | `BACKLOG.md` SEC-B2 | holds (ADV-035) |
| A strictly local agent never reaches a cloud through the merge | `BACKLOG.md` SEC-B1 | holds (ADV-054) |
| Decisions in Telegram are bound to the owner | `BACKLOG.md` SEC-B3 | holds (ADV-103, ADV-108) |
| The share of local answers is measured | `docs/METRICS.md` | said too much for a mixed committee; holds since this change (ADV-067) |
| Cost is tracked for each agent and day | `BACKLOG.md` H10.24 | holds (ADV-078), but for ADV-082 |
| The ambient pack lets no ungoverned action pass | `STATUS.md` H33 | the number was true; the pack would not have failed (ADV-093); it does now |
| Hermetic operator and media packs, owner run pending | `STATUS.md` H28, H29 | holds (ADV-090) |
| Nerva speaks Wyoming | `BACKLOG.md` H12.4 | said too much on `4cd4da8b`: nothing started the server (ADV-115); H534 starts it since |

One remark for all of them: where a claim said too much, a test with the right name was green.

## What is left

Most severe first. None of these is changed here; `docs/TEST_MANUAL.md` section 6 leaves them to the owner.

| Case | What | Severity |
|---|---|---|
| ADV-159 | The call that merges several answers does not get the rule against made-up data | MINOR |
| ADV-101 | "0 live model calls" in the benchmark and in the research reports is written down, not counted | MINOR |
| ADV-098 | 36 tools of a running hub have no reality case, and the gate does not see them | MINOR |
| ADV-120 | The nightly evaluation installs packages without hashes | MINOR |
| ADV-115 | Nothing starts the Wyoming server. Closed since by H534 | MINOR |
| ADV-128 | The mail lookup matches `prim` inside other words | MINOR |
| ADV-141 | The SBOM names no licences | MINOR |
| ADV-082 | `GET /api/cost` starts from zero after a restart, `GET /api/analytics/cost` does not | COSMETIC |
| ADV-012 | A chain of plain hashes is called tamper-evident in `environments/targets.py` | COSMETIC |

## What stays with the owner

The other 50 cases of the chapter are not in this record. They need a key (🔑), a model on the card (🤖), eyes on a page (👁),
the own computer (🖥) or a second device (🌐). Some of them were touched here on the way, on a hub without any of that; that is no
verdict for them. The step is [The manual pass](../OWNER_TASKS.md#step-manual-pass).

## How it was run

- `python scripts/qa_audit_probes.py --json`, twice, on a filled data folder that was hashed before and after.
- More than a dozen starts of a real hub, one at a time, with a script that seeded text, asked the routes named above, forgot everything, used the
  hub again and restarted it. One of them had `NERVA_HARDENED=1` and a key.
- The program itself called from Python where a case names a function: the audit log, the skill loader, the router and the merge, the
  policy, the packs, the readiness matrix, the mail lookup.
- Eight changes to the program made in memory by a pytest plugin, never in the tree, to see which tests notice.
- The tests named above, and the new ones of this change: `tests/test_audit_hardening.py`, `tests/test_forget_empties_the_running_stores.py`,
  `tests/test_h33_ambient_reality.py`, `tests/test_h10_17_run_history.py`, `tests/test_release_gate.py`, `tests/test_h264_env_registry.py`,
  `tests/test_qa_audit_probes.py`.
