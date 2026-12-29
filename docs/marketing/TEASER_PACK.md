# Nerva — Teaser Pack

> Short-form, drop-in marketing copy for the launch teaser phase. Everything here is ready to paste
> or hand to Claude Design / a video tool. Voice: calm, specific, butler-not-hype (`BRAND_BOOK.md` §6).
> Visual direction for any asset: the Ledger design in `BRAND_BOOK.md` §7, with real screens of the
> product — no stock photos, no mascots.
> The counts are checked against `project-status.json` by `tests/test_o26_p3_6_landing_page.py`.
> Two things are off until the owner turns them on, and every snippet here that names one says so: living
> memory (`cognition.enabled`) and the key that makes the audit log tamper-evident (`NERVA_AUDIT_KEY`).
> Keep that clause when you shorten one. Never say that approvals become rarer with use: a good
> record removes no approval request today, even with `autonomy.earned_autonomy_enabled` on.

---

## 1. The taglines (rotate by surface)

- **The AI that works while you sleep.**
- Your AI. Your hardware. Your rules.
- 16 agents. One system. Your data stays home.
- Finally: an AI that knows when to ask.
- Owned by you. Governed by you. $0/month.
- From chat to cortex — the operating system for your life.

---

## 2. Social posts (X / LinkedIn / Mastodon — ready to schedule)

**Teaser 1 — the premise**
> Most AI assistants make you choose: useful, or private.
> We refused.
> Nerva puts 16 specialist agents on your own hardware. 15 of them need no cloud model.
> Proactive. Governed. $0/month. No cloud model until you connect one. ↓

**Teaser 2 — proactivity**
> Your assistant shouldn't wait to be asked.
> Nerva runs a self-tasking queue 24/7 — it finds its own work, does the safe things silently,
> and asks you only for the ones that matter.
> Local. Yours.

**Teaser 3 — the governance angle (the differentiator)**
> The 2026 lesson: an autonomous agent with no brakes becomes the #1 infostealer target.
> Nerva took the other road. Every autonomous action checked against a risk policy.
> The risky ones wait for you. All of it in a hash-chained audit log. The family agent never
> uses a cloud model — enforced in code, proven by tests.

**Teaser 4 — the compounding memory**
> It gets better the longer you use it.
> As you talk, Nerva picks out people + projects + facts into a knowledge graph on your machine.
> Switch living memory on, and a nightly pass consolidates the day.
> A system that learns your life, in a memory you can read and delete.

**Teaser 5 — the reveal / launch day**
> It's here.
> Nerva v1.0 — a personal AI operating system you actually own.
> 16 agents · governed autonomy · opt-in living memory · $0/month · zero cloud by default.
> Self-host in minutes → [link]

**One-liner (for a pinned bio / OG description):**
> Local-first, governed personal AI OS on your own hardware. 16 agents, proactive. Your data stays home.

---

## 3. 60-second teaser video script

> Format: screen-recording of the real interface, plain captions, a calm low synth bed. No voiceover
> required — text-on-screen carries it. "Take" is a clip of `node scripts/hud_footage.mjs` with its
> source, or a recording made by hand. Record with `--seconds 16`, the longest use of one clip. Page names
> are in italics; the words a page draws are in quotes; the phone's buttons are in bold. A demo
> take keeps the demo notice in frame.

