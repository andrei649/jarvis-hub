# Content Calendar & Copy Bank — Nerva launch

> Ready-to-schedule content for the launch window, sequenced to the campaign plan. Everything here
> is paste-ready and on-brand (calm, specific, butler-not-hype). Copy a row, post it. The counts are
> floors that `tests/test_marketing_readme_assets.py` checks; the approved-proof allowlist is [`../../docs/marketing/DESIGN_BRIEF.md`](../../docs/marketing/DESIGN_BRIEF.md) §5.
> Companion: [`../campaign-plan/CAMPAIGN_PLAN.md`](../campaign-plan/CAMPAIGN_PLAN.md) (the plan),
> [`../../docs/marketing/TEASER_PACK.md`](../../docs/marketing/TEASER_PACK.md) (taglines + video script).

---

## A. The teaser arc — 5 posts, T-5 → T-1 days (X / Mastodon / LinkedIn)

**T-5 · Premise**
> Most AI assistants make you choose: useful, or private.
> We refused.
> Something local-first is coming. 🧵

**T-4 · Proactivity**
> Your assistant shouldn't wait to be asked.
> Imagine 16 specialist agents that work 24/7 on *your* hardware — find their own work, do the safe
> things silently, and wait for you when something cannot be undone.

**T-3 · Governance (the differentiator)**
> The 2026 lesson: an autonomous AI agent with no brakes becomes the #1 infostealer target.
> We took the other road.
> Every autonomous action checked against a risk policy. What cannot be undone waits for you. All of
> it in a hash-chained audit log. The family agent never uses a cloud model — enforced in code, not a
> setting.

**T-2 · Memory**
> It gets better the longer you use it.
> As you talk, it picks out people + projects + facts into a knowledge graph on your machine.
> Switch living memory on, and a nightly pass consolidates the day.
> A memory you can read and delete.

**T-1 · The reveal teaser**
> Tomorrow.
> 16 agents. One system. Your data stays home.
> Local-first. Governed. $0/month. Open.

---

## B. Launch-day posts

**X / Mastodon — the reveal**
> It's here: **Nerva** — a personal AI operating system you actually own.
>
> · 16 specialist agents, on your own GPU
> · proactive, governed (approval queue + hash-chained audit log)
> · a knowledge-graph memory you can read and delete
> · a family agent that never uses a cloud model
> · $0/month, zero cloud by default, open
>
> The AI that works while you sleep → github.com/andrei649/jarvis-hub

**Show HN — title + first comment**
> **Title:** Show HN: Nerva — a governed, local-first multi-agent AI assistant
>
> **First comment:** I built Nerva because I wanted the always-on AI agent everyone chased in
> 2026 — without the part where my private life lives on someone else's servers, and without the
> ungoverned-autonomy security disasters.
>
> It's 16 specialist agents coordinated by an orchestrator, running locally via LM Studio/Ollama.
> What makes it different from a chatbot: it's *proactive* (a self-tasking queue runs 24/7), it
> *compounds* (a knowledge graph with fused recall, plus a nightly consolidation you switch on), and
> it's *governed* — every autonomous action is risk-classified, what cannot be undone waits in an
> approval queue, and it all goes to a hash-chained audit log you can verify. The
> family/security/digital-twin agents are code-enforced to never use a cloud model.
>
> The hub is pure Python with 40,000+ automated tests, self-hostable in one command (the installer ends
> with a real start and one scripted chat turn). Honest about limits: a small local model is weaker at
> heavy reasoning. No cloud model is used until you connect one, and one agent, Athena, is cloud-only and
> stays unavailable until you do. Happy to go deep on the
> architecture, the governance model, or the design trade-offs. Repo: [link].

**r/LocalLLaMA — value-first post**
> **Title:** I built a local-first, governed multi-agent personal assistant — 16 agents on your own GPU, every autonomous action audited
>
> Body: Runs on LM Studio/Ollama. 16 specialist agents (daily intel, calendar, research, finance,
> infrastructure, family memory…) coordinated by an orchestrator, talking over web, voice and
> Telegram. The part I care most about: it *acts* for you, but every autonomous action is checked
> against a risk policy, what cannot be undone waits in an approval queue, and it all lands in a
> hash-chained audit log; strict-local agents never use a cloud model. Memory is a knowledge graph +
> fused vector recall, not just RAG-over-docs. The hub is pure Python, 40,000+ automated tests,
> one-command install, `docker-compose` included. Hardware: runs on a single consumer GPU. AMA on the stack / governance / why local-first.
> Repo + compose: [link]

