# SEO landing content — Nerva

> **Purpose:** search-optimized copy and metadata for the public landing surface
> ([`marketing/landing/index.html`](../landing/index.html)). This is the *content spec* — the
> owner/site owns final layout and voice. Copy spine: [`docs/marketing/TEASER_PACK.md`](../../docs/marketing/TEASER_PACK.md);
> voice/tokens: [`docs/BRAND_BOOK.md`](../../docs/BRAND_BOOK.md); positioning:
> [`marketing/competitive-brief/COMPETITIVE_BRIEF.md`](../competitive-brief/COMPETITIVE_BRIEF.md).
> **Honesty discipline applies** — no claim beyond what ships or is core-built; owner/host-gated
> features are described as such. **Perishable** — re-verify quarterly. What is said about other
> products was last checked on 2026-07-11; [`competitor-comparison.md`](competitor-comparison.md) lists it.

---

## Target keywords (intent-ranked)

| Priority | Keyword / phrase | Search intent | Why we can rank honestly |
|---|---|---|---|
| P1 | local-first personal AI assistant | evaluators wanting privacy | true core — runs on your hardware |
| P1 | self-hosted AI assistant | homelab / privacy buyers | one-click `install.sh` / `INSTALL.bat`, self-hostable |
| P1 | private AI assistant no cloud | privacy-first buyers | no cloud model until you connect one; `LOCAL_ONLY_AGENTS` never use one |
| P2 | governed AI agent / AI with approval queue | safety-conscious | irreversible actions held for approval |
| P2 | OpenClaw alternative | rival's users post-security-crisis | governance is our design strength |
| P2 | getjarvis alternative local | namesake searchers | same UX thesis, local-first + governed |
| P3 | AI second brain knowledge graph | memory-focused | a knowledge graph with opt-in nightly consolidation, not just vector RAG |
| P3 | multi-agent personal assistant | power users | 16-agent cabinet |

Avoid bidding/optimizing for "better than GPT/Gemini" — a fight the brief says we lose. Rank on
ownership, privacy-by-architecture, governance, and $0 cost.

---

## Page metadata

- **Title tag** (≤60 chars): `Nerva — Local-First, Governed Personal AI`
- **Meta description** (≤155 chars): `The always-on personal AI that runs on your hardware — governed
  autonomy, an audit log, and a knowledge-graph memory. $0/mo, your data trains no one.`
- **Canonical H1:** `The personal AI that lives on your machine, not someone's cloud.`
- **Subhead:** `Proactive and multi-agent — with the governance, audit log, and privacy the viral
  always-on assistants skipped.`
- **Open Graph / Twitter:** reuse title + description; image is the owner-captured HUD hero (M4,
  real data or clearly badged demo mode — see [`marketing/landing/demo-shot-list.md`](../landing/demo-shot-list.md)).

---

## Section outline (H2s → proof)

1. **What it is** — always-on, local-first, multi-agent personal AI you self-host.
2. **Why local-first** — no cloud model until you connect one; $0/mo; trains no one.
3. **Governed, not just capable** — approval queue + hash-chained audit log (tamper-evident once you set
   `NERVA_AUDIT_KEY`) + strict-local family agent.
   *(These three are ours alone — brief §4.)*
4. **Remembers like a brain** — knowledge graph, with a nightly consolidation you switch on.
5. **The last mile, closing** — ask about your screen: **Ctrl+Shift+X** on any page of the interface opens the browser's
   screen picker, and a vision model on the computer that runs Nerva answers over the page. Not there yet: a key
   that works outside the browser, and a recorded run with a real vision model. SaaS connectors: **cores built**
   (offline, tested); OAuth is the wiring that is left. A hotkey opens the floating chat in the
   desktop shell, which has no ready-made download yet. *(Describe honestly — do not show the connectors or
   the desktop shell as live.)*
6. **How it compares** — link to [`competitor-comparison.md`](competitor-comparison.md).
7. **Get started** — one-click install; first screen guides you to load a local model.

---

## FAQ (schema-ready — grounded in the brief's objection handling)

**Q: Is my data sent to the cloud?**
Not unless you connect a cloud model. Nerva runs on your hardware with a local model, and no cloud model is
used until you add one. The family, security and digital-twin agents never use one, even then. Services you
connect yourself, such as Telegram, see what you send through them.

**Q: How is it different from getjarvis.eu / OpenClaw?**
Same always-on thesis, opposite architecture. getjarvis.eu is cloud SaaS that holds your data and the
model keys; OpenClaw ships without action governance (both last checked on 2026-07-11). Nerva is local-first and governed — approval
queue, encrypted secrets, audit log — with the brain running on your machine.

**Q: Is local AI worse than GPT or Gemini?**
A small local model is weaker at heavy reasoning. Local is the default at $0, and you can connect a cloud
model for the agents you choose. One agent, Athena, is cloud-only and stays unavailable until you do.

**Q: What does it cost?**
$0/month to run — it uses your hardware. Optional cloud escalation uses your own API keys if you enable it.

**Q: Can I self-host it?**
Yes — one-click `install.sh` / `INSTALL.bat`; it's open and inspectable, so you're never locked in.

---

## Honesty guardrails for whoever ships the page

- Every capability shown as "live" must be shipped, not owner-gated. Connectors =
  "core built, host wiring pending," never "available now." The screen question = "available in the browser with
  **Ctrl+Shift+X**, with a vision model you load"; never a key that works in every program.
- No proof-point number that isn't in `BACKLOG.md` / `DESIGN_BRIEF.md` §5, and no capability
  presented as working that sits on `docs/OWNER_TASKS.md` → "Production-verification checklist"
  (a ✅ in the backlog has meant *delivered*, not *proven*, since 2026-09-07).
- The hero image uses real HUD data or clearly badged demo mode — never a fabricated screenshot.
- Keep the "no *shipping consumer* product, *local-first*" superlative form; don't upgrade it to
  "only one in the world."
