# Predare către Antigravity, apoi ChatGPT (2026-12-28)

Owner-ul mută dezvoltarea de aici la alte două unelte: **întâi Antigravity, până termină, apoi ChatGPT continuă**.
Duminică, 2027-01-03, după ora 22:00, se face un review a ce s-a lucrat.

## Unde suntem

- Branch de integrare: `claude/admiring-bohr-a16pzi`, PR #1572 (draft, spre `main`).
- Commit trimis la predare: `8ec6fb3f`.
- Starea cerințelor din inventarul de referință (`docs/research/2026-12-23-hermes-closure.csv`): closed 404, owner 22, excluded 7, advanced 5.
- Rândurile din BACKLOG: `python scripts/backlog.py counts` și `open` (la predare 46 deschise, dintre care 21 pentru un agent).

## Cum lucrezi

1. Citește `AGENTS.md`. Apoi acest fișier.
2. **Nu lucra direct pe `claude/admiring-bohr-a16pzi` și nu face push pe el.**
   - Antigravity: branch `antigravity/continuare`, pornit din `claude/admiring-bohr-a16pzi`.
   - ChatGPT: branch `chatgpt/continuare`, pornit din `antigravity/continuare` după ce Antigravity a terminat.
3. Fiecare are un PR **draft** cu baza pe branch-ul din care a pornit. Un PR care nu e draft și e curat poate fi integrat automat din oră în oră; lasă-l draft. Owner-ul decide ce se integrează.
4. Un commit (sau câteva) pentru fiecare temă, cu test prin intrarea reală. Un rând se marchează închis doar când propoziția de acceptare e adevărată în produs; altfel rămâne „partial”, cu ce lipsește scris clar.
5. Niciun test sărit, dezactivat sau slăbit ca să treacă CI. Fără deploy, servicii plătite, dependențe noi sau ștergeri de cod fără acordul owner-ului. Regulile de securitate nu se slăbesc. Repo-ul e public: nimic personal în el.
6. La final, scrie în `docs/handoff/` un raport scurt: ce s-a închis, ce nu, ce teste ai rulat și ce n-ai rulat.

## Ce urmează, în ordine

### 1. CI roșu sau neverificat
Verifică întâi CI-ul pe commit-ul de mai sus. La ultimul rezultat văzut (commit `e2e8d186`):
- `language-servers (windows)`: pyright tace după `initialize` și trei cereri `workspace/configuration`; cauza e necunoscută. S-a adăugat un jurnal `Trace` în testul nativ H055; citește-l.
- `terminal (windows)`: testele au fost corectate; editorul de linie pe ConPTY nu e verificat.
- macOS: corectura seatbelt nu e confirmată; unele joburi au fost anulate pentru că GitHub n-a alocat mașini; testul H223 despre programul oprit la cerere e nelămurit.
- Dependabot raportează vulnerabilități pe `main`; nu au fost analizate.

### 2. Felii oprite înainte de a începe
Cerințele complete sunt în folderul `2026-12-28-open-requirements/`.

| Temă | Cerințe |
|---|---|
| `session-kernel-lifecycle` | [H660](2026-12-28-open-requirements/H660.md), [H595](2026-12-28-open-requirements/H595.md) |
| `terminal-transcript-and-display` | [H229](2026-12-28-open-requirements/H229.md), [H420](2026-12-28-open-requirements/H420.md), [H291](2026-12-28-open-requirements/H291.md) |
| `terminal-look` | [H230](2026-12-28-open-requirements/H230.md), [H228](2026-12-28-open-requirements/H228.md), [page-skins](2026-12-28-open-requirements/page-skins.md) |
| `nerva-command-install` | [H001](2026-12-28-open-requirements/H001.md) |
| `first-party-feature-bindings` | [H358](2026-12-28-open-requirements/H358.md) |
| `voice-matrix-and-fallback` | [H613](2026-12-28-open-requirements/H613.md) |
| `delegation-tree-archive` | [H237](2026-12-28-open-requirements/H237.md) |
| `composer-pdf-side-question` | [H240](2026-12-28-open-requirements/H240.md) |
| `acp-session-mcp` | [H545](2026-12-28-open-requirements/H545.md) |
| `acp-editor-clients` | [H603](2026-12-28-open-requirements/H603.md), [H639](2026-12-28-open-requirements/H639.md) |
| `openai-api-surface` | [H560](2026-12-28-open-requirements/H560.md), [H614](2026-12-28-open-requirements/H614.md) |
| `a2a-v1-wire` | [H561](2026-12-28-open-requirements/H561.md) |
| `tool-surface-doc-check` | [H325](2026-12-28-open-requirements/H325.md) |
| `batch-prompt-runner` | [H589](2026-12-28-open-requirements/H589.md) |

### 3. Defecte mici văzute și nereparate
- Cele din [small-manual-2](2026-12-28-open-requirements/small-manual-2.md) (începe cu cheia de audit).
- `POST /api/arena/run` cu candidați text răspunde 500.
- `MemoryStore()` fără argument scrie în interiorul instalării.
- `agent_card.card()` numără greșit skill-urile.
- `JARVIS_SECRET_KEY` din `.env` nu poate fi mutat în keychain.
- Un tur de oaspete vede numele din browser ale owner-ului.
- Un blocaj din testul „reality harness” nu are limită de timp; oaspeții din Telegram intră în numărătoarea de buclă a hub-ului.

### 4. Alte rânduri deschise din BACKLOG
`python scripts/backlog.py open`, apoi `show <ID>`: familiile HM, SW-01…06, WP, DRA, GAP, NWS-10, L4719, L8407, L8488, L8619. Multe cer owner-ul sau hardware; nu le forța (`docs/OWNER_TASKS.md`).

### 5. De făcut la sfârșit
Note pe rândurile din BACKLOG, curățarea CHANGELOG, suitele complete (backend, frontend, E2E, ambele comutatoare de kernel).

## Decizii care așteaptă owner-ul
- O instalare nouă fără `NERVA_PUBLIC_PROFILE=1` pornește cu datele owner-ului.
- Decizia P2 și rândurile de owner A3, A4, A6, T-0.29.
