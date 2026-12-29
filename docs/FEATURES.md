# Nerva — Features, Install & What's Next

> The one-page product sheet: everything that ships today, how to get it running, and what comes
> next after 1.0. The test and route counts are floors, checked against `project-status.json` by
> `tests/test_marketing_readme_assets.py`. Deep dives: [README](../README.md) · [MOONSHOT.md](../MOONSHOT.md)
> (vision) · [NERVA_VISION.md](../NERVA_VISION.md) (AI-OS capability program) ·
> [BACKLOG.md](../BACKLOG.md) (the live plan — always wins on priorities).

---

## 1. Features at a glance

### Governed autonomy — the reason this exists

- **Risk-gated actions** — an always-on risk-tier policy holds money/social/external actions
  for approval; the unifying **Action Kernel** mediation point (budgeted, auditable, revocable)
  is rolling out behind `JARVIS_ACTION_KERNEL` (opt-in while it hardens).
- **Reversible/irreversible approval queue** — safe work happens silently; anything irreversible
  or costly waits for your approval (web, Telegram, or the mobile app). Earned
  autonomy (`autonomy.earned_autonomy_enabled`, default off) never removes an approval request:
  it only records an external action that already runs without one, and has a good record, as
  `act` instead of `notify`.
- **Hash-chained audit log** (Merkle), with a one-call integrity check. It is tamper-evident once you
  set `NERVA_AUDIT_KEY`: without the key the chain proves integrity only.
- **Kill-switch, loop-breaker, quarantine, skill signatures you can require** — brakes that are code, not policy text.
- **High-risk automation contracts** — payments, outbound calls, social posting, host control,
  channel sends, MCP writes and more each pass an explicit contract gate before preview/enqueue.
- **Interrupt budget** — proactive ≠ noisy: urgent pushes are capped (≤4/day by default).
- **Provenance & taint tracking** — inbound content from untrusted channels is tainted at ingress
  and can never silently escalate to autonomous action.

### Local-first & private

- Runs on **your GPU** via **LM Studio / Ollama** — or any OpenAI-compatible endpoint (OpenRouter
  included). Cloud models are a per-agent, auditable **opt-in**, never the default. **$0/month**
  on local models. One agent, Athena, is cloud-only and stays unavailable until you connect one.
- **Strict-local agents** — family (Frigga), security (Ultron), digital twin (Howard) are
  code-enforced to never use a cloud model. A guarantee with a test, not a setting.
- **PII/secret scanner, SSRF protection, guardrails** (WARN/REDACT/BLOCK), encrypted secrets.
- **Backup/restore, full data export, delete/forget** — one call purges a fact from live memory
  *and* at rest.

### The cabinet — 16 specialist agents

4 tiers — command (Jarvis, Friday, Pepper, Jerome), business (Athena, Stark, Veronica, Vision),
tech (Steve, Oracle, Ultron), foundation (Gecko, Hercules, Hephaestus, Frigga, Howard) —
plus a bench of 14 more, promotable at runtime. Agents ship as templates and **personalize
themselves in your first session**; your private personality overlays stay gitignored on your
machine.

### Memory

- Vector recall with real embeddings ⊕ a **bi-temporal knowledge graph**, fused per query (RRF).
- **Nightly consolidation** (opt-in, `cognition.enabled`) — the system reads the day, consolidates
  people/projects/facts, and decays what stopped mattering.
- Every fact **inspectable, editable, deletable**.
- A strict-local, default-off **per-turn learning loop** that distills durable facts and proposes
  skills — through quarantine and your approval, never around them.

### Proactive intelligence

- A self-tasking **autonomous cortex** finds its own work 24/7; heartbeats per agent; a
  prioritized **morning brief** + unified digest with caring follow-ups.
- **Workflow engine, model arena, quality monitor, review queue** — the operations layer that
  keeps autonomy honest.

### Channels & surfaces

- **HUD V2 cockpit** (web, SSE) · **voice** — the browser-mic HUD loop ships today; server-side
  STT/TTS engines (faster-whisper, edge-tts/Kokoro) are manual extras that degrade to 503 until
  installed, and the wake-word pipeline additionally needs extra native deps · **Telegram** built in.
- **Mobile companion app** — approvals, tasks, comms inbox, memory + knowledge graph, security
  posture (read-only where it should be).
- CLI REPL and admin panel; **1,000+ HTTP routes** with OpenAPI→TypeScript typegen.

### Skills, plugins & execution

- **Skills system** — discover, execute, generate; import from Hermes / OpenClaw / GitHub formats;
  marketplace with signing + quarantine.