| Time | On screen | Take | Caption |
|------|-----------|------|---------|
| 0:00–0:04 | The caption alone, on plain Carbon. | title card | `Every AI assistant wants your data in someone else's cloud.` |
| 0:04–0:08 | *Today* fades up: the day, the conversation, the docket. | `hero`, live | `This one doesn't.` |
| 0:08–0:16 | The *Agents* page, *Roster*; names in view: Friday, Pepper, Vision, Frigga. | `agents`, live | `16 specialist agents. One system, on YOUR hardware.` |
| 0:16–0:24 | *Autonomy*: the "Morning brief", then the "Observer log". | `governed-autonomy`, demo | `It works while you sleep — and asks you only when it matters.` |
| 0:24–0:32 | *Home*: a file delete "awaits your signature"; `delete` is typed, "Sign" is pressed, the card says "Signed." Cut to *Files*: the file is gone. | `approved-action`, live | `Read it, then approve it. You decide what goes ahead.` |
| 0:32–0:40 | *Trust*: the record reads "Chain intact". | `trust-center`, live | `Every action governed. Every action on the record.` |
| 0:40–0:48 | *Trust*: "Where work ran", the runs "sent to local runners". | `trust-center`, live | `No cloud model until you connect one.` |
| 0:48–0:54 | *Frigga · Family*: the banner "Local-only space". | `strict-local`, demo | `The family agent never uses a cloud model. Enforced in code.` |
| 0:54–0:60 | The wordmark. | title card | `Nerva. The AI that works while you sleep. — $0/month. Self-hosted. Yours.` |

The script records every take but the title cards, so what is left is the cut. `FOOTAGE_RUNBOOK.md` says why a clip needs
the source given here.

**The phone version of 0:24–0:32**, if you have a Telegram bot, is recorded by hand: the card for the same
delete, your tap on **Show the request**, the whole request, your tap on **Approve once**. The exact steps are in
the runbook's section 6.3.

**15-second cut** (for vertical/Reels): rows 0:00–0:08, then five seconds of 0:24–0:32 and two of the
wordmark.

---

## 4. Email / waitlist snippets

**Subject lines (A/B):**
- The AI that works while you sleep
- Your AI. Your hardware. $0/month.
- We built the always-on assistant — without the cloud

**Teaser email body (short):**
> You've seen the always-on AI agents. You've also seen how they end up — your private data on
> someone else's servers, autonomy with no brakes.
>
> **Nerva is the other path.** 16 specialist agents in one system on *your* hardware. They work
> proactively around the clock, ask before anything risky, and keep a hash-chained audit log. The
> family agent never uses a cloud model.
>
> $0/month. Zero cloud by default. Owned by you.
>
> **Version 1.0 is out.** Self-host it today: [GitHub →]

---

## 5. Landing-page hero block

```
THE AI THAT WORKS WHILE YOU SLEEP

A local-first personal AI operating system on your own hardware.
16 specialist agents, proactive and governed. No cloud model
until you connect one. $0/month.

[ Self-host now ]

  ● 16 agents      ● Governed autonomy     ● Opt-in living memory
  ● Zero cloud by default      ● Hash-chained audit   ● $0 / month
```

Add a "Watch the 60s video" button only once the video exists.

**Three value props (below the hero, icon + line each):**
- **Private by architecture** — local inference; no cloud model is used until you connect one.
- **Proactive, not reactive** — works 24/7, does the reversible things silently, and escalates only what matters.
- **Governed, provably** — reversible/irreversible approval queue + hash-chained audit log; the
  promises are enforced in code and proven by tests.

---

## 6. Asset shot list (for whoever produces the visuals)

Capture these from the running product (they read as "real product", which is the whole brand). They are
the seven clips `node scripts/hud_footage.mjs` records, in its order; `FOOTAGE_RUNBOOK.md` says which need
real data and which the demo sample:
1. `hero` — *Today* at rest: the day, the conversation and the docket. (Social preview + README hero.)
2. `trust-center` — *Trust*: the record reading "Chain intact" + the runs "sent to local runners".
3. `governed-autonomy` — *Autonomy*: the "Morning brief", the "Observer log" and the "Autonomy mode". The
   approval itself is `approved-action`.
4. `morning-brief` — *Vision · Knowledge*: the "Research queue" and the "Daily digest".
5. `strict-local` — *Frigga · Family*: the banner "Local-only space", the privacy proof point.
6. `agents` — *Agents*, *Roster*: every agent by name.
7. `approved-action` — one real action from request to record: a delete asked for on *Files*, its card that
   "awaits your signature" on *Home*, the word "Signed.", the file gone, and both entries under "The record" on *Trust*.

> Reuse rule: never stage fake data for a shot. Demo mode is clearly badged; use it, or use real
> data. The honesty *is* the marketing.
