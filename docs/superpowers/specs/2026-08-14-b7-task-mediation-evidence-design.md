# B7 task-persisted Ultron mediation evidence

**Status:** owner decisions recorded on #818; implementation authorized, default-off.

## Goal

Prove that each `TaskQueue`-persisted action classified `Mediation.KERNEL` was
authorized by the existing Action Kernel, bound to the exact queued task bytes,
validated again by the worker, and represented by tamper-evident persisted events.
B7 measures mediation; it does not widen authority or implement Night Shift.

## Non-goals

- No synchronous, workflow, facade, provider, scheduler, dashboard, or Night Shift
  expansion.
- No second policy or permission engine. `kernel.authorize()` remains the decision
  source; B7 only seals and validates its decision.
- No silent trust for legacy rows, raw enqueues, missing keys, or default-off state.
- No release, live-hardware, or universal-mediation claim.

## Owner decisions applied

1. Coverage is limited to persisted kinds that `kernel.registry.classify()` returns
   as `Mediation.KERNEL`.
2. The broker obtains a kernel decision first. A signed decision receipt is then
   verified and inserted with the task and initial event in one SQLite transaction.
   Server-owned origin and taint metadata are finalized before the kernel call, so
   the kernel action, receipt digest and persisted payload always name identical bytes.
3. `enforce` mode fails closed when the kernel, signer, receipt, or evidence write
   is unavailable. `off` is the compatibility default, not a proof state.
4. Pre-B7 classified rows without valid receipts become `quarantined`; they are
   never inferred governed or re-authorized in place.
5. `hold` is the rollback mode: it refuses new classified work and never claims or
   executes stamped work, while preserving every receipt/event/counter.
6. Queue, worker, kernel, metrics, and mediation evidence use `agents.core.*` as
   their canonical production identity; hostile import-order tests reject a split.

## Contract and persistence

`agents/core/autonomy/mediation.py` owns canonical serialization, digests, and
detached HMAC validation. It receives an existing owner-held signing primitive; it
does not decide policy. It also accepts a trusted monotonic latest-head adapter
whose durable state lives outside the rollbackable queue database. Enforce/hold
mode cannot bootstrap against a non-empty database without that anchor and fails
closed whenever the anchor is missing, unavailable, stale, or rejects an exact
compare-and-swap. A version-1 receipt binds:

- receipt and enqueue UUIDs;
- agent, kind, title, origin, scope and canonical payload digest;
- kernel verdict, kernel tier, effective policy/task tier, reason digest and policy
  revision (the effective tier may tighten, but never undercut, the kernel tier);
- issued/expiry time and single-use enqueue revision;
- signature over every field above.

`TaskQueue.initialize()` adds nullable task columns for the immutable digest,
enqueue identity/revision and receipt, plus `task_mediation_events`. Events bind
task/enqueue/receipt/execution identity, outcome, timestamp, previous event hash,
event hash and HMAC. Required outcomes are `governed`, `refused_unmediated`, and
`ungoverned_detected`; counters group only events whose chain and signature verify.
The signed SQLite chain head must also equal the external monotonic head before any
classified enqueue, refusal append, quarantine append, or claim. Advancing the
external head occurs before the SQLite commit: a crash can stop availability, but
cannot restore authority to an older valid database prefix.
Every candidate event time is compared with the last verified event before either
the SQLite row or external head can advance; a backward clock fails the transaction.

`enqueue_mediated()` verifies the receipt and exact proposed fields, then inserts
the task, receipt binding and enqueue event atomically. Raw `enqueue()` refuses a
classified kind in `enforce`/`hold` and persists `refused_unmediated`. An evidence
write failure rolls back the task insert.

`claim_mediated()` is one compare-and-set transaction. It reloads the persisted
row, validates signature, path-independent canonical bytes, policy revision,
expiry, task/payload/kind/scope identity, enqueue revision and absence of a prior
claim, then changes `approved -> running` and records `governed` with a fresh worker
execution UUID. Missing, forged, copied, replayed or modified receipts are
quarantined and recorded as refusal/detection; the executor is never called.

A receipt that is whole and only past its expiry is no sign of tampering. Its row ends as
`expired`, with no `ungoverned_detected` event: a waiting card at its deadline, which
`enqueue_mediated()` sets to the receipt's own expiry or an earlier one the owner chose, a late
accept at the accept itself, and an approved card that was held too long at the claim or at the
next start. "Whole" means that the signature, every task field, the scope, the policy revision and
the `authorized_enqueue` event still match; anything else past its expiry is quarantined as before.
A row that was `running` when the hub stopped stays `running` until the stuck-task reaper fails it;
its expired receipt lets nothing run.

## Runtime flow

`AutonomyWorker` receives an optional bound kernel and mediation authority. In
`off`, existing behavior stays unchanged. In `enforce`, `govern_enqueue()` and
`submit()` classify the server-owned kind, call the existing kernel, and:

