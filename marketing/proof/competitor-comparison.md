# Nerva vs. the field — buyer-facing comparison

> **Purpose:** a public, publishable comparison for the landing page, sales replies, and
> "how are you different from X?" questions. Grounded in the repo's own research —
> [`docs/research/2026-06-25-getjarvis-competitive-gap.md`](../../docs/research/2026-06-25-getjarvis-competitive-gap.md),
> [`docs/research/2026-06-02-personal-ai-competitors.md`](../../docs/research/2026-06-02-personal-ai-competitors.md) —
> and the positioning in [`marketing/competitive-brief/COMPETITIVE_BRIEF.md`](../competitive-brief/COMPETITIVE_BRIEF.md).
> **Honesty discipline applies** (brief §6): no stat that isn't in `BACKLOG.md` **and clear of**
> [`docs/OWNER_TASKS.md`](../../docs/OWNER_TASKS.md) → "Production-verification checklist"
> (since 2026-09-07 a ✅ there means *delivered*, not *proven*); owner/host-gated
> capabilities are marked, never implied as live; we win on ownership + governance + cost, not on
> out-capability-ing Google/Apple.
> **Perishable** — the assistant market moves fast; re-verify dated claims quarterly before public use.

---

## Outside facts last checked on 2026-07-11

Everything this sheet says about another product was last checked on 2026-07-11, against the two research
notes named here. Each note read its sources on its own date (the products' pages, and news and security
reports), and they have not been opened for this sheet since, so a price or a feature may have changed. Open
the products' own pages before you publish a line, then
change the date here and in the sections below. What the sheet says about Nerva is not dated: tests hold its
counts, channels and conditions to the current code.

| Product | What this sheet says about it | Read in |
|---|---|---|
| getjarvis.eu | A cloud service hosted in the EU, with a floating bar and one global hotkey; GDPR, AES-256-GCM and "no training" are its own claims; 30+ OAuth connectors; a screen reflex, a memory of preferences and cloud model routing; free for 15 requests a week, Pro $16/mo, Unlimited $32/mo | [note of 2026-06-25](../../docs/research/2026-06-25-getjarvis-competitive-gap.md) |
| OpenClaw | Self-hosted and open, vector memory, secrets in plaintext, no approval governance; the #1 infostealer target as of February 2026 | [note of 2026-06-02](../../docs/research/2026-06-02-personal-ai-competitors.md) |
| Amazon Bee | A $50 wearable; cloud only; drafts email, schedules and keeps a memory for you | [note of 2026-06-02](../../docs/research/2026-06-02-personal-ai-competitors.md) |
| Khoj | Open source and self-hostable, vector memory, automations that the user schedules; free, with a paid cloud plan whose price page could not be read | [note of 2026-06-02](../../docs/research/2026-06-02-personal-ai-competitors.md) |
| Apple/Google/Alexa+ | Cloud assistants with proactive actions and memory; free or up to $19.99/mo, shown as $0–20 | [note of 2026-06-02](../../docs/research/2026-06-02-personal-ai-competitors.md) |
| Omi | A wearable that captures passively, with a cloud default | [note of 2026-06-02](../../docs/research/2026-06-02-personal-ai-competitors.md) |

---

## The one-sentence position

**Nerva is the *local-first, governed* alternative to the always-on personal AI** — the brain
(privacy, governance, agentic depth, persistent memory) that the polished cloud front-ends skip.

Honest, defensible superlative: *"No **shipping consumer** product combines governed autonomy +
persistent memory + observability + preference-learning in a **local-first** system."* (Bee is cloud;
Omi is passive; OpenClaw is ungoverned; getjarvis.eu is cloud SaaS — last checked on 2026-07-11.)

---

## Head-to-head: getjarvis.eu ("Jarvis AI") — the namesake

Same name, **different kind of product**. getjarvis.eu wins the *last mile* (signature floating-bar UX,
distribution, SaaS-connector breadth, freemium funnel). We win the *brain* (privacy, governance,
multi-agent depth, local LLM/VLM). None of their advantages require us to rebuild our core — they are
packaging and go-to-market, most of it already seeded and now partly built. The getjarvis.eu column was
last checked on 2026-07-11.

| | **getjarvis.eu** | **Nerva** |
|---|---|---|
| Shape | Monetized consumer **cloud SaaS** + thin native overlay | **Self-hosted, local-first agentic OS** (single-user) |
| Where your data lives | Uploaded to their EU cloud (GDPR, AES-256-GCM, no-train **claimed**) | On your own machine. No cloud model is used until you connect one; the family, security and digital-twin agents never use one (`LOCAL_ONLY_AGENTS`) |
| Floating bar + global hotkey | ✅ shipped, signature UX | ◐ a global hotkey opens the floating chat in the **desktop shell** (`desktop/`), which you build yourself; no ready-made download |
| One-hotkey screen reflex | ✅ shipped end-to-end | ◐ **Ctrl+Shift+X** on any page of the interface opens the browser's screen picker, and a vision model on the computer that runs Nerva answers over the page (you load that model); a key that works outside the browser is missing, and so is a recorded run with a real vision model |
| SaaS connectors | ✅ 30+ OAuth, live | ◐ **request-builders built** for Linear/Asana/Trello/Todoist/ClickUp/Sheets/M365 (`writeback_connectors.py`); owner OAuth setup gated |
| Governed autonomy (approval queue) | ❌ | ✅ irreversible actions held for approval |
| Hash-chained audit log | ❌ | ✅ tamper-evident once you set `NERVA_AUDIT_KEY` |
| Strict-local family agent | ❌ | ✅ never uses a cloud model |
| Persistent memory | ✅ preferences/context | ✅ **knowledge graph**, with a nightly consolidation that is opt-in (not just vector RAG) |
| Model routing | Cloud only (they hold the keys) | **Local by default** — a cloud model only after you connect one, for the agents you choose; one agent, Athena, is cloud-only |
| Price | Free (15 requests a week) · Pro $16/mo · Unlimited $32/mo | **$0/mo** on local models — runs on your hardware |

