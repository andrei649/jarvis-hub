# Threat Model — Nerva

> What Jarvis defends, against whom, and the concrete mechanism for each threat. This is
> a living document grounded in the actual code (every mitigation links to the seam that
> implements it). Pair with [`SECURITY.md`](../SECURITY.md) (disclosure policy) and
> [`docs/PRIVACY.md`](PRIVACY.md) (data handling). Last reviewed: 2026-06.

## 1. System & trust boundaries

Nerva is **local-first and single-user**: it runs on the owner's machine, binds to
**loopback by default**, and treats the cloud as **opt-in per agent/plugin**. The trust
boundaries, from most to least trusted:

```
  owner (localhost) ─► Jarvis hub process ─► [ kernel mediation ] ─► local model server
                                              │                       (LM Studio / Ollama)
                                              ├─► local stores (memory.db, KG, transcripts, analytics)
                                              ├─► LAN devices (Pi, homebridge)                    [LAN-scoped]
                                              └─► cloud (LLM APIs, channels, OSINT)               [opt-in, allowlisted]
```

- **Inside the boundary (trusted):** the owner over loopback; the orchestrator + cabinet agents; local stores under the gitignored data root.
- **Mediated (semi-trusted):** plugins, MCP tools, channels — each runs under a declared network/data policy enforced at a choke point.
- **Outside (untrusted):** the public network; **untrusted external data** ingested by OSINT/WorldView and RSS/web fetches; any non-loopback caller.

## 2. Assets

| Asset | Why it matters |
| --- | --- |
| Personal memory / knowledge graph / transcripts | The most sensitive data; the whole product is built on it. |
| Credentials & secrets (API keys, channel tokens) | Compromise = impersonation + data exfiltration. |
| The host machine | Code execution (skills/sandbox/desktop control) could pivot to the OS. |
| Action authority | Autonomy can send messages, move money, post — misuse is high-impact. |
| The audit log | Tamper would erase the record of what happened. |

## 3. Threats & mitigations (mechanism, not aspiration)