- `DENY`: persist refusal, create no task;
- `QUEUE` or `GRANT`: seal the exact decision and call `enqueue_mediated()`;
- missing/disabled/failing kernel: persist refusal, create no executable task.

The existing autonomy policy may still tighten a kernel result, but never loosen
it. The receipt preserves the actual kernel tier and separately signs the effective
policy/task tier used for queue filtering and claim validation. Human approval
changes task state only; it does not rewrite the sealed receipt.
Payload edits require a new enqueue revision and kernel decision, never mutation of
the old governed row. `tick()` uses `claim_mediated()` before executing classified
tasks. `hold` reports them held without state mutation.

At startup under `enforce` or `hold`, the queue quarantines classified legacy rows
that lack a valid receipt, including approved/running recovery rows. A detector
persists `ungoverned_detected` for planted or externally modified classified rows;
no counter is calculated by subtraction or literal zero.
Once a row has any B7 binding field or task event, that provenance is an irreversible
mediation boundary. Mutating its current kind to an intentionally-direct kind cannot
route it around claim validation or the executor guard; it is denied and quarantined.

## Failure and concurrency model

- SQLite `BEGIN IMMEDIATE` plus the queue lock serializes insert, claim and event
  chain updates; schema discovery/migration is serialized by the database lock
  across processes rather than only by an interpreter-local lock.
- Event timestamps are nondecreasing. A regressing clock aborts before the external
  head compare-and-swap, so a method never returns new authority with an invalid chain.
- A trusted external latest-head store atomically compares and advances the signed
  `(version, sequence, event hash, count, signature)` tuple. Whole-file or complete
  signed-prefix SQLite rollback therefore denies instead of replaying authority.
- Receipt and event comparison uses constant-time HMAC verification.
- One enqueue UUID and revision can produce one task; one task/revision can produce
  one worker claim. A failed mediated execution is terminal in v1; retry requires a
  new kernel decision and enqueue revision, never reuse of the prior stamp for a
  different execution, task or payload.
- Restart reconstruction reads and verifies persisted rows only; process memory is
  not evidence. The external monotonic head is required durable authority state,
  not a derived counter or candidate database row.
- Corrupt schemas, malformed JSON, signing-key failure, evidence-write failure and
  classifier failure all deny or hold classified execution.

## Tests

Red-first tests cover missing/forged/copied receipts; task, payload, kind and scope
substitution; post-approval edit; stale revision/expiry; replay; concurrent double
claim; restart/retry; legacy approved/running quarantine; event-write rollback;
kernel off/unbound; raw enqueue and direct-executor bypass; event tampering; planted
ungoverned rows; real-event counters; hold rollback; and `core.*`/`agents.core.*`
import order. They also cover corrupt and replayed signed heads, total database-prefix
rollback, external-anchor outage/CAS refusal, orphan reconciliation, and concurrent
legacy-schema migration across real processes; kind-downgrade attempts; backward
clock claims; exact taint-marked kernel payloads; distinct signed kernel/effective
tiers; and pending-decision substitution without reauthorization. Adjacent queue/worker/broker/
action-auth/lifespan suites, Ruff, security gates, status synchronization and
exact-head hosted Windows/Linux CI remain required.

## Operating the mode

The mode is selected by the `JARVIS_TASK_MEDIATION` environment variable:
`off` (the default when the variable is unset, empty or whitespace-only), `hold`
or `enforce`. A value that is *set* but spells no known mode refuses the boot
(`SystemExit`), from `boot_guards.assert_parseable_posture_flags` at start-up and
from `resolve_task_mediation_mode` as the backstop: `off` is this flag's
unprotected position, so falling back to it on `JARVIS_TASK_MEDIATION=enfroce`
would silently disable every protection here. Same convention as the other
parse-critical posture flags (H23.30 / DRA-07 / DRA-14).

The trusted latest-head CAS store behind `MonotonicHeadAnchor` is
`agents/core/autonomy/mediation_head_store.py::FileMediationHeadStore`, writing
`<data root>/security/task_mediation_head.json` (with a sibling `.lock`). It is
deliberately a separate file rather than a row in `autonomy.db`: a head kept
inside the queue database rolls back with it, which is exactly the authority
restoration this design forbids. Each swap is guarded by an exclusive OS file
lock, re-reads the current head under that lock, refuses any non-monotonic
replacement, and lands via fsync + `os.replace` + directory fsync so the head is
durable before the queue's SQLite commit.

