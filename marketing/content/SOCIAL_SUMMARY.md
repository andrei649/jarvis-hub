# Social Summary — the "for everyone waiting" status update (EN + RO)

> Paste-ready posts for the audience that is *already waiting* for the product — followers,
> alpha-list, friends-of-the-project. This is the **status update**, distinct from the
> launch-day reveal (that lives in [`CONTENT_CALENDAR.md`](CONTENT_CALENDAR.md) §B).
> The agent count, the channels and the test and route floors are checked against the product by
> `tests/test_marketing_readme_assets.py`; the approved framings are in
> [`DESIGN_BRIEF.md`](../../docs/marketing/DESIGN_BRIEF.md) §5. Voice: calm, specific,
> butler-not-hype (Brand Book §6).
>
> **Link to use everywhere:** <https://github.com/andrei649/jarvis-hub>

---

## A. English — long form (LinkedIn / Mastodon / Facebook)

> **Status update for everyone waiting on Nerva.**
>
> The short version: 1.0 is out, and what counts now is proof — real people using it for real weeks.
>
> What it is, in one paragraph: a personal AI operating system that runs **on your own
> hardware**. 16 specialist agents work 24/7 on your GPU (LM Studio / Ollama) — daily intel,
> calendar, research, finance, infrastructure, family. Proactive, but with brakes: every autonomous
> action is checked against a risk policy, what cannot be undone waits in an **approval queue**, and
> it all lands in a **hash-chained audit log**. What it learns goes into a knowledge graph on your
> machine that you can inspect and delete. The family agent **never uses a cloud model** — enforced in
> code, not in a settings page. $0/month on local models; no cloud model is used until you connect one.
>
> Where it stands today: 40,000+ automated backend tests, 1,000+ HTTP routes, 3 channels (web,
> voice, Telegram). One-click install on Windows (`INSTALL.bat`), `install.sh` on Linux/macOS.
>
> What's next: 1–3 design partners using it for real, and a demo recorded on a real machine.
>
> You can self-host it today, open and free:
> 👉 https://github.com/andrei649/jarvis-hub
>
> A private AI that works while you sleep — owned by the person it serves.

## B. English — short form (X / threads opener)

> Quick update for everyone waiting on **Nerva** 👇
>
> 1.0 is out: 16 agents on *your* GPU, an approval queue + a hash-chained audit log, a
> knowledge-graph memory you can read and delete, 3 channels (web, voice, Telegram). $0/month, cloud
> strictly opt-in.
>
> Next up: real people using it for real weeks.
>
> Self-host it today ⭐ → https://github.com/andrei649/jarvis-hub

---

## C. Română — formă lungă (Facebook / LinkedIn)

> **Update pentru toți cei care așteaptă Nerva.**
>
> Pe scurt: 1.0 a ieșit, iar ce contează acum e dovada — oameni reali care îl folosesc săptămâni la rând.
>
> Ce este, într-un paragraf: un sistem de operare AI personal care rulează **pe hardware-ul
> tău**. 16 agenți specialiști lucrează 24/7 pe GPU-ul tău (LM Studio / Ollama) —
> brief zilnic, calendar, research, finanțe, infrastructură, familie. Proactiv, dar cu frâne: fiecare
> acțiune autonomă e verificată după o politică de risc, ce nu se poate anula așteaptă într-o **coadă
> de aprobare**, iar totul rămâne într-un **jurnal de audit înlănțuit criptografic**. Ce învață ajunge
> într-un graf de cunoștințe de pe mașina ta, pe care îl poți inspecta și șterge. Agentul de familie
> **nu folosește niciodată un model din cloud** — garantat în cod, nu dintr-o setare. 0 lei/lună pe
> modele locale; niciun model din cloud nu e folosit până nu conectezi tu unul.
>
> Unde suntem azi: 40.000+ de teste automate pe backend, 1.000+ de rute HTTP, 3 canale (web, voce,
> Telegram). Instalare one-click pe Windows (`INSTALL.bat`), `install.sh` pe Linux/macOS.
>
> Ce urmează: 1–3 design partners care îl folosesc pe bune și un demo filmat pe o mașină reală.
>
> Îl poți instala deja de azi, open & self-hosted:
> 👉 https://github.com/andrei649/jarvis-hub
>
> Un AI privat care lucrează în timp ce tu dormi — deținut de omul pe care îl servește.

## D. Română — formă scurtă (X / story)

> Update scurt pentru cei care așteaptă **Nerva** 👇
>
> 1.0 a ieșit: 16 agenți pe GPU-ul *tău*, coadă de aprobări + jurnal de audit înlănțuit criptografic,
> memorie într-un graf pe care îl poți citi și șterge, 3 canale (web, voce, Telegram). 0 lei/lună,
> cloud doar opt-in.
>
> Urmează: oameni reali care îl folosesc săptămâni la rând.
>
> Instalează-l azi ⭐ → https://github.com/andrei649/jarvis-hub

---

## Usage notes

- **Keep the floors** — the counts are written as "N+" because the exact ones move every day; source
  of truth is `project-status.json` / [`STATUS.md`](../../STATUS.md). A stale stat is a brand bug.
- **Tamper-evident** needs `NERVA_AUDIT_KEY`, and the nightly memory pass is opt-in: say so if you add
  either one.
- Pair the long form with the Today page (Brand Book §9 social preview); the short
  form stands alone.
- Suggested tags where they fit the platform: `#localfirst #selfhosted #privacy #AI #opensource`.
- The full feature/install/roadmap sheet to link from a comment or reply:
  [`docs/FEATURES.md`](../../docs/FEATURES.md).
