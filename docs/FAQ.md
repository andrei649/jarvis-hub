# Nerva — FAQ

> Quick answers. See the [User Guide](USER_GUIDE.md), [UPGRADE](UPGRADE.md),
> [PRIVACY](PRIVACY.md), and [SECURITY](../SECURITY.md) for depth.

### Does my data leave my machine?
**Not by default.** Nerva is local-first and binds to loopback; your conversations,
memory, and knowledge graph stay on your disk. Data only leaves if **you** opt a specific
agent into a cloud LLM or enable a channel/plugin — and the **network monitor**
(`/api/admin/network/calls`) lets you *prove* local-only agents make zero outbound calls.
See [PRIVACY.md](PRIVACY.md).

### Is there any telemetry / phone-home?
**No.** No analytics beacon, no crash reporter, no usage tracker — there's no
Jarvis-operated server to receive it. The local "analytics" table is first-party and never
transmitted. You can have traces of turns sent to a collector that you name yourself; that is off as
shipped, see [PRIVACY.md](PRIVACY.md).

### Do I need a GPU?
For **cloud** LLMs, no. For **local** models, a GPU makes larger models comfortable, but
small models run on CPU. Nerva tiers work by complexity to fit your hardware.

### Which models can I use?
Local via **LM Studio** or **Ollama**, **OpenRouter** (`openrouter.py` / `/model`), custom
**OpenAI-compatible** endpoints, and/or **cloud** providers (Anthropic, OpenAI, Google) opted
in **per agent**. Strict-local agents never make a cloud hop, and low-RAM hosts can also run
the lightweight **`headless`** profile (`JARVIS_SYSTEM_PROFILE=headless`) with the interactive
CLI (`nerva chat -i`).

### Is Nerva just a chat window?
**No — it includes a spatial Visual Workshop (`/v2/workshop`).** Beyond linear chat threads,
Build → **Visual Workshop** gives you persistent multi-card boards with Context Lens chips
(Vault notes, files, skills, sessions), Style Presets (`Architect`, `Visual-First`, `Concise`,
`Critical Audit`), pure-SVG flowcharts, interactive KPI table & chart lenses, side-by-side
version diffs (`v1..vN`) with 1-click rollback, inline margin review comments compiled into
targeted AI revisions, and live `H011` file-checkpoint diff inspection.

### Windows, macOS, or Linux?
All three. **Windows is first-class** (one-click `INSTALL.bat` / `START.bat`; [what works there and in WSL 2](WINDOWS.md)); Python 3.12+
is the floor (see [`COMPATIBILITY.md`](COMPATIBILITY.md)). **Apple Silicon (M-series)** is
supported. On macOS, CI runs only the parts that touch the system itself; the rest is
checked by the community, and a report from a real run on an M-series Mac is still wanted.

### Is it multi-user?
**No — single-user per install** (a deliberate 1.x scope, ratified 2026-09-01 — see
[the decision](decisions/2026-07-11-single-user-1.0.md)). A second
person gets a second install; per-user isolation is post-1.0 and opens only when a design partner
needs several distinct people on one shared install.

### How do I stop proactive messages / autonomy?
Engage the **kill-switch** (Admin panel), lower the **interrupt budget**, or disable the
relevant watcher in settings. Proactive pushes are capped at **≤4/day** and reversible
actions wait in an **approval queue**.

### How do I add a channel like Telegram or Gmail?
Add its credentials in **Admin → settings** and enable the plugin. Each channel runs under
an allowlisted egress policy; disable it to stop all data flow to that provider.

### What does it cost?
Nerva itself is **free and self-hosted**. Local models cost nothing to run. If you opt
into a cloud provider, you pay that provider directly for usage.

### How do I update?
Windows: close Nerva and double-click **`UPDATE.bat`**; run it again if it was cut off ([what it repairs](UPGRADE.md#when-an-update-was-cut-off-h624-h695)). Otherwise `git pull` + reinstall + restart. Schema
migrations apply automatically. Full steps + version notes: [UPGRADE.md](UPGRADE.md).

### How do I back up, export, or delete my data?
**Backup:** `POST /api/admin/backup` (encrypted; keep a copy of the key it names). **Export:** `POST
/api/admin/export` (portable bundle, secrets stripped). **Delete:** `POST /api/admin/forget`
(erases memory, transcripts, vectors, and the graph at rest). Retention TTLs can prune
automatically.

### Something's wrong — where do I look?
Run `nerva doctor`: every red row names its reason and links the section of
[TROUBLESHOOTING.md](TROUBLESHOOTING.md) with the fix. That guide has the fixed recovery
sequence, a symptom → cause → fix table, the "my agent feels dumber" checklist, the
Ollama / LM Studio failure modes and the scheduled-jobs troubleshooting tree — each step a
command whose output you can paste, so nobody needs a screen-share.
`GET /healthz` / `GET /readyz` for liveness/readiness, the **audit log** and **APM** in the
Admin panel, and the server console. To report a security issue, see [SECURITY.md](../SECURITY.md).