The notices the hub files on its own are admitted by exact kind: `monitor.alert`,
`monitor.recovery`, `monitor.log_spike`, `monitor.log_trend`, `monitor.log_daily` and
`tech_scout.finding`. Running one only records it: no web search and no model turn. A scout
finding carries web text, so it waits for the owner. Any other `monitor.*` kind is refused.
A health or event alert that the kernel denied (an engaged kill switch, for example) is not
filed again while its condition lasts; the refusal is logged and counted. The kernel's loop
breaker counts these notices too: more than ten of one kind within 60 seconds (many services
down and many urgent mails at once) open it, and it then refuses every new governed task,
further notices included, until an administrator resets it.

The owner's own requests that cannot be undone are admitted by exact kind as well:
`backup.restore`, `extensions.install`, `files.delete`, `files.rename`, `hooks.define`,
`hub.update_rollback`, `hub.update_trust`, `lsp.install`, `settings.retention` and
`skills.tap_add`. The receipt records what the kernel answered at intake; it is not the
decision. The card is tier three, so it waits for a person whatever the kernel and the
policy answer. The loop breaker counts these too: an eleventh request of one kind within 60
seconds (deleting many files one by one) opens it. A request over the signed-card bound
(about 60 KB, or one text of more than 16,384 characters) is refused as
`request_cannot_be_signed` and nothing changes. A receipt lasts 24 hours,
as for every mediated kind: a card accepted later than that is refused as expired, nothing
runs, and the request has to be made again.

A desktop plan and a spoken message are cards of their own kind, `toolrpc.desktop_run` and
`toolrpc.speak`, under the contracts of the effect they have: `desktop.step` and
`media.present`. Each runs once, in the worker's own pass, and only after a person's accept:
an accept written by the policy, the smart reviewer or another program moves and says
nothing. A tool request over the signed-card bound is answered `request_cannot_be_signed`.
Every desktop step also crosses the kernel by itself, so the loop breaker counts it, and it
counts the look at the screen before the first step too: the tenth step of a plan within 60
seconds is refused and opens the breaker. The nine steps before it have run by then.

`ambient.decision` only records what a monitor noticed. `ambient.action` is refused when it
runs, because the hub binds no silent action.

A meeting's action items (`create_task`), a cloud media request (`media.image`,
`media.thumbnail`, `media.video`) and the three cards of a room member on another machine
(`roompeer.invite`, `roompeer.confirm`, `roompeer.call`) are admitted by exact kind. Their
routes use the worker's governed intake, not the raw queue. A member's arguments keep their
taint mark, so its card always waits for a person. A refused request names its reason: per
action item for a transcript, and to the member for a remote call. All items of one
transcript count once for the loop breaker, so a long meeting does not open it. No provider
makes an image or a video from a `media.*` card yet: an accepted one is refused with that
reason, where the language model used to answer it with text. Cloud images and videos asked
for in chat or in Console have their own cards (`plugin.egress`).

`toolrpc.a2a_call`, `toolrpc.a2a_orchestrate` and `toolrpc.channel_send` are under the
contracts of their effects: `a2a.outbound` and `channel_send`. The names of MCP tools come
from the servers the owner connects, so the queue asks the running tool server: a kind
`toolrpc.<name>` is under the `tool.rpc` contract while a gated tool of exactly that name is
registered, and refused otherwise. There is no prefix rule. A tool can leave while its card
waits (a restart, a server that disconnected). The signed receipt then keeps the card from
being quarantined. The run of an MCP card looks for the tool again, so a card approved after
a restart runs before any chat turn, provided its server is offered again by then
(`JARVIS_MCP_AUTOCONNECT`, off by default, or the owner connects it). A tool that is gone, or
whose server is not connected yet, is answered `tool_not_allowed` and has to be asked for
again. One whose definition or access changed is refused.

Every `toolrpc.*` card and the kinds of this section wait for a person under `enforce`,
whoever proposes them: the policy alone would approve a tool named `..._search`.

`tests/test_mediate_desktop_and_speak_cards.py` reads every call that queues a task from the
source and fails when one can propose a kind without a classification. The kinds that are
still refused are listed there by name (`STILL_REFUSED`). It does not see a proposal built
from a stored partial or written to the table by hand.

Whether an install is ready for `enforce` is one read-only row of `nerva doctor`,
`task_mediation` (`agents/core/autonomy/mediation_preflight.py`). It runs the queue's own
start-up on a copy of `autonomy.db` in memory, so it names the rows the hub would quarantine,
and it checks the kinds in `PRODUCER_KINDS`, which the test above holds to the source.

Honest limit: this defends against whole-file and signed-prefix rollback of the
queue database — the threat this design names — but not against an attacker who
can rewrite the entire runtime data directory. A genuinely external transparency
service remains future work, and the anchor's callback seam is where it plugs in.

## Rollback

Set the mode to `hold`, not `off`. This stops new classified enqueue and execution
without deleting receipts or events. Reverting code leaves additive SQLite columns
and tables inert. Resumption requires a compatible B7 validator in `enforce` mode;
every held task is revalidated at claim time. Legacy rows never become governed.