**r/selfhosted — tailored**
> **Title:** Nerva — a self-hosted personal AI that's proactive AND governed (approval queue + hash-chained audit log)
>
> Body: For the "I want an AI assistant but not on someone's cloud" crowd. Self-host the whole thing;
> no cloud model is used until you connect one. It's multi-agent + proactive (24/7 self-tasking queue)
> but with brakes: every autonomous action is risk-gated and audited, with a kill-switch. $0/month on
> local models, open, one-click install that ends with a real start as a check. Stack + screenshots inside. [link]

---

## C. The launch thread (X — 7 tweets, fire after the reveal)

1. We built the always-on AI agent everyone wanted in 2026 — with the governance, audit, and privacy the viral one was missing. Here's what's different. 🧵
2. **It's local-first.** 16 specialist agents run on your own GPU via LM Studio/Ollama. No cloud model is used until you connect one. $0/month.
3. **It's proactive.** A self-tasking queue runs 24/7. It finds its own work, does reversible things silently, and escalates the rest. Read the request and approve it on Telegram.
4. **It's governed.** Every autonomous action is risk-classified: read-only and reversible run free; irreversible or costly wait for you. All of it lands in a hash-chained audit log you can verify with one call.
5. **It compounds.** As you talk, people, projects and facts go into a knowledge graph on your machine that later answers can draw on. Switch living memory on, and a nightly pass consolidates the day. You can read and delete all of it.
6. **The proof it's real, not a demo:** during hardening, an audit caught that the *family* agent could fall back to the cloud if the local model was down. One line. Caught pre-launch. Now impossible by construction — with a test that fails if anyone reintroduces it. *That's what "governed" means here.*
7. A pure-Python hub, 40,000+ automated tests, self-host in one command. The AI that works while you sleep — owned by you. → github.com/andrei649/jarvis-hub

---

## D. Long-form — blog/dev.to post outline (founder voice)

**Title:** *Why I built a governed, local-first AI assistant (and what the 2026 agent meltdown taught me)*

1. **The two false choices** — useful-but-cloud vs. private-but-a-toy; reactive-but-safe vs. autonomous-but-reckless.
2. **2026's cautionary tale** — the viral always-on agent that became the #1 infostealer target (plaintext secrets, ungoverned autonomy). The demand was real; the safety wasn't.
3. **The thesis: local-first + governed is the durable answer** — privacy promise *and* cost advantage in one move.
4. **How it works** — 16 agents, the orchestrator, the autonomy queue + risk gate, the knowledge graph, the hash-chained audit log, the strict-local agents.
5. **The honesty discipline** — the BUG-14 story; why "enforced in code, proven by tests" beats a values page.
6. **What it costs** — $0/month, hybrid by choice, your data trains no one.
7. **Try it** — one-command self-host; what comes after 1.0.

> Reuse the full long-form body from [`../../docs/marketing/ANNOUNCEMENT.md`](../../docs/marketing/ANNOUNCEMENT.md).

---

## E. Evergreen / post-launch cadence (the flywheel)

| Cadence | Content | Channel |
|---------|---------|---------|
| Weekly | "Shipped this week" — one real improvement, building-in-public | X + changelog + Discord |
| Bi-weekly | A single agent spotlight (what Friday/Vision/Frigga does, with a real screenshot) | X + blog |
| Monthly | A deeper piece (the memory graph, the governance model, a competitor-honest comparison) | Blog / dev.to |
| On-demand | Answer every GitHub issue + Reddit/HN comment — durable winners "kept shipping in public" | GitHub / Reddit / HN |
| When earned | Reshare community YouTube tutorials / setups | X + Discord |

---

## F. Hashtag / community kit

- Tags: `#localfirst` `#selfhosted` `#privacy` `#opensource` `#AI` `#LLM` `#homelab` `#LocalLLaMA`
- Communities: r/LocalLLaMA, r/selfhosted, r/homelab, r/opensource, HN, lobste.rs, Mastodon
  fosstodon.org, relevant Discords.
- One-liner for bios/OG: *Local-first, governed personal AI OS. 16 agents, proactive, on your own GPU. Your data stays home.*

---

*Every count in this file is checked against the product by `tests/test_marketing_readme_assets.py`:
16 agents, 3 channels (web, voice, Telegram), 40,000+ automated Python tests. Re-verify competitor
claims (competitive brief §7) before any comparison post.*