Legend: ✅ shipped/live · ◐ partial or core-built-but-host-gated · ❌ absent.

**The honest line:** *"They productized the front door; we built the brain — and we're closing the
last mile without giving up local-first."* A question about the screen works in
the browser: **Ctrl+Shift+X** on any page of the interface opens the browser's screen picker, and a vision model on
the computer that runs Nerva answers over the page. The connector **cores exist in the codebase** (offline, tested),
and the desktop shell opens the floating chat with one hotkey. What remains is a key for the screen question that
works outside the browser, a recorded run of it with a real vision model, the connectors' OAuth setup and a
ready-made desktop download.

---

## The wider field

Every column but Nerva's was last checked on 2026-07-11, but for the one mark that the line under the table dates.

| | **Nerva** | OpenClaw | Amazon Bee | Khoj | Apple/Google/Alexa+ |
|---|:---:|:---:|:---:|:---:|:---:|
| Runs on your hardware (local-first) | ✅ | ◐ | ❌ | ✅ | ❌ |
| Proactive / acts for you | ✅ | ✅ | ✅ | ◐ | ✅ |
| Persistent personal memory | ✅ KG, opt-in nightly pass | ◐ vector | ✅ | ◐ vector | ✅ |
| **Governed autonomy** (approval queue) | ✅ | ❌ | ❌ | ❌ | ❌ |
| **Hash-chained audit log** (tamper-evident once you set `NERVA_AUDIT_KEY`) | ✅ | ❌ | ❌ | ❌ | ❌ |
| **Strict-local family agent** | ✅ | ❌ | ❌ | ❌ | ❌ |
| Preference learning (suggests which kinds of action to automate) | ◐ | ❌ | ◐ | ❌ | ◐ |
| Open / self-hostable | ✅ | ✅ | ❌ | ✅ | ❌ |
| Price | **$0/mo** | free | $50 dev | free/$ | $0–20/mo |

*Bee's ◐ for preference learning is its maker's own claim: Amazon's [product page](https://www.amazon.com/b?ie=UTF8&node=223193081011),
read on 2026-12-28, says that it learns "your unique patterns, preferences and relationships". Nobody here has tried it. The research
note of 2026-06-02 had found no such loop documented.*

The three **bold** rows are ours alone — lead with them. (Table mirrors `COMPETITIVE_BRIEF.md` §4.)

---

## Objection handling (comment-section ready)

- **"Isn't local AI just worse than GPT/Gemini?"** — A small local model is weaker at heavy
  reasoning, and we say so. Local is the default at $0; you can connect a cloud model for the agents you
  choose, and the family, security and digital-twin agents never use one.
- **"getjarvis.eu / OpenClaw already does this."** — getjarvis is their cloud, holding your data and
  the model keys; OpenClaw is the #1 infostealer target of 2026 (plaintext secrets, no action
  governance; both last checked on 2026-07-11). We're the same thesis with the security model they skipped — approval queue, encrypted
  secrets, audit log, skill signatures you can require — and the brain runs on *your* machine.
- **"Why not just use Alexa+/Gemini? It's easier."** — Easier because it's their cloud and their
  business model. Ours runs on your machine and trains no one.
- **"Is a solo/open project safe to depend on?"** — It's open and inspectable: every autonomous action
  audited, every fact deletable, self-hostable so you're never locked in.

---

## Lines NOT to cross (from the brief §6 — the brand depends on it)

1. Don't claim to out-capability Google/Apple's models. Win on ownership + governance + cost.
2. Don't claim "only X in the world" — use the defensible "no *shipping consumer* product, *local-first*" form.
3. Don't imply owner/host-gated capabilities are live. The connectors have
   **cores built, host wiring pending**, and the floating chat needs the desktop shell you build
   yourself — say exactly that. The screen question may be shown as available in the browser (**Ctrl+Shift+X**),
   with a vision model that you load; say too that no key works outside the browser and that no run
   with a real vision model is recorded yet.
4. Don't publish a stat that isn't in `BACKLOG.md`, **and don't publish a capability as working
   if it is on the "Production-verification checklist" in `docs/OWNER_TASKS.md`** — since the
   2026-09-07 marker change a ✅ in the backlog means *delivered*, not *proven on real hardware*.
   Stale numbers on a comparison graphic are a brand bug; an unproven capability sold as proven
   is a worse one.
5. Reference OpenClaw's security crisis as a *dated, sourced* cautionary tale, never as FUD, and never
   dunk on its users — they wanted the right thing.
