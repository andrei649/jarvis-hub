# Nerva — Launch Announcement

> Ready-to-adapt release copy for a launch blog post, Product Hunt, Show HN, or a press note.
> The counts are checked against `project-status.json` by `tests/test_o26_p3_6_landing_page.py`.
> Voice: calm competence, butler not hype-man (see `docs/BRAND_BOOK.md` §6). Pick the length you
> need; they share the same spine.

---

## TL;DR (the one-paragraph version)

**Nerva is a personal AI operating system that runs on your own hardware.** Sixteen
specialist agents share the work — they keep an eye on your world, collect what they learn in a local
knowledge graph, and send a prioritized brief each morning once you connect Telegram and say which chat
is yours. Every autonomous action is checked against a risk policy: what cannot be undone waits in an approval
queue, except a payment inside your spending caps, and a hash-chained audit log records it all. No
cloud model is used until you connect one, and the family agent never uses one. No subscription,
$0/month on local models. The AI that works while you sleep — owned by the person it serves, not the
vendor.

---

## The hook (headline + subhead options)

**Primary**
> # The AI that works while you sleep.
> A local-first personal AI OS — 16 agents, governed autonomy, zero cloud by default. Your data
> stays home.

**Alternates**
> # Your AI. Your hardware. Your rules.
> # 16 agents. One system. Your data stays home.
> # Finally, an AI that knows when to ask.

---

## The problem (why this exists)

Every AI assistant today makes you choose between **useful** and **private**, and between
**reactive** and **safe**.

The useful ones live in someone else's cloud — your calendar, your email, your family's data,
processed on servers you don't control and used to train models you'll never see. The private ones
are toys. And the new wave of "autonomous" agents picked a third, worse option: they act on your
behalf with no brakes. In 2026 the most viral of them became the #1 infostealer target within
weeks, harvesting users' own agent-memory files.

You shouldn't have to pick. **Local-first + governed is the durable answer** — it's the privacy
promise *and* the cost advantage in one move.

---

## The product (what it actually is)

Nerva is a mesh of **16 specialist agents** coordinated by Jarvis, the orchestrator. Each owns
a domain — daily intel, calendar and meetings, research, finance, infrastructure, family
memory — and they hand work to each other through Jarvis, in one voice, on whatever channel you
reach them: web, voice or Telegram.

It runs on **your** GPU via LM Studio or Ollama. Cloud models are never the default: none is used
until you connect one. One agent, Athena, is cloud-only and stays unavailable until you do.

**Three things make it different from a chatbot:**

1. **It's proactive.** A self-tasking queue runs around the clock. It finds its own work, does the
   reversible things silently, and brings you a payment over your spending caps and anything else that
   cannot be undone. On Telegram that is two taps, one to read the whole request and one to approve it,
   once you connect it and say which chat is yours.

2. **It compounds.** As you talk, it picks out people, projects, and facts into a knowledge graph on
   your machine. With living memory switched on, a nightly pass consolidates what the day left
   behind, and long-term recall can bring it into later answers.

3. **It's governed, provably.** Every autonomous action is classified by risk and gated accordingly,
   then written to a hash-chained audit log you can verify. Set `NERVA_AUDIT_KEY` and an edited entry
   cannot be resealed without the key; without it, the chain proves integrity only. Every fact it
   knows about you is inspectable and deletable. The strict-local agents (Frigga for family, Ultron
   for security, Howard, your digital twin) are *code-enforced* to never reach a cloud model — not a
   setting, a guarantee.

---

## Proof, not adjectives

This isn't a demo:

- **16 specialist agents** across 4 tiers, plus a bench of 14 more, promotable at runtime.
- **40,000+ automated Python tests**, plus Vitest and Playwright suites for the interface.
- **1,000+ HTTP routes**, one interface, and 3 channels: web, voice and Telegram.
- **$0/month** on local models — no metered cloud unless you connect one.
- A **hash-chained audit log** with a one-call integrity check (tamper-evident once you set
  `NERVA_AUDIT_KEY`), a reversible/irreversible **approval queue**, skill signatures you can require,
  and a kill-switch.

And a story that says more than any feature list: during pre-launch hardening, an audit caught that
the strict-local family agent *could* fall back to the cloud if the local model was down. It was one
line, it was caught before launch, and it's now impossible by construction — with a test that fails
if anyone ever reintroduces it. **That's what "governed" means here: the promises are enforced in
code and proven by tests, not printed on a values page.**

---

## Who it's for

- **People who refuse to rent their private life to a hyperscaler** — and have (or will build) the
  hardware to own it.
- **The post-hype-agent disillusioned** — you wanted the always-on assistant; you didn't want the
  security horror story.
- **Households** — a family memory agent that keeps names, dates, and routines on your machine and
  never sends them to a cloud model.
- **Builders & tinkerers** — pure Python, open, extensible via a plugin and skill system.

---

## Availability

Nerva **1.0** is released. Self-host it today: one-click `INSTALL.bat` on Windows, `install.sh` on
Linux/macOS — it sets up the locked dependencies and runs an install check: a real start and one
scripted chat turn. Models run in LM Studio or Ollama, which you install yourself.

Voice needs one more install: faster-whisper, so that it can hear you. It answers in your browser's
voice, or through a speech engine you add. Piper and Kokoro speak on your machine; edge-tts, the usual
online one, is a Microsoft cloud service. Telegram needs a bot of your own and the number
of your chat with it.

> **One sentence to remember:** *a private AI that works while you sleep and is owned by the person
> it serves.*

---

## Boilerplate (for the bottom of a press piece)

> **Nerva** is a local-first, governed personal AI operating system that runs on the owner's own
> hardware: 16 specialist agents that work proactively, a reversible/irreversible approval queue, a
> hash-chained audit log, a knowledge graph the owner can read and delete, and a strict-local family
> agent that never uses a cloud model. It runs on consumer GPUs via LM Studio/Ollama for $0/month, and
> uses a cloud model only after the owner connects one. Open and self-hostable.

*Links: [README](../../README.md) · [MOONSHOT](../../MOONSHOT.md) (vision) · [BRAND_BOOK](../BRAND_BOOK.md) (voice, palette) · social/repo metadata in BRAND_BOOK §9.*
