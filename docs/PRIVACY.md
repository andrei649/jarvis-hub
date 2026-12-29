# Privacy Policy — Nerva

> How Nerva handles your data. The short version: **it's your machine, your data, and
> your conversations go nowhere before you connect something: a key for a model provider, a channel, or
> an account.** A saved key can be enough: see
> [What can leave the machine](#what-can-leave-the-machine-and-when). Grounded in the code; pair with
> [`THREAT_MODEL.md`](THREAT_MODEL.md). Last reviewed: 2026-12.

## The principle: local-first

Nerva is **self-hosted and single-user**. It runs on your own machine and binds to
**loopback (`127.0.0.1`) by default** — there is no Nerva-operated server, account, or
cloud backend. Your conversations, memory, and knowledge graph live on **your disk**.

## No telemetry, no phone-home

Nerva ships with **zero outbound telemetry**. There is no analytics beacon, crash
reporter, or usage tracker calling out to us or a third party — we have no servers to
receive it. Two things people sometimes mistake for telemetry:

- **First-party analytics** (`analytics_store.py`) — a *local* event table (Plausible
  lineage), aggregated on-read with SQL. **No cookies, no cross-site IDs, no third-party
  (GA4)**, never transmitted off-box.
- **The neural-mesh "telemetry feed"** (`routers/brain.py`) — an *in-process* feed that
  drives the HUD's live visualization. It never leaves the machine.

If outbound telemetry is ever added, it will be **opt-in and disclosed here** — never on
by default.

**Traces to a collector of yours (off as shipped).** You can have Nerva send traces of finished turns
to an OpenTelemetry collector that you name, for example one on this computer. Nothing is sent until
`observability.trace_export_enabled` is on and an address is set. What then leaves:

- for the share of the turns that you set (one in ten as shipped, at most 60 a minute): the time and
  length of the turn, the channel (web, telegram), the agents, the names of the lookups, the models
  and providers, the tokens, and the cost that the ledger took for each model call;
- the question and the answer **only** with `observability.trace_export_content` set to `text`. Stored
  secrets are masked first, and so is what has the form of a key, an e-mail address, or a card, phone or
  personal number. Then each text is cut to 500 characters. Names of people and places are not masked, and a
  number written in an unusual way can be missed. When an agent failed, the answer stays here;
- never: the conversation before it, error texts, attached files, tool arguments and results, or the id of the chat.

A turn in which Frigga, Ultron or Howard took part, one under `NERVA_STRICT_LOCAL`, and one that could
read history held for this computer goes only to a collector on this computer, and without its words.
Turns with bank figures or private notes leave no trace at all. A collector on this computer may pass on
what it gets; that is its own setting. The address must be https unless it is this computer. Each request
passes the Action Kernel, so the stop switch holds it, and is listed as `trace-export` in the network
monitor. Safe mode switches the export off.

Without a collector the same facts, never the words, are kept in the data folder (`trace_history/`) for
fourteen days; the oldest day goes when the next turn is kept. `POST /api/traces/clear` and "forget everything" erase them.

**This promise is tested, and here is exactly what the test measures** (0.22):
`tests/test_no_telemetry_proof.py` boots the real app through its real lifespan, holds a
real `/chat` turn, and shuts it down, while *counting* every non-loopback socket egress
attempt — TCP connect, connected **and unconnected UDP**, and raw sends. It counts rather
than raises, because a best-effort caller would swallow a blocked connect and hide the
beacon. It also instruments `subprocess.Popen`, `os.system` and `os.popen` and **refuses a
recognised network tool before it runs** (including via `sh -c`, `env`, `shell=True`,
`cmd /c`, and PowerShell web cmdlets). Measured result: **zero** egress attempts, but for the one
public file below, which the first start asks for.

The regular suite runs the authenticated turn three times. The first start of a new installation asks for the public file and for nothing else. A hub with `NERVA_STRICT_LOCAL=1`, and both local providers at a reserved port with no listener, asks for nothing. The third run starts a loopback HTTP server, answers Ollama discovery and generation, and checks the exact reply and model receipt. This exercises the app's HTTP path without depending on the speed of an installed model. The same attempt recorder covers startup, the request and shutdown in all of them.

A CPU reasoning model can take several minutes. A local alias with a recognized Ollama catalog family now receives the configured reasoning budget on the selected backend. See the [measured alias trial](benchmarks/2026-12-02-workshop-comparison.md#reasoning-budgets-for-a-local-alias).

For the additional live check, use an isolated test environment with a local Ollama model, set `JARVIS_OLLAMA_URL` to its loopback address and point `JARVIS_LM_STUDIO_URL` at an unused loopback port. Set `JARVIS_TESTING=1` and `NERVA_RUN_PRIVACY_ACCEPTANCE=1`. Run `python -m pytest tests/test_no_telemetry_proof.py::test_live_ollama_attempts_no_outbound_egress` with a time budget appropriate to the model. The two cases send the same synthetic greeting. The first uses the default reasoning choice. The second requests direct output (`reasoning=none`) and needs a model that supports it. Both require an Ollama receipt. Run the individual `[default]` or `[direct]` case when reporting a model limitation. Network activity inside the separate provider process remains outside the measurement.

What it does **not** prove, stated plainly rather than implied:

- it observes *this process*. A fully general guarantee needs an OS-level egress deny
  (network namespace / firewall) — a host control, not a test;
- the accompanying static scan is a **known-vendor ratchet** (sentry, GA, segment, …), not
  a general guarantee: an IP literal, a novel hostname, a runtime-composed URL, or a beacon
  inside a third-party dependency is invisible to it. It exists so a *recognisable* beacon
  cannot be pasted in unnoticed;
- **child processes are bounded, not proven silent**: a child uses its own sockets, which
  the in-process hooks cannot observe. A recognised network tool is blocked pre-exec, but a
  renamed binary, a bespoke client, or an uninstrumented spawn API (`os.posix_spawn`,
  `os.execv`, `multiprocessing`) would not be caught. Nerva does spawn `docker info`,
  `wasmtime --version` and `uname -p` at boot — the claim is "no recognised network tool
  ran", not "no child ran";
- cloud agents and plugins need a key or an account of yours, are disclosed below, and are
  governed by the egress monitor — they are out of scope for this gate.

## One public file

To count tokens Nerva reads a public list of word parts,
`https://openaipublic.blob.core.windows.net/encodings/cl100k_base.tiktoken` (1.7 MB). While it has no
copy, each start asks for it once with a plain download that carries nothing of yours; the server sees
your internet address, as with any web page. The copy is kept in the data folder as
`token_vocabulary.tiktoken` and is not fetched again. The request is in the network monitor as
`download:vocabulary`.

To do without: with `NERVA_STRICT_LOCAL=1` it is never fetched, and without the Python package
`tiktoken` it is not needed. Nerva then estimates the number of tokens. Or put the file into the data
folder yourself, under that name, before the first start.

## What's stored, and where

All runtime data lives under the **gitignored data root** (`agents/data/`, `memory_logs/`):
conversation transcripts, `memory.db` + the knowledge graph, the embedding cache, Howard's
raw `ingestion/` drop and derived `archive/`, the local analytics table, and the audit log.
An installation that already had its saved facts in `agents/data/memory.db` keeps that file for the default
profile. The backup made in the app and "forget everything" do not reach it. A named profile never opens it.
Legacy repo-local `data/` is also gitignored. If it contains imports from an existing install,
Howard keeps watching it rather than orphaning it, but it is outside the configured data-root
authority: Nerva does not silently move or erase it and marks export/forget incomplete until the
owner resolves it. A clean install uses the central data root. Credentials in `settings.db` are
**Fernet-encrypted at rest**; backups are written **encrypted** (`.tar.gz.enc`)
and do not hold the generated key file that opens them.

A reply to a Telegram chat waits next to its delivery receipt until Telegram confirms it, so that a
crash or an outage does not lose it. That copy is encrypted whole with the hub's at-rest key. It is
deleted when the reply arrives, when Telegram refuses it for good, after three tries, with its
conversation, and after 24 hours (or at the next start, if the hub was off then), and a backup does
not hold it. Without that key the reply is sent and no copy is kept.

A key or a password that turns up in ordinary text is not kept as written. Where nobody needs it
again (a conversation, the search index, a trace, a large tool result, a data export) the hub keeps
`[REDACTED:…]` in its place. Where the text must come back exactly (a command waiting for your
approval, a job, a note, a room, a board card) that part of it is encrypted with the hub's at-rest
key, `security/secrets.enc.key` (or the keychain that file names) or `NERVA_SECRET_KEY`. Without that key such a task or job does not
run, and says so. The lists and cards on the screen show the mask in both cases. The model reads a
key you type in the turn you type it in; from the next turn on the conversation holds the mask, so
give a key that is needed later to the secret store instead. What counts as a key: the format of a
known provider, a value the hub itself holds, or a value that a name or its place marks as one
(`SERVICE_PASSWORD="…"`, `AccountKey=…`, `--api-key …`, `curl -u user:…`, `echo … | sudo -S`,
`https://user:…@host`, `{"name": "API_KEY", "value": "…"}`), also inside a JSON text.

This finds ordinary ways to write a key, not every way. A password in a sentence that nothing names
reads as a word. So does one in another cell of a table than the word "password", one on the line
after `password:`, one of letters alone after `api key:`, one that looks like code after its
name (`SERVICE_PASSWORD=settings.password`), and one of fewer than four characters. Without quotes a
value ends at a space, a quote, `<`, `>` or `|`. Some places show or keep the text as it is: the
notes and a Workshop board in their editors, a message that waits after Stop (to the person who wrote
it, in Nerva's own window and terminal), the names in the vault, a room's log page that the owner
hands to another hub (that hub checks it word for word), the owner's own files and imported archives,
what the hub wrote on disk of a conversation before December 24, 2026 (the screen and the model get it
masked), and Nerva Workspace, which has its own store.

## What can leave the machine, and when

A new installation sends your messages to nobody. When you ask about the weather, the news or a share
price, a public service gets the place, the subject or the symbol, and no more of your message. More can
leave once you connect something that is elsewhere. Each plugin declares a **data scope** and **network
policy** enforced at the egress choke point, and the **network monitor**
(`GET /api/admin/network/calls`) lets you *prove* that local-only agents make zero outbound calls.

**A saved key for a model provider can be enough.** You are not asked again for each agent or message:

- With a key for Anthropic, the agents made for Claude (as shipped Vision and Steve) ask Claude first.
- With a key for Gemini, or once you chose another provider with **use this provider**, Athena asks it
  at once, and so do Vision and Steve without a key for Anthropic. Most other agents do when no local model runs, or when a message is too long for it. That is
  the setting `llm.cloud_fallback` as shipped, `on-demand`.
- `llm.cloud_fallback` set to `never` keeps those other agents here. It does not hold Athena, nor
  Vision and Steve with a key for Anthropic. `NERVA_STRICT_LOCAL=1` holds every agent.
- `frigga`, `ultron` and `howard` never use a provider, whatever is set.

| What leaves | When | Where |
| --- | --- | --- |
| Your prompt + context | Once a key is saved, by the rules above, or when you name a cloud model yourself | The provider you configured (Anthropic/OpenAI/Google) |
| Message contents | Only via a **channel** you enable | Telegram / Gmail APIs |
| A place, a news subject, a share's symbol | When you ask about the weather, the news or a share price | The public service for it |
| OSINT queries | Only in **WorldView** flows | The providers you configure |
| LAN-only data (family/home) | Stays on your **local network** | Pi / homebridge (`LAN`-scoped, never cloud) |

A key you bind to a service in `security.credential_bindings` lets a sandboxed script or a local
MCP server send requests to that service through the hub. The key goes to that address only, the
script holds a token instead of it, and each request is a `credential-boundary` row in the network
monitor.

The websites you refuse (`security.website_blocklist`) are refused to the programs that run the
agent's commands and code, to hooks, and to local MCP servers as well. Which programs are held, which
are not, and what a list of refused websites cannot stop is in
[`EGRESS_INVARIANTS.md`](EGRESS_INVARIANTS.md).

Strict-local agents (`frigga`, `ultron`, `howard`) are **never** forced to make a cloud
hop. Local-first is enforced, not just promised.

## Your controls

- **Export** everything you hold — `POST /api/admin/export` (portable bundle, secrets stripped),
  including raw Howard imports and every derived archive artifact. Symlinks are never followed and
  make the export report `private_ingestion_complete: false` instead of silently leaking a target.
  An unresolved pre-G35 repo-local import root does the same and is named in
  `legacy_private_ingestion`; its content is not silently copied across the authority boundary.
- **Forget / delete** — `POST /api/admin/forget` erases everything under the data root except
  your settings/credentials, the installed-skill catalogue, a pressed emergency stop, the data of
  Nerva Workspace and the append-only audit chain:
  memory, transcripts, notes, run history, channel threads, vectors and the knowledge graph.
  A running hub also empties what it holds in memory, so nothing of it is written back.
  The audit chain holds the first 100 characters of each reply, with keys and passwords masked;
  they stay with it. So does what the logs beside it say of your decisions: the reason you typed,
  and whom a payment was for.
  It reports what it could **not** erase rather than claiming success over surviving data, and
  a store we don't reach (an unreachable Qdrant or Neo4j) is named in `not_erased`.
  A detected legacy Howard root is likewise named in `not_erased`, sets `ok: false`, and remains
  untouched for explicit owner resolution.
  A pre-forget archive is taken by default so an accidental forget is recoverable — it is
  **encrypted** and kept **outside** the data root, only the newest is retained, and you can
  decline it with `{"backup_first": false}`.
- **Retention** — TTLs prune old transcripts/audit rows automatically; Howard imports/archive have
  their own `retention.ingestion_ttl_days` and default to `0` (keep forever). Retention is globally
  off by default.
- **Kill-switch** — one engage halts new privileged actions (and, as the kernel syscall lands, quarantines credentials).
- **Encryption** — secret columns and backups. A plain backup is made only with `--plain` (`-Plain` in the PowerShell script), and the hub does not serve one for download.

## Third parties

The only third parties involved are the **cloud LLM providers and messaging platforms you
choose to configure**. Once enabled, data you send through them is handled under *their*
privacy policies — Nerva does not add any intermediary. Disable the plugin/agent to stop
all data flow to that provider.

## Questions / disclosure

Security and privacy concerns: see [`SECURITY.md`](../SECURITY.md).