- **Sandboxed code execution** (Docker + subprocess) with environment scrubbing and output caps.
- **Plugin layer** — weather, news, Gmail, Spotify, Telegram bot, cloud
  LLM… every third-party service is explicit, scope-limited, audited, and disable-able — and an
  unconfigured integration self-reports **MOCK/degraded** instead of pretending to work.
- Governed **MCP client** and Tool-RPC over an allowlist.
- **Capability Registry + unified Action API** (ORIZONT 27, code-complete) — every capability
  machine-registered and verified against reality. The `perform()` facade and *earned*
  per-capability autonomy ship **default-off** (`JARVIS_UNIFIED_ACTION_API` +
  `JARVIS_ACTION_KERNEL`; `autonomy.earned_autonomy_enabled`) until hardened.

### Production-grade operations

- `/healthz` + `/readyz`, graceful degradation when the local LLM is down, log rotation, systemd
  templates, release artifacts with SBOM + checksums + optional signatures.
- **40,000+ backend tests** (pytest, offline), 5,500+ for the interface (Vitest), 500+ mobile (Jest),
  Playwright HUD/flow suites. The install ends with a real start and one scripted chat turn as a check.

---

## 2. How to install

### Windows 11 — one-click, no terminal

1. **`INSTALL.bat`** — first run on a clean PC: checks/installs Python + Git, gets the code,
   builds the environment, then starts once and answers one scripted turn as a check.
2. **`START.bat`** — launches Jarvis on `http://127.0.0.1:8080` and opens the HUD.
3. **`UPDATE.bat`** — repairs an update that was cut off, then moves to the newest version. Close Nerva first.

### Linux / macOS

```bash
./install.sh    # venv + locked dependencies + an install check
./start.sh      # server + HUD
```

**Apple Silicon (M-series)** is supported. On macOS, CI runs only the parts that touch the
system itself; the rest is checked by the community, and a report from a real run on an
M-series Mac is still wanted.

### Manual (any OS)

```bash
python3 -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements-beta.txt
python serve.py              # → http://127.0.0.1:8080
python -m pytest             # full offline suite
```

**Model choice by VRAM** — any LM Studio/Ollama model works: 8–12 GB → `qwen2.5:7b` /
`llama3.1:8b`; 16 GB → `qwen2.5:14b`; 24 GB+ → `gemma-4-31b-a4b` (the reference experience);
CPU-only works too (slow). A Mac with an M-series chip has unified memory instead of VRAM; run
local models there via LM Studio/Ollama. The onboarding model picker tells you honestly what's
reachable. Details: [README → Run](../README.md#run) ·
[USER_GUIDE.md](USER_GUIDE.md) · [COMPATIBILITY.md](COMPATIBILITY.md).

---

## 3. What's next — after 1.0

**Where we are: 1.0 is released.** What Nerva still has to show, item by item, is in the owner's
[finish line](decisions/2026-11-25-nerva-finish-line.md); the live plan is in
[BACKLOG.md](../BACKLOG.md#version-roadmap).

### Track A — the proof track

| Theme | State |
|-------|-------|
| Upgrade & data durability — backup/restore, export, schema migrations, delete/forget | ✅ shipped |
| Operability — health endpoints, graceful shutdown, systemd, release artifacts + SBOM | ✅ shipped |
| Digital twin & fine-tune — Howard's first real training run (GPU-gated) | queued |
| **Product proof** — 1–3 design partners ≥2 weeks, north-star measured on real usage | open, and the one that counts |

### Track B — the AI-OS capability program (1.x)

| Phase | Capability |
|-------|-----------|
| ✅ ORIZONT 27 | **Capability Registry + unified Action API** — code-complete; `perform()` facade + earned autonomy stay opt-in until hardened |
| ORIZONT 28 | **Computer & browser operator** — governed Playwright + desktop actuation |
| ORIZONT 29 | **Media director** — `present()` fabric, Chromecast, session etiquette |
| ORIZONT 30 | **House brain** — removed 2026-11-25 by owner decision, see docs/decisions/2026-11-25-nerva-finish-line.md |
| ORIZONT 31 | **Camera intelligence** — removed 2026-11-25 by owner decision, see docs/decisions/2026-11-25-nerva-finish-line.md |
| ORIZONT 32 | **Capability acquisition** — gap→search→generate→sandbox→approve→register loop |
| ORIZONT 33 | **Ambient intelligence** — the ignore/remember/monitor/act/ask/interrupt ladder |

`jarvis-hub` remains the repo codename until the deliberate rename.

---

*One sentence: **a private AI that works while you sleep — owned by the person it serves.***
*Repo: <https://github.com/andrei649/jarvis-hub>*