| # | Threat | Mitigation (seam) |
| --- | --- | --- |
| T1 | **Data exfiltration** — a plugin/agent sends personal data off-box | Per-plugin **egress policy** (`plugin_gate.py` `NetworkAccess` NONE/LAN/RESTRICTED/FULL) enforced at the single client choke point (`http_client.py:_enforce_egress`, strict by default); **egress monitor** records every attempt and proves LOCAL_ONLY plugins make zero external calls (`observability/egress_monitor.py`, `GET /api/admin/network/calls`); SSRF-safe fetch (`plugins/websearch.py`). While the owner refuses websites or lists the only hosts programs may reach, commands, agent code, hooks, local MCP servers and pulled code are held to that too, or not started, and the Hermes worker is not started (`security/child_network.py`; every outbound rule with its test, the programs that are not held, and what is not covered: `docs/EGRESS_INVARIANTS.md`). |
| T2 | **Unauthorized privileged action** — autonomy acts without approval | The **action kernel** (`kernel.authorize`) is an additional **deny** layer, not the only one — with the kernel off, legacy payment contracts and approval queues still run, while MCP route mutation and local-model lifecycle fail closed. When enabled: kill-switch + capability + policy → `grant/deny/queue`; irreversible actions are queued for approval. `host.control` covers LM Studio/Ollama start/load/unload and the **action-auth matrix** (`test_action_auth_matrix.py`) fails CI if a privileged action bypasses the kernel. |
| T3 | **Runaway / unbounded consumption** (OWASP LLM) | The kernel **scheduler** (`kernel/budget.py`): per-task token/wall-time/recursion-depth ledger + a loop-wide **circuit breaker** that halts a runaway at the front door. Interrupt budget (≤4 proactive pushes/day) + per-plugin breakers. |
| T4 | **Secret theft at rest** | Credentials are **Fernet-encrypted** in `settings.db` (`settings_db.SECRET_KEYS`); backups are encrypted to `.tar.gz.enc` by default, leave out the generated backup key file and are not served for download when plain; the **secret broker** gates injection on approval and **redacts** values from logs (`security/secret_broker.py`). A credential inside ordinary text is masked before it is kept (`security/store_scrub.py`) or, where the text must come back exactly, encrypted in place with the at-rest key (`security/store_seal.py`); lists, cards and exports mask both. Residual: the at-rest key is a file beside the data unless `JARVIS_SECRET_KEY` is set, a rule finds ordinary ways to write a credential and not every way (`docs/PRIVACY.md`), and conversations saved before 2026-12-24 keep on disk what they hold (`test_h495_store_scrub.py`). |
| T5 | **Audit tampering** | The audit chain is **HMAC-SHA256** with an off-box key (`JARVIS_AUDIT_KEY`); a forged/edited row fails verification, including a **full-table downgrade** to unkeyed sha256, which verified until AUDIT-1 (`security/audit.py`, `test_audit_hardening.py`). **Without** a key the chain is integrity-only, not tamper-evident — anyone with file access can recompute it — and `GET /api/security/audit/verify` reports `tamper_evident` separately from `valid` so the two are not confused. |
| T6 | **Injection** — prompt / indirect / data-store | `GuardrailsEngine` REDACT/BLOCK; **Cypher** label/rel/key allowlist at the KG write chokepoint (`memory/graph.py`); **WKT** bounds-checking on untrusted OSINT coordinates (`wkt_guard`); cross-channel taint flag (partial — see §5). |
| T7 | **Sandbox escape** — untrusted skill/code | Containerized execution with **no network + read-only FS**, proven by a dedicated, un-skippable CI lane (`test_sandbox_isolation.py`, `RUN_SANDBOX_ISOLATION=1`). |
| T8 | **Network exposure** — a non-loopback bind leaks the API | Loopback default; `serve.assert_safe_bind()` **fails closed** on a non-loopback bind without a token; CSP + `X-Content-Type-Options`/`X-Frame-Options` headers (`_security_headers`); WorldView backend **fails closed** on `0.0.0.0` + empty secret. |
| T9 | **Credential/authZ abuse** — stolen token replays | Managed **token store** (hashed-at-rest, TTL, rotation revokes prior + the bootstrap env token); admin/user route-guard matrix (`test_route_auth_matrix.py`). |
| T9c | **Cross-identity transcript read** — a guest (user token, website visitor, webhook sender, non-owner MCP client) reads the owner's conversation, or has it in their prompt | H435 `session_access.py`: every stored message first records its surface and speaker; a user-token caller is bound to the guests' own conversation at `_user_guard`, and `http_owner_guard` refuses any conversation with an owner, outside, system or unrecorded speaker; text older than the first record is recorded as `unknown`, so a guest writing in it (while the opt-out below was on) never opens it. `turn_lease` asks again when a queued guest message gets its turn. A page that starts a turn or a tool call without naming anybody (rooms, arena, notes, builder, workflows, `/api/toolrpc/call`, a webhook's workflow) runs as that guest (`request_principal`): no recall block, no `session_search`, local models only (T9b). `MemoryManager.recall`, so `search_memory` too, drops messages of conversations the reader may not open. An MCP client is bound for the whole of `JarvisMCPServer.handle`, so a route it calls as a tool (`route_memory_search`) has the same reader as its `ask_*` turn, with a user token or an OAuth token without `mcp:owner`. Recall hits are filtered the same way (`reader_hits`), and `without_words` blanks what was said or asked for in traces, workflow and agent run history, the review queue, sub-agents, tool-call approvals, background tasks (title, decision reason) with their day report, receipts and intent log, missions, company runs, arena matches a guest did not start, saved workflows and skill bundles, companion hatch jobs, captured text, watchlist notes and reflection lessons; canvas elements and attachments are shown to a guest only when a guest made them (`may_see`), and generated media are left out of their gallery. The channel inbox (list, thread, reply), starting a reflection, running a saved workflow, and making, reading or running an eval dataset are refused, because the last two replay the owner's text to the model. The widget, webhooks (an agent or a workflow target) and non-owner MCP turns run on a conversation of their own, for MCP one per credential. None of them moves the hub's selected conversation, which reflection and a restart read, or becomes `latest`; conversations of the public doors are listed apart and archived after 7 idle days. Applies where an admin and a user credential are both configured; `memory.guest_conversations=shared` is the owner's opt-out. Residual: user-token holders are one principal and share their side; rooms, notes, Workshop projects, research reports, saved facts, the knowledge graph, the file vault and the connected Obsidian vault are shared pages, names of things (a companion, a profile, a device) are not hidden, a generated image can be opened by whoever has its random ID, and the assistant's answer to the owner in a room can repeat the owner's own conversation there; the hub's microphone cannot tell who speaks (`unknown`, treated as the owner's); a visitor's conversation is deleted only by the owner or by retention. Tests: `test_h435_transcript_surfaces.py`; `test_h435_guest_sweep.py` puts one sentence of the owner's into the stores and asks every GET, POST, PUT and PATCH route, chat command and offered MCP tool for it as a guest, new ones included; a page a guest can open on which the owner does not see the sentence fails it too, unless it is listed there with a reason. |
| T9b | **Cross-identity credential use** — a guest turn (household token, paired chat sender, non-owner API key) spends the owner's keys | H496 `security/credential_scope.py`: credentials resolve through the turn's principal; a guest turn is refused (`credential_not_shared`) at the cloud provider route (`llm/data_handling.authorize`), a bridged MCP server, a keyed web-search backend, a skill's stored setup values and a secret-broker handle, unless the owner shared that one integration (`POST /api/security/credential-shares`, recorded and audited) with every guest (`mcp:github`) or with that one guest (`mcp:github@telegram:7`, the channel and sender id `/whoami` shows). A one-guest grant is resolved per principal: another sender on that channel, the same id on another channel and a guest with no sender id (HUD user tokens, the widget) are refused. Tests: `test_h496_identity_credentials.py`. |
| T10 | **Path traversal** — `session_id`/file inputs escape the data root | Anchored validation (`^[A-Za-z0-9_-]+$`) at the persistence boundary (`test_session_traversal.py`). |
| T11 | **Supply-chain** — tampered dependency or CI action | Hash-pinned lockfiles (`--require-hashes`); SHA-pinned GitHub Actions; weekly scheduled CodeQL scan; SAST (bandit/semgrep) + secret-scan (gitleaks) + dependency-CVE (pip-audit) lanes on every PR (`AUD-10`, `.github/workflows/security.yml`) plus the lockfile-drift lane (`lockfile.yml`). *(2026-08-29: removed by owner decision (#981); restored 2026-09-02 (CTO decision D1) — they block a merge only once the owner marks them required in branch protection.)* |

## 4. Continuous verification (defense that can't silently rot)

Mitigations are pinned by **snapshot matrices** that fail CI on regression, the discipline
that drove `PENDING_GUARD` to empty in SEC-3:

- **Route auth** (`route_auth.json`) — every HTTP mutator is guarded.
- **Action auth** (`action_auth.json`) — every privileged action flows through the kernel.
- **Capability readiness** (`capability_readiness.json`) — no capability claims `VERIFIED` without a green reality-harness; no user-facing capability is left a stub.
- **Reality harness** (`reality_harness.py`) — proves rails against the real protocol, not mocks.

## 5. Residual risks & out of scope (honest)

- **Single-user model.** No per-user isolation/RLS today — one user per install (a 1.0 decision, ratified 2026-09-01: [`docs/decisions/2026-07-11-single-user-1.0.md`](decisions/2026-07-11-single-user-1.0.md) / H23.23). Multi-tenant is **out of scope** for 1.x; per-user isolation reopens only when a design partner needs several distinct people on one shared install.
- **Kernel default-off, with fail-closed MCP/local-model exceptions.** The action kernel (`JARVIS_ACTION_KERNEL`) remains opt-in for legacy action families; all privileged-action kinds are classified (zero `PENDING_KERNEL`). MCP mutating route tools and LM Studio/Ollama lifecycle are stricter: disabled/unavailable/raising kernel, `DENY`, and `QUEUE` all refuse before effect, and a durable authorization audit row must succeed before an explicit `GRANT` can mutate. A capability token is mandatory for admin.\*/kg.write; the already-authenticated operator route mints its own short-lived token when absent.
- **MCP `ask_*` calls persist conversation state and can carry one explicit host effect.** HTTP RPC identity is enforced at the transport through OAuth/user-token or the localhost boundary. The production runner writes the caller text before agent routing and normally writes the reply afterward; transcript persistence is outside the Action Kernel and has no mandatory pre-write security-audit row. Direct skill commands are refused. An explicit LM Studio/Ollama start/load/unload request is allowed only through `ask_jarvis`, and only after owner identity/local-boundary verification, `system-control` permission, the `host.control` contract, Action Kernel `GRANT`, and durable audit preflight; direct `handle_input(channel="mcp")` calls cannot manufacture that server-scoped authority. Transcript lifecycle follows `retention.enabled` plus `retention.conversation_ttl_days` (90-day configured default once retention is enabled; otherwise no automatic deletion), so MCP callers must treat prompts and replies as retained owner data.
- **Taint-tracking is a flag, not full data-flow analysis** (H23.6).
- **Physical/host compromise** (a rooted machine, a malicious OS) is out of scope — Jarvis trusts the host it runs on.
- **The cloud providers you opt into** (LLM APIs, channels) handle data under *their* policies once you enable them — see [`docs/PRIVACY.md`](PRIVACY.md).

## 6. Reporting

Vulnerabilities: see [`SECURITY.md`](../SECURITY.md) for the disclosure policy and supported-version window.
