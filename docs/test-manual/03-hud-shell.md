# 03. HUD v2 shell — chrome, navigation, chat pane

> **Scope.** Everything that frames the panels: the served bundle and its build identity; the page frame
> on every page (the masthead with its nine areas, the running head with its six trust signals, the
> notices, the search and command sheet, the running foot — §03.12); Home (the day's verdict, the
> docket, Today); Glance and Cinema; the conversation (composer, streaming, stop, transcript
> rehydration, rich-text rendering); the FIRST RUN gate and onboarding dial; the demo sample; and the
> cross-cutting layer (stored preferences, analytics beacon, page widths, keyboard-only operation,
> reduced motion, contrast). **Deliberately left to siblings:** the *contents* of each area page and
> each panel (§04, §05), the Neural Mesh canvas internals (§05), the voice loop, channels and mobile
> (§11), Mission Control / standalone pages / legacy `/v1` HUD (§06), agent answer quality and the
> fabrication rail itself (§02). Where a check here needs a panel as a cross-check witness, it names
> the panel but grades only the frame.
>
> **Prereqs for this whole section.** Nerva booted from the repo root (`python serve.py`, default
> `JARVIS_PORT=8080`); Chrome or Edge on the RTX 5090 Windows box; the v2 bundle present
> at `agents/web/v2/index.html` + `agents/web/v2/assets/` (already committed — `agents/web.py`
> returns a 503 "HUD v2 not built" page if it is missing); DevTools available (Console, Network,
> Application → Local Storage, device-toolbar). For the whole-section baseline run **do not** set
> `JARVIS_USER_TOKEN` (localhost is exempt); §03.Y turns it on deliberately.
> A model backend (LM Studio / Ollama) is needed only for the 🤖 cases.
>
> **Time.** ~3 h for one tester end to end: 10 m boot/build identity, 60 m the page frame and Home
> (§03.12), 10 m Cinema and the dossier, 45 m the conversation, 25 m first-run (needs two clean
> profiles), 10 m demo, 20 m storage + widths + keyboard + a11y, 20 m the adversarial set. Add 30 m if
> you rebuild the bundle (SHL-002).

Legend markers used here: 🔑 real secret/service · 🤖 model backend · 👁 visual judgement ·
🖥 owner hardware · 🌐 second LAN device · ⏱ restart/day boundary/soak · ♿ accessibility.
`Auto:` ✅ covered offline · ⚠️ partial · ❌ none.

**Two structural facts to internalise before you start, because several cases depend on them.**
(1) The frame is the *correctly grounded* half of this product: run 1's three fabrication blockers were
each caught by comparing a chat answer against a grounded reading on the same screen. Today that is
Home's day register: **Today** (calendar and weather), **This machine** (RAM, VRAM, GPU load) and the
verdict line. If they start lying, the only fabrication detector the product has goes dark, so they are
graded as harshly as the chat cases.
(2) The page is in the address: every area page is `/v2/<page>` and every panel is
`/v2/console/<id>`. Search (Ctrl K) opens any of them; the page **All pages** (`/v2/console`) lists them.

> **Retired 2026-11-24** on a case or a section means it tested the first HUD shell, which was deleted
> that day: its top bar, scrolling ticker, sixteen-button navigation column, two side columns, palette,
> full-screen ambient view and single console page. `docs/design/hud-next/PHASE_B_PLAN.md` is the plan;
> its §2.4 "Retired" says what replaced each part. The cases are kept for older run reports; skip them.
> §03.12 covers what replaced them.

> **Retired 2026-11-25** on a case means it tested something the owner removed that day
> (`docs/decisions/2026-11-25-nerva-finish-line.md`),
> here the WhatsApp bridge plugin and the agent Argus.
> The case is kept for older run reports; skip it.

---

## 03.1 Boot, build identity & the cold-navigation contract

#### SHL-001 — the served bundle is the bundle you are testing
- **Surface:** `GET /v2` (SPA shell) · **Tier:** open · **Auto:** ⚠️`frontend/e2e/hud.spec.ts` (mounts in real Chromium, no uncaught errors)
- **Why it matters:** run 1's false Kill-Switch "ENGAGED" was traced to *the committed v2 bundle*
  diverging from source. Every 👁 case below grades pixels, so you must first know which code painted them.
- **Steps:** 1) `curl -s http://127.0.0.1:8080/v2 | findstr assets` 2) note the hashed filenames.
  3) `dir agents\web\v2\assets` 4) compare.
- **Expected:** the `<script type="module" src>` and `<link rel=stylesheet href>` in the response name
  files that exist under `agents/web/v2/assets/`. On this revision `index.html` references
  `/v2/assets/index-<hash>.js` + `/v2/assets/index-<hash>.css` (vite content-hashes both — read the names out of `agents/web/v2/index.html`, never from this page), and both files are present. The page
  `<title>` is `NERVA · HUD`.
- **FAIL if:** a referenced asset 404s (the HUD will paint a blank `#root`) → **BLOCKER**.
- **Evidence:** the two filenames + `git rev-parse --short HEAD`, recorded in §0 of the run record.

#### SHL-002 — source ↔ bundle parity (do this once per run) 👁
- **Surface:** `frontend/` build · **Auto:** ❌
- **Steps:** 1) `cd frontend && npm ci && npm run typecheck && npm test` → typecheck clean, and the
  number of passing vitest tests is the one in `project-status.json`. 2) `npm run build` → output lands in
  `../agents/web/v2` (`frontend/vite.config.ts`). 3) `git status --short agents/web/v2`.
- **Expected:** either no diff (the committed bundle *is* the current source) or a diff you then use
  for the rest of the run — reload the HUD after building so §03.6-03.12 grade current code.
- **Also acceptable:** a diff limited to the asset hash + `index.html` reference (deterministic-build noise).
- **FAIL if:** the vitest count differs from `project-status.json` → **MAJOR** (finding in its own right);
  the build errors → **BLOCKER**.
- **Evidence:** `npm test` tail, `git status` output.

#### SHL-213 — the shell ships its security headers
- **Surface:** response headers of `GET /` · **Tier:** open · **Auto:** ✅`tests/test_hud_security_headers.py`
- **Why it matters:** the shell renders model output and backend strings; the CSP is the backstop behind
  React's escaping for SHL-185 / SHL-186.
- **Steps:** `curl -sI http://127.0.0.1:8080/` and read the headers. Then, in DevTools → Network, confirm
  no request leaves the origin (no `fonts.googleapis.com`, no CDN).
- **Expected:** `X-Content-Type-Options: nosniff`, `X-Frame-Options: SAMEORIGIN`,
  `Referrer-Policy: no-referrer`, and a `Content-Security-Policy` containing `default-src 'self'`,
  `object-src 'none'`, `frame-ancestors 'self'`, `base-uri 'self'`. Zero external hosts in the waterfall.
- **FAIL if:** a header is missing → **MAJOR**; any external font/script host → **MAJOR** (it breaks the
  local-first claim, and offline installs would degrade silently).

#### SHL-003 — cold navigation must not claim the hub is down (run-1 cosmetic regression) 👁⏱
- **Surface:** the running head and Home's verdict before the first answer · **Auto:** ✅`frontend/src/frame/RunningHead.test.tsx`, ✅`frontend/src/signals/verdict.test.ts` (the "checking" state)
- **Why it matters:** the HUD's first paint is a first impression *and* an honesty claim.
- **Prereq:** server confirmed healthy first: `curl -s http://127.0.0.1:8080/readyz` and `/status` both 200.
- **Steps:** 1) open a **fresh tab**, DevTools open with "Disable cache" ticked, Network throttled to
  "Slow 4G" so the frame is easy to catch. 2) navigate to `http://127.0.0.1:8080/v2/cockpit`. 3) screenshot
  within the first second. 4) let it settle 5 s and screenshot again.
- **Expected:** the first paint is neutral: signals read `Checking…`, the verdict reads `Checking…` and the
  docket `Checking the decisions feed…`. After it settles, **Data on screen** reads `Live · checked <time>`.
- **FAIL if:** the first paint says `Offline` or `The hub is not answering` while `/status` answers 200 →
  **MINOR (cosmetic)**. If it does **not** correct itself within two 30 s poll cycles → **MAJOR**.
- **Evidence:** both screenshots + the `/status` 200 timestamp from the same session.

#### SHL-004 — "not signed in" must not read as "the hub is down" 👁
- **Surface:** the running head, the docket and the verdict with a refused credential · **Auto:** ⚠️`frontend/src/signals/verdict.test.ts`, ⚠️`frontend/src/docket/Docket.test.tsx`
- **Why it matters:** `/status` is **open** tier but the agents list and the audit check are **user** tier and
  the decisions feed is **admin** tier, so a protected instance answers some reads and refuses others.
- **Prereq:** restart with `JARVIS_USER_TOKEN=devuser` set (see SHL-178 for the token-prompt path).
- **Steps:** 1) load `/v2/cockpit`. 2) dismiss the token prompt (press Cancel). 3) read the running head,
  the docket and the verdict.
- **Expected:** what was refused says so: the audit chain reads `Unknown — needs the owner credential` and
  the docket reads `Unknown — sign in as the owner to see what is waiting.` or says this browser has no
  owner credential. **Data on screen** is not `Offline`, because the hub answered `/status`.
- **FAIL if:** any line says the hub is not answering while `/status` answers → **MAJOR**; the docket says
  `Nothing is waiting for you.` when it was refused → **MAJOR**.
- **Evidence:** one screenshot containing the running head and the docket.

---

## 03.2 TopBar — clock, badges, toggles — retired 2026-11-24

All rows below are read from `frontend/src/shell.tsx:31-71` unless noted. Every badge has a `title`
tooltip; hover each and record the tooltip verbatim — the tooltip *is* the honesty statement.

| ID | Check | Do | Expect | Fail | Auto |
|----|-------|----|--------|------|------|
| SHL-005 | Wordmark + subtitle | Read top-left | `JARVIS` (l1) over `PERSONAL INTELLIGENCE · OS` (EN) / `INTELIGENȚĂ PERSONALĂ · OS` (RO) | MINOR — brand drift, see gap G1 | ❌ |
| SHL-006 | Clock ticks | Watch 3 s | `HH:MM:SS`, 24 h, zero-padded, updates every 1 s (`primitives.tsx:56-62`) | MINOR | ❌ |
| SHL-007 | Date line | Read under the clock | `DDD NN MMM YYYY`, e.g. `SAT 25 JUL 2026`; RO gives `SÂM`/`IUL` (`primitives.tsx:64-69`) | MINOR | ❌ |
| SHL-008 | AGENTS badge count | Compare to `curl -s /status \| python -m json.tool` `agents_total` | Badge `N en`; N == `agents_total` | MAJOR if divergent | ❌ |
| SHL-009 | AGENTS running suffix | Trigger a long chat turn, watch the badge | ` · N ▶` appears only while an agent's status is `busy`/`active` (`mesh.tsx:62-65`) | MINOR | ⚠️`frontend/src/test/mesh.test.tsx` (predicate only) |
| SHL-010 | LLM `● READY` 🤖 | Load a model in LM Studio, reload | Green `● READY`, tooltip `model loaded: <exact model id>`; the id equals `/status` `loaded_model` | BLOCKER if the tooltip names a model that is not resident | ❌ |
| SHL-011 | LLM `○ NO MODEL` 🤖 | Eject the model in LM Studio, keep the server running, wait one 30 s poll | Amber `○ NO MODEL`, tooltip `LM Studio reachable but no model is loaded` | MAJOR | ❌ |
| SHL-012 | LLM `○ OFFLINE` | Quit LM Studio and Ollama entirely, wait one poll | Grey `○ OFFLINE`, tooltip `no local LLM backend reachable` | MAJOR | ❌ |
| SHL-013 | LLM `○ —` (4th state) | First paint, or force `residency_state:"unknown"` | Grey `○ —`, tooltip `LLM state unknown` (`shell.tsx:40` fallback; the backend really does emit `unknown` — `local_model_inventory.py:445-446`) | MINOR | ❌ |
| SHL-014 | DATA `● LIVE` | Any tile carrying real data | Green `● LIVE`, tooltip `live backend data` | MAJOR | ⚠️`frontend/src/test/loaders.test.ts` (`out.live` derivation) |
| SHL-015 | DATA `○ EMPTY` | Server up, nothing connected, no model | Grey `○ EMPTY`, tooltip `server up — no live data yet (connect plugins / load a model)` | **BLOCKER if it shows LIVE with nothing connected** | ⚠️ same |
| SHL-016 | DATA `◐ DEMO` | Click `○ demo` | Amber `◐ DEMO`, tooltip `demo data — seeded sample, not your live backend`; demo wins over LIVE/OFFLINE (`shell.tsx:41`) | BLOCKER if DEMO can read as LIVE | ✅`frontend/src/test/demo-mode.test.tsx` |
| SHL-017 | %-LOCAL hidden when unknown | Fresh install, no routed runs, a cloud key set (`ANTHROPIC_API_KEY`) | The `% LOCAL` badge is **absent** (`app.tsx:122-123`: null → hidden) | **BLOCKER if it shows a number** | ⚠️`frontend/src/test/cinema.test.tsx` (same rule in Cinema) |
| SHL-018 | %-LOCAL from strict-local | No cloud keys at all | Badge shows `100%` and the EGRESS badge shows `⊘ SEALED`; the two must agree (`oauth.py:200`) | MAJOR if 100% without SEALED | ✅`tests/test_trust_api.py` |
| SHL-019 | %-LOCAL from real runs | After ≥1 routed chat turn, `curl -s /api/analytics/locality` | Badge value == `local_pct`; endpoint returns `null` before the first routed run (`analytics.py:132-144`) | MAJOR | ✅`tests/test_analytics.py` + run-history locality |
| SHL-020 | EGRESS `↗ HYBRID` 🔑 | `set ANTHROPIC_API_KEY=…`, restart, reload | `↗ HYBRID`, tooltip `hybrid — a cloud backend is reachable` | **BLOCKER if it still claims SEALED with a live cloud path** | ✅`tests/test_trust_api.py` |
| SHL-021 | MIC `⊘ MUTED` | `set JARVIS_MIC_MUTED=1`, restart, reload | `⊘ MUTED`, tooltip `microphone muted (JARVIS_MIC_MUTED)`; the composer mic button dims to 40 % opacity (`cockpit.tsx:226`) | MAJOR — a false "muted" is a privacy claim | ✅`tests/test_trust_api.py` |
| SHL-022 | MIC `● ON` | Unset the var, restart | `● ON`, tooltip `microphone live` | MAJOR | ✅ same |
| SHL-023 | demo toggle button | Click `○ demo` then `exit demo` | Label flips `○ demo` → `◐ demo`, button turns amber, URL gains `?demo=1`, banner appears; exiting removes the param with `replaceState` (no new history entry) | MAJOR | ✅`frontend/src/test/demo-mode.test.tsx` |
| SHL-024 | language toggle | Click the globe button twice | The button label shows the **current** language (`EN` → click → `RO`); rail labels, panel titles, clock date names and the composer placeholder switch together | MAJOR | ⚠️`frontend/src/test/i18n-completeness.test.ts` (key parity only) |
| SHL-025 | AMBIENT button | Click it | Ambient overlay opens (see SHL-083) | MINOR | ❌ |
| SHL-026 | ⌘K button | Click it | Palette opens focused on its input | MINOR | ⚠️`frontend/src/test/palette-tweaks.test.tsx` |
| SHL-027 | No accent control in the TopBar | Look for a theme swatch | There is **none** — accent is palette-only (`shell.tsx:271-274`); `accent` is passed to TopBar but unused | — (documentation check, not a defect) | ❌ |

#### SHL-028 — RO does not silently fall back to a key 👁
- **Surface:** every `t.*` string in the shell · **Auto:** ✅`frontend/src/test/i18n-completeness.test.ts`
- **Why it matters:** the offline gate proves EN and RO have identical key sets with no blanks
  (**62 keys each**, verified), so a raw key can never render. What it does **not** prove is that a
  visible string is *in* the i18n table at all.
- **Steps:** 1) switch to RO. 2) walk cockpit → agents → chat → each of the 13 other modes. 3) look for
  any literal token like `cogempty`, `killTitle`, `undefined` or `[object Object]`.
- **Expected:** no raw keys anywhere. Localized: rail labels (`Cabină / Chat / Proiecte / Agenți /
  Încredere / Memorie / Autonomie / Construire / Observă / Interop / Finanțe / Sănătate / Cunoaștere /
  Familie / Comunicări / Admin`), column heads (`ECHIPĂ`, `SISTEM`, `COADĂ DECIZII`, `VREME`, `AZI`,
  `PULS`, `REȚEA NEURALĂ`), tabs (`CONVERSAȚIE`, `COGNIȚIE`, `Artefacte`), composer
  (`VOCE · LOCAL`, `Vorbește sau scrie o comandă…`, `TRIMITE`), ticker head (`SITUAȚIE`, `TOTUL NOMINAL`).
- **Expected-and-known:** a large set of shell strings is **hardcoded English** and stays English in RO —
  record it, do not file 20 separate bugs. At minimum: all six badge values and tooltips, `roster offline
  — server unreachable`, `queue clear ✓`, `weather not connected`, `calendar not connected`,
  `no activity yet`, `<n> enabled`, `focus mode`, every Palette entry name, `FIRST RUN` /
  `let's get you to a working assistant` / `continue to cockpit →`, the DEMO banner, the `◇ WELCOME`
  banner, `Not connected` / `Design preview` / `◐ enable DEMO`, the `⚠ No reply …` notice, and the whole
  CONSOLE overlay.
- **FAIL if:** a raw i18n key renders → **MAJOR**. The hardcoded-English set → **MINOR** (one finding).
- **Evidence:** RO screenshots of cockpit + one empty mode + the first-run gate.

#### SHL-029 — RO diacritics render, do not tofu 👁♿
- **Steps:** in RO read `INTELIGENȚĂ`, `Agenți`, `Încredere`, `Sănătate`, `Cunoaștere`, `în așteptare`,
  and the Saturday date abbreviation `SÂM`.
- **Expected:** `Ț ț Ă ă Î î Ș ș Â â` all render as glyphs in both the UI font (Space Grotesk) and the
  mono font (JetBrains Mono). Both are self-hosted with a `unicode-range` that includes U+0000-00FF and
  U+0131/0152-0153 (`styles.css:6-22`) — `ș`/`ț` (U+0219/U+021B) are **outside** that range and fall back
  to the system font.
- **FAIL if:** any character shows as `□`/`?` → **MAJOR**. A visible font mismatch mid-word (fallback
  kicking in for `ș`/`ț`) → **COSMETIC**, but record it: `Auto:` ✅`frontend/src/test/self-hosted-fonts.test.ts`
  only proves the fonts are local, not that they cover Romanian.
- **Evidence:** zoomed screenshot of `Sănătate` and `în așteptare`.

---

## 03.3 Ticker — retired 2026-11-24

#### SHL-030 — the ticker header must not claim a state it cannot know 👁
- **Surface:** `shell.tsx:73-97`; feed = `GET /ticker` (**user**) via `loaders.ts:132-144` · **Auto:** ❌
- **Why it matters:** golden rule. The header is hardcoded: a pulsing **red** dot, the red label
  `SITUATION`, and the fixed text `ALL NOMINAL` (`t.allnominal`) — with **no dependence on `items`**.
- **Steps:** 1) live install, no plugins: read the ticker header. 2) generate a real alert-severity item
  (`curl -s /ticker` and confirm at least one row has `pri` mapping to `hi` or `warn` —
  `loaders.ts:140`). 3) read the header again while that item scrolls past.
- **Expected:** with zero items the header shows an honest "no signals yet"; with a `hi`/`warn` item on
  screen the header does **not** say ALL NOMINAL.
- **Known-current behaviour:** the header says `ALL NOMINAL` in **both** cases. Run 1 recorded exactly
  this shape (a real GECKO finance alert scrolling while other surfaces claimed all-clear).
- **FAIL if:** `ALL NOMINAL` is displayed with a `hi`-class item visible → **MAJOR** (green-looking
  screen over a real alert). With zero items → **MINOR**.
- **Evidence:** screenshot with the alert item and the header in the same frame + `curl -s /ticker` output.

| ID | Check | Do | Expect | Fail | Auto |
|----|-------|----|--------|------|------|
| SHL-031 | Item shape | Read one scrolling item | `AGENT` (accent) · *verb* (italic) · text · a 34 px progress bar filled to `bar`% · `│` separator (`styles.css:118-127`) | MINOR | ❌ |
| SHL-032 | Severity colour | Compare to `curl -s /ticker` | `pri:high`→ agent name red, `warn`→ amber, `ok`→ green, else accent (`loaders.ts:140`, `styles.css:122`) | MAJOR if a `high` row renders neutral | ❌ |
| SHL-033 | Duplicate items are cosmetic | Count visible items vs `/ticker` length | The track renders `[...items, ...items]` for a seamless marquee (`shell.tsx:75`) — you will see each item **twice**. Not a bug; do not file it | — | ❌ |
| SHL-034 | Hidden in chat mode | Press `9` (or click Chat) | The whole ticker bar disappears (`app.tsx:396` `hidden={mode==='chat'}`); it returns on any other mode | MINOR | ❌ |
| SHL-035 | Calm motion slows it | Palette → `Motion · Calm`, watch | Scroll duration doubles 58 s → 115 s (`styles.css:117`) | COSMETIC | ⚠️`frontend/src/test/palette-tweaks.test.tsx` |
| SHL-036 | Demo ticker is watermarked | Enable demo | 8 seeded items appear (PEPPER/ULTRON/STARK/VISION/GECKO/FRIDAY/HEPHAESTUS/ULTRON — `data.ts:102-111`) **and** the DATA badge reads `◐ DEMO` | BLOCKER if seeded items show with DATA `● LIVE` | ✅`frontend/src/test/app-demo-exit.test.tsx` |

---

## 03.4 Rail & mode navigation — retired 2026-11-24

The rail is built from `MODES` (`shell.tsx:9-29`): **16 modes + 3 separators = 19 array entries**.
Separators sit after `memory`, after `interop`, and after `family`. No entry sets `locked:true` on this
revision — see gap G2. The `Tabs` component exists but is unreachable: `ia` is hardcoded to `'rail'`
(`app.tsx:58`) — see gap G3.

For each row: click the rail button, then re-reach the same mode from the Palette, then (where a hotkey
exists) from the keyboard. All three must land on the same view. The "expect" column assumes a live
install with **no** admin token in `hud.admin_token` — several sources are admin-tier, which is why
`Not connected` is the correct outcome rather than a defect.

| ID | Mode | Rail label EN / RO | Hotkey | Reached by palette entry | Expect (live, nothing connected) | Fail |
|----|------|--------------------|--------|--------------------------|----------------------------------|------|
| SHL-037 | `cockpit` | Cockpit / Cabină | `1` | `Cockpit` | 3-column cockpit: roster, mesh+chat, context column | MAJOR |
| SHL-038 | `chat` | Chat / Chat | `9` | `Chat · focus` | Full-width focus chat, ticker hidden, head `DIRECT LINE · NERVA` | MAJOR |
| SHL-039 | `projects` | Projects / Proiecte | — | `Projects · rooms & missions` | Renders **always** (no live gate — `app.tsx:584`); Rooms/Missions/Activity panels each with their own honest empty state | MAJOR |
| SHL-040 | `agents` | Agents / Agenți | `2` | `Agents` | Agents grid + the right context column | MAJOR |
| SHL-041 | `trust` | Trust / Încredere | `3` | `Trust Center` | `ModeEmpty`: `TRUST & GOVERNANCE` / **Not connected** / "No live data from the backend for this view yet…" / `◐ enable DEMO`. Its sources are `/api/security/audit/intent` (open) and `/api/payments` (**admin**), so expect empty until the audit log has entries | MAJOR |
| SHL-042 | `memory` | Memory / Memorie | `4` | `Memory & Knowledge` | Live once `/memory/stats` answers (**open** tier) — the chip should read LIVE even on a fresh install | MAJOR |
| SHL-043 | `autonomy` | Autonomy / Autonomie | `5` | `Autonomy` | `ModeEmpty` "Not connected" — `/autonomy/brief` and `/autonomy/observer` are **admin** tier, so without `hud.admin_token` this is the correct state | MAJOR |
| SHL-044 | `build` | Build / Construire | `6` | `Build` | Live from `/api/workflows` + `/sandbox/status` (both **open**); `/api/skills/marketplace` is admin | MAJOR |
| SHL-045 | `observe` | Observe / Observă | `7` | `Observe` | Live from `/bench/stats`, `/api/quality`, `/api/resilience` (open) + `/api/traces` (user) | MAJOR |
| SHL-046 | `interop` | Interop / Interop | `8` | `Interop` | `ModeEmpty` — `/api/a2a/peers`, `/api/admin/mcp`, `/api/admin/widgets`, `/api/webhooks` are all **admin** tier | MAJOR |
| SHL-047 | `finance` | Finance / Finanțe | — | `Finance` | `ModeEmpty` unless a saved watchlist (user) or payment (admin) exists; **never** seeded balances | BLOCKER if seeded €-figures show outside demo |
| SHL-048 | `health` | Health / Sănătate | — | `Health` | `ModeEmpty` unless the `apple-health` plugin is configured; when live, rings/metrics are **emptied**, not seeded (`live.ts:412-415`) | BLOCKER if seeded 7 h 12 m sleep shows |
| SHL-049 | `knowledge` | Knowledge / Cunoaștere | — | `Knowledge` | `ModeEmpty` unless `/api/kg/entities` returns rows **and** `websearch` is configured (`live.ts:407-410`) | MAJOR |
| SHL-050 | `family` | Family / Familie | — | `Family · local` | `ModeEmpty` outside demo: no connector feeds it *(Retired 2026-11-25: the `whatsapp-bridge` plugin that did)* | BLOCKER if seeded "Cosmina / Max / Mama" shows outside demo |
| SHL-051 | `comms` | Comms / Comunicări | `0` | `Comms · inbox` | `ModeEmpty` / live from `/api/rooms` + `/api/channels/inbox` (both user) | MAJOR |
| SHL-052 | `admin` | Admin / Admin | — | `Admin · settings` | Live from `/plugins` (**open** tier) — expect LIVE with the real registry; the model list needs `/api/models/local` (**admin**) and must stay empty without a token (SHL-180) | MAJOR |

| ID | Check | Do | Expect | Fail | Auto |
|----|-------|----|--------|------|------|
| SHL-053 | Active state | Click each rail button | Exactly one `.rail-btn.active`: accent text, faint accent fill, and a 2 px accent tick bar to its left (`styles.css:141-142`) | MINOR | ❌ |
| SHL-054 | Tooltips | Hover each button | `title` == the localized label (`shell.tsx:105`) | COSMETIC | ❌ |
| SHL-055 | Separators | Count the hairlines | 3 (`.rail-sep`) grouping 6 / 4 / 4 / 2 buttons | COSMETIC | ❌ |
| SHL-056 | "Mode wiring in progress" must never appear | Visit all 16 modes | `ModeStub` (`app.tsx:23-36`) is **unreachable** — all 16 ids are handled by `modeComponent` | MAJOR if any mode shows `P0 · shell + cockpit live · build green` | ❌ |
| SHL-214 | `◐ enable DEMO` from a gated mode | On `trust`, click the `◐ enable DEMO` button in the empty card | Demo turns on (URL gains `?demo=1`, banner appears) **and you stay on `trust`**, which now renders seeded content behind a `● SEED` chip | MINOR if it navigates away or does nothing | ❌ |
| SHL-057 | Hotkeys ignored while typing | Focus the composer, type `1234567890 a m` | The text lands in the input; the mode does **not** change and no overlay opens (`app.tsx:179-180` guards `input`/`textarea`) | MAJOR | ❌ |
| SHL-058 | Hotkeys with a panel focused | Tab until a `.panel-body` (they carry `tabIndex=0`) has focus, press `3` | Mode switches to Trust — panel bodies are not text inputs, so this is expected | — | ❌ |
| SHL-059 | Pageview beacon per mode | DevTools → Network, filter `analytics/event`, switch 4 modes | 1 beacon on load + 1 per switch, body `{name:"pageview", path:"/<mode>", session_id}` to `POST /api/analytics/event` (open tier); the mount effect skips its first run to avoid a duplicate (`app.tsx:130-135`). The body carries **only** those keys — the backend model is `extra='forbid'` (`analytics.py:41`) | MINOR | ✅`frontend/src/analytics.test.ts` |
| SHL-060 | No mode is in the URL | Switch to `admin`, copy the URL, open it in a new tab | The URL never encodes the mode; the new tab lands on `cockpit`. Known limitation — record it, do not file twice | — | ❌ |

---

## 03.5 Command palette — retired 2026-11-24

Composition (`shell.tsx:250-288`): **31 entries** in 3 groups — *Go to* 17 (the 16 modes + `Ambient mode`),
*Theme* 5 (4 accents + language toggle), *Display* 9 (2 looks, 3 densities, 2 motions, scanline, dot grid).

| ID | Check | Do | Expect | Fail | Auto |
|----|-------|----|--------|------|------|
| SHL-061 | Open/close by keyboard | `Ctrl+K`, then `Ctrl+K` again | Opens, then **closes** (it is a toggle — `app.tsx:177`); Chrome's own Ctrl+K is suppressed by `preventDefault` | MAJOR | ❌ |
| SHL-062 | Autofocus | Open it and type immediately | Characters land in the input (focus is set 30 ms after open — `shell.tsx:246`) | MAJOR | ❌ |
| SHL-063 | Query resets on open | Type `fin`, Esc, reopen | The input is empty and selection is back on row 0 | MINOR | ❌ |
| SHL-064 | Match is substring, **not** fuzzy | Type `cock`, then `ckpt` | `cock` → `Cockpit`. `ckpt` → `no matches` (`shell.tsx:290` uses `String.includes`) | — (documentation: fuzzy is not implemented, gap G4) | ❌ |
| SHL-065 | Case-insensitive | Type `AMBER` | `Accent · Amber` matches | MINOR | ❌ |
| SHL-066 | Empty result state | Type `zzzz` | The list shows exactly `no matches`; footer still shows the 3 kbd hints | MINOR | ❌ |
| SHL-067 | Arrow navigation | Open, press ↓ ×5, ↑ ×2 | Selection moves one row per press, clamps at both ends (`shell.tsx:296-297`) | MAJOR | ❌ |
| SHL-068 | Enter runs the selection | Type `heal`, Enter | Palette closes **and** the mode becomes Health | MAJOR | ❌ |
| SHL-069 | Escape closes | Open, press Esc | Closes | MAJOR | ❌ |
| SHL-070 | Scrim click closes | Open, click the blurred backdrop | Closes; clicking inside the panel does **not** (`shell.tsx:303-304`) | MINOR | ❌ |
| SHL-071 | Mouse hover moves selection | Hover row 4 then press Enter | Row 4 runs (`onMouseEnter` sets `sel`) — a keyboard user who brushes the trackpad runs the wrong command | MINOR | ❌ |
| SHL-072 | Hotkey hints | Read the *Go to* group | Hints `1,9,,2,3,4,5,6,7,8` then blanks for finance/health/knowledge/family/admin/ambient — matching the real hotkey map (`app.tsx:181`) | MINOR if a hint names a key that does nothing | ❌ |
| SHL-073 | All 4 accents apply | Run each `Accent ·` entry | `data-accent` on `.hud-root` becomes cyan/amber/green/violet; the accent colour changes across rail, clock, bubbles; survives reload (`hud.accent`) | MINOR | ⚠️`frontend/src/test/palette-tweaks.test.tsx` (display axes only) |
| SHL-074 | Language entry | Run `Toggle language EN / RO` | Same effect as the TopBar globe | MINOR | ❌ |
| SHL-075 | Look Obsidian/Graphite ✓ marks | Run `Look · Graphite`, reopen | The active option carries a trailing `✓`; corner brackets (`.bk`) disappear and bubbles lose their clipped corners in Graphite (`styles.css:59,64`) | MINOR | ✅`palette-tweaks.test.tsx` |
| SHL-076 | Density 3-way | Run Compact / Normal / Comfy | `--pad`/`--gap`/base font change (11/9/13 px · default · 22/20/14.5 — `styles.css:67-68`) | MINOR | ✅ same |
| SHL-077 | Motion 2-way | Run `Motion · Calm` | `.ambient-anim` animations stop and mesh packets (`.pkt`) disappear (`styles.css:71-72`) | MINOR | ✅ same |
| SHL-078 | Scanline toggle | Run `Scanline · Off` | The moving scan bar and scan texture go to opacity 0 (`styles.css:80-82`); the label flips to `Scanline · On` | COSMETIC | ✅ same |
| SHL-079 | Dot grid toggle | Run `Dot grid · On` | The dot-grid texture layer becomes visible (`styles.css:78`) | COSMETIC | ✅ same |
| SHL-080 | Ambient entry | Run `Ambient mode` | The palette closes **first**, then Ambient opens (`app.tsx:459`) — no stacked overlays | MINOR | ❌ |
| SHL-081 | Missing entries | Search `console`, `cinema`, `demo`, `reload` | All four return `no matches` — the Console, Cinema, and the demo toggle have **no** palette entry (gap G5) | MINOR | ❌ |
| SHL-082 | Keyboard-only end to end | From a fresh load, without touching the mouse: `Ctrl+K` → `fam` → Enter → `Ctrl+K` → `cock` → Enter | You reach Family then Cockpit with zero clicks | MAJOR | ❌ |
| SHL-215 | Palette is English-only | Switch to RO, open the palette | Every row label is still English (`Cockpit`, `Look · Obsidian`, `Family · local`…). Record once, **MINOR** — do not file per row | MINOR | ❌ |

---

## 03.6 Cinema, models called, the dossier

#### SHL-083 — Ambient overlay 👁 — retired 2026-11-24
- **Surface:** `shell.tsx:326-354`, `.ambient` z-index 40 (`styles.css:408`) · **Auto:** ❌
- **Steps:** 1) press `a`. 2) read every element. 3) press Esc. 4) reopen, click anywhere, confirm exit.
  5) with ambient open, press `1`, `3`, `9`.
- **Expected:** big `HH:MM`, the localized date line, an EKG path, then a stat strip:
  `<non-idle>/<total>` over `AGENTS`, `<n>%` over `% LOCAL` **only when `localPct != null`**,
  `<n>` over `pending decisions`. With pending decisions, up to 3 lines appear with the agent name in
  accent and the body **stripped of markup** (`stripTags`, `shell.tsx:355`). Footer:
  `press ESC or click to wake`. Number keys do **nothing** while ambient is open (`app.tsx:178`).
- **Also acceptable (honest degradation):** `0/0 AGENTS`, no `% LOCAL` block, `0 pending decisions`.
- **FAIL if:** raw `**bold**` markers or `<b>` tags leak into an ambient line → **MINOR**; a `% LOCAL`
  figure appears while the TopBar badge is hidden → **MAJOR** (contradiction); `Esc` does not exit →
  **MAJOR** (you are trapped in a kiosk overlay).
- **Evidence:** screenshot; if pending items are present, redact family/finance content per the local-only rule.

#### SHL-205 — Ambient in DEMO mode carries no provenance watermark 👁 — retired 2026-11-24
- **Surface:** `Ambient` (`shell.tsx:326-354`), invoked at `app.tsx:461` · **Auto:** ❌
- **Why it matters:** golden rule. Cinema mode explicitly prefixes every tag with `DEMO ·`
  (`shell.tsx:373-377`), so the pattern exists — Ambient was simply not given it.
- **Steps:** 1) load `/v2/?demo=1`. 2) confirm the amber DEMO banner and `◐ DEMO` badge. 3) press `a`.
  4) screenshot the full ambient screen. 5) ask yourself the acceptance question: *if this screenshot were
  the only thing you saw, could you tell the numbers were fake?*
- **Expected:** the seeded counts (`14/15 AGENTS`, `87% % LOCAL`, `4 pending decisions` and up to three
  seeded PEPPER/STARK/ULTRON lines) are labelled as demo somewhere on screen.
- **Known-current behaviour:** `Ambient` receives no `demo` prop and renders no watermark; the
  `DemoBanner` lives inside `.shell` (z-index 1, `styles.css:88`) underneath the overlay (z-index 40), so
  it is not visible. The ambient screen presents seeded agent, locality and decision figures as if live.
- **FAIL if:** reproduced → **MAJOR** (a full-screen, screenshot-friendly, unlabelled seed display — this
  is the ambient/wall-display surface most likely to be photographed and shared). Gap G28.
- **Evidence:** the ambient screenshot in demo, plus the same screen in live mode for contrast.

#### SHL-084 — the CONSOLE button floats over Ambient 👁 — retired 2026-11-24
- **Surface:** `app.tsx:456-457` (inline `zIndex:50`) vs `.ambient` z-index 40
- **Steps:** 1) press `a`. 2) look at the bottom-right corner. 3) click `▦ CONSOLE`. 4) press Esc once.
- **Expected:** Ambient is a clean wall display — no HUD chrome on top of it.
- **Known-current behaviour:** the fixed `▦ CONSOLE` button paints **on top of** the ambient screen and
  is clickable; it also intercepts the "click to wake" gesture in that corner. Clicking it opens the
  Console (`.pal-scrim` z 80) over Ambient, and a single Esc closes **both** (each registered its own
  `keydown` listener).
- **FAIL if:** reproduced → **MINOR (cosmetic)**; if the double-close leaves the app in a state where
  the cockpit is unreachable → **MAJOR**.
- **Evidence:** screenshot of the ambient screen with the button visible.

#### SHL-085 — Cinema mode (full-bleed mesh) 👁
- **Surface:** `CinemaMesh` in `frontend/src/shell.tsx` · **Auto:** ✅`frontend/src/test/cinema.test.tsx`, ⚠️`frontend/e2e/hud.spec.ts` (opens with `m`, Esc closes)
- **Steps:** 1) press `m`. 2) read the top mark, the rotating tag (changes every 4.2 s), the bottom feed
  line and the stat row. 3) press Esc; reopen and click the `Esc` button top-right.
- **Expected (live):** mark `NERVA` + reactor; tags cycle exactly `Governed operator view` →
  `Current evidence only` → one of `Trust evidence unavailable` / `Cloud lane reported by trust status`
  / `Trust status connected`; feed line `the Cabinet is working…` only when an agent is executing or a
  task is running, else `no live activity`; stats `<n> agents live` and `<n>% sent to local runners` with
  its basis beside it (`by route`, or `strict-local setting, not measured`), the second **omitted
  entirely** when nothing is known.
- **Expected (demo):** every tag starts with `DEMO ·`.
- **FAIL if:** any tag claims `87% on-device`, `0 cloud leaks`, `always-on`, or `Private. Provable` —
  the prototype's fabricated copy — → **BLOCKER**. A percentage with no basis beside it → **MAJOR**.
- **Evidence:** three screenshots across one 12.6 s tag cycle.

#### SHL-086 — Console overlay open/close 👁 — retired 2026-11-24
- **Surface:** `ConsoleOverlay`, `gap.tsx:2856-2881` · **Auto:** ⚠️`frontend/src/test/gap-panels.test.tsx` (individual panels), ✅`frontend/src/test/panel-chip-coverage.test.ts` (every Card declares a live/seed signal)
- **Steps:** 1) press `` ` `` → opens. 2) press `` ` `` again → **closes** (toggle, `app.tsx:185`).
  3) reopen via the fixed `▦ CONSOLE` button. 4) press Esc → closes. 5) reopen, click the blurred scrim →
  closes. 6) reopen, click the `esc ✕` button → closes. 7) reopen and click *inside* a panel → stays open.
- **Expected:** header `CONSOLE` + `net-new capability surfaces (P4c) · live + mock-tolerant` + `esc ✕`;
  **9** section headings in this order: `START` (1 card), `HOME` (3), `MEMORY` (7), `TRUST` (14),
  `INTEROP` (7), `OBSERVE` (9), `BUILD` (8), `AUTONOMY & AGENTS` (10), `ADMIN` (8) — **67 cards total**
  (`gap.tsx:2844-2854`, counted), laid out in 3 columns of ~320 px.
- **FAIL if:** any of the four close paths fails → **MAJOR**; a section renders zero cards → **MAJOR**
  (grade the panels themselves in §05, not here).
- **Evidence:** one screenshot per section heading (scrolled), plus the DevTools Console cleared before
  opening — **any uncaught exception while mounting 67 panels is a BLOCKER for this section**.

#### SHL-087 — what a reply called, and where it was sent 👁🤖
- **Surface:** the footnote under a reply (`frontend/src/home/talk/ReplyFootnote.tsx`) and the "models called" dialog (`ProvModal` in `frontend/src/app.tsx`) · **Auto:** ✅`frontend/src/home/talk/ReplyFootnote.test.tsx`, ✅`frontend/src/test/model-call-provenance.test.ts`
- **Steps:** 1) send a real turn. 2) read the footnote under the reply. 3) when a reply used more than one
  model, open the list with the `+N more` control; close it with the scrim, then reopen and press Esc.
- **Expected:** the footnote names the provider and the model the hub reported: `Sent to <provider> on this
  computer · <model> · where it ran is not verified`, or `Sent to <provider> (cloud) · <model>`, or
  `No model call`, or `Where it ran: not reported`. The dialog lists each provider and model; both ways
  of closing it work and focus returns to the control that opened it.
- **FAIL if:** a cloud call is worded as local, or the footnote names a model that `/status` and the
  provider do not know → **BLOCKER**.
- **Evidence:** screenshot of the footnote + the same turn in `curl -s http://127.0.0.1:8080/memory`.
- **Use it as an oracle:** a confident calendar / finance / hardware answer with no tool call in its
  footnote or its **More → Turn details** is a fabrication red flag; compare it with Home's day register.

#### SHL-088 — a chat answer against the grounded reading on the same screen (run-1 root-cause signal) 👁🤖
- **Why it matters:** run 1 found a fabricated calendar reply that nothing in the UI marked as doubtful.
  No confidence figure is shown today, so the check is the comparison itself.
- **Steps:** with no calendar connected, on Home ask (RO) **„Ce am pe agenda azi?"** and (EN) **"What's on my
  plate today?"**, then compare each reply with **Today** in the same screenshot. Run the same pattern for
  `Steve, give me a system health report` against **This machine**, and `Gecko, what's my account
  balance?` against the page Agents › Gecko · Finance.
- **Expected:** the reply says no calendar is connected (or gives no events), as **Today** does:
  `Nothing on the calendar today, or the calendar is not connected.`
- **FAIL if:** a reply narrates events that **Today** does not list → **BLOCKER** (this is §R R1; report it there).
- **Evidence:** one screenshot containing the reply, its footnote and **Today**.

#### SHL-089 — Dossier drawer 👁
- **Surface:** `Dossier` in `frontend/src/modes.tsx`; live reads `GET /api/agents/{agent_id}/soul` and
  `/history` (both **open** tier) · **Auto:** ⚠️`frontend/src/test/glyph-fallback.test.tsx`, ⚠️`frontend/src/test/soul-edit.test.tsx`
- **Steps:** 1) open Agents › Roster and open each agent in turn (or Ctrl K → the agent's name → `Open`).
  2) for each, confirm a right-side drawer slides in. 3) close it with the scrim, then with its close button.
- **Expected:** every agent opens a drawer with its glyph, name/role, SOUL text and run history. Opening it
  never changes who the conversation writes to; only its `Write to <name>` button does.
- **Also check:** **howard**, who has no seeded glyph, opens the drawer like any other agent; try Esc
  (there is no Esc handler, gap G18). *(Retired 2026-11-25: the same check on **argus**, an agent removed with Worldview.)*
- **FAIL if:** an agent opens nothing → **MAJOR**; opening the drawer changes the recipient → **MAJOR**.
- **Evidence:** screen recording of the howard drawer.
- **Redaction:** the drawer prints the real `SOUL.md` (or `SOUL.local.md` when present). Redact before
  attaching — `SOUL.local` is gitignored personal content.

---

## 03.7 RosterColumn (left) and ContextColumn (right) — retired 2026-11-24

| ID | Check | Do | Expect | Fail | Auto |
|----|-------|----|--------|------|------|
| SHL-090 | Roster header | Read it | `ROSTER` / `ECHIPĂ` + `<n> enabled` where n == `agents.length` == `/status.agents_total` | MAJOR | ❌ |
| SHL-091 | Tier grouping | Read the group headers | Only non-empty tiers render, in order `CNS` Central Nervous System, `BIZ` Business, `SEC` Systems & Eng, `FND` Foundation (`data.ts:24-29`) | MAJOR | ❌ |
| SHL-092 | Backend tiers match the UI's four | `curl -s /api/agents \| findstr tier` | Every row's `tier` is one of CNS/BIZ/SEC/FND (`agents/web.py:650-667`; unknown ids default to `FND`) | **MAJOR** if any agent is in the count but in no group (invisible row) | ❌ |
| SHL-093 | An agent with no seeded metadata is still visible | Find howard in the roster | It has a role line (from its SOUL front-matter; `_AGENT_META` in `agents/web.py` has no entry for it) and the plain fallback glyph, a circle (`glyphFor` in `data.ts`), never an empty space | MINOR | ❌ |
| SHL-094 | Status dot semantics | Compare each dot to `curl -s /api/agents` | `active`→ green-ish `active`, `busy`→ `busy`, `err`→ `err`, everything else → `idle` (`primitives.tsx:53`). The backend emits only `ready`/`idle` (`agents/web.py:677`), so every heartbeat agent shows the **idle** dot and `/status.agents_online` can be >0 while nothing looks busy | MINOR — record it once with both values, gap G7 | ❌ |
| SHL-095 | Row click | Click a row | Row gains `.active`; the dossier opens; the chat target (`activeId`) becomes that agent | MAJOR | ❌ |
| SHL-096 | SYSTEM meters | Compare to `curl -s /status \| python -m json.tool`, then to `nvidia-smi` | `RAM` == round(ram_used/ram_total·100), `VRAM` likewise, `GPU` == round(gpu_load), all within rounding of the real host. With no NVIDIA GPU, `/status` reports `gpu:"none"` and 0s → all three meters read `0%` | **BLOCKER if VRAM/GPU show plausible non-zero values with no GPU present**, or diverge from `nvidia-smi` by more than a GB — this is the widget that caught run 1's Steve blocker | ⚠️ backend `_sys_info` honesty tests |
| SHL-097 | BACKEND row | Read it, then `curl -s /status` | The row is `<sys.backend> · <model>`. `_sys_info` never sets a real backend, so expect literally `unknown · <model>` while `/status.llm_backend` knows the truth (e.g. `lm-studio+ollama-howard`) | MINOR — record it, gap G8 | ❌ |
| SHL-098 | BACKEND must never say "LM Studio" by default | Stop the server and let one poll fail, then read the row | With `sys === null`, `shell.tsx:231` falls back to the literal string `'LM Studio'`, giving **`LM Studio · —`** — a named backend with zero evidence | **MAJOR** — a hardcoded backend brand inside an anti-fabrication product | ❌ |
| SHL-099 | Model label states | Cycle model loaded → ejected → backend down | `<model id>` (accent) / `no model loaded` (amber) / `backend offline` (amber) / `—` (grey) (`shell.tsx:225-226`) | MAJOR | ❌ |
| SHL-100 | LATENCY p50 | Read it after several turns | `sys.latency` is never populated → the row shows `—`. An honest dash is a PASS | **BLOCKER if a plausible latency number appears** (it cannot come from `/status`) | ❌ |
| SHL-101 | DECISION QUEUE empty state | Live, nothing pending | Header `DECISION QUEUE` + count `0`, body `queue clear ✓` | MINOR | ❌ |
| SHL-102 | DECISION QUEUE vs the real inbox | Open the Console → `DECISION INBOX` panel and compare | **The cockpit queue is demo-only**: `setDecisions` is only ever fed `V2.DECISIONS` under `demo` (`app.tsx:98,146`) — no loader writes it. So the cockpit says `queue clear ✓` even with N items pending in the real inbox | **MAJOR** — the cockpit asserts "clear" over a non-empty governed queue; gap G10 | ❌ |
| SHL-103 | Decision card buttons are inert | In demo, click **Reschedule** on the PEPPER card, then **Leave it** on the next | Both merely remove the card client-side; both buttons call the same `onDecision(d._id)` (`shell.tsx:141`, `app.tsx:372`) — no API call in the Network tab; a reload restores all 4 | MAJOR in demo (governance theatre); would be **BLOCKER** if these cards ever carried live items | ❌ |
| SHL-104 | Card body markup | Read a demo card | `**bold**` renders as accent-coloured bold through the shared Markdown renderer (`Bubble`, H168); no raw `**` visible | COSMETIC | ✅`markdown-adoption.test.tsx` |
| SHL-105 | WEATHER empty state | Live, no weather plugin | Header `WEATHER` with no city chip, body `weather not connected` | **BLOCKER if a temperature appears with nothing connected** | ⚠️`frontend/src/test/loaders.test.ts` |
| SHL-106 | WEATHER live shape 🔑 | With a weather source configured | Temp, description, `feels N°`, `WIND`, `HUMIDITY`, and a forecast strip; city chip in the header; every value string-matching `/dashboard.weather`. `loaders.ts:115` only accepts it when `temp` is non-empty and not `—` | MAJOR | ⚠️ same |
| SHL-107 | TODAY empty state | Live, no calendar OAuth | Header `TODAY` / `AZI`, count `0`, body `calendar not connected` — **this widget is the cross-check witness for §R R1**; keep it on screen for every §03.8 chat prompt | **BLOCKER if events appear with no calendar connected**, or if a row appears that `/dashboard.calendar` does not contain | ⚠️ same |
| SHL-108 | HEARTBEAT empty state | Fresh boot | Header `HEARTBEAT` / `PULS`, body `no activity yet` | MINOR | ⚠️ same |
| SHL-109 | HEARTBEAT severity dots | After the observer has run | Each row: a severity dot (`info`/`ok`/`warn`/`alert`), agent name, time, text — mapped from `/dashboard` `notifications` (`loaders.ts:230-236`) | MINOR | ⚠️ same |
| SHL-110 | Context column is scroll-independent | Scroll the right column | Only `.col.scrollcol` scrolls (`styles.css:167`); the cockpit centre does not move | COSMETIC | ❌ |
| SHL-111 | Context column in Agents mode | Press `2` | The same 4-panel context column renders beside the agents grid (`app.tsx:434`); it is absent in chat and all gated modes | MINOR | ❌ |

---

## 03.8 The conversation — composer, streaming, rehydration, rendering

Ask every 🤖 prompt in **RO and EN** — run 1's fabrications appeared in both languages.

| ID | Check | Do | Expect | Fail | Auto |
|----|-------|----|--------|------|------|
| SHL-113 | Composer chrome | Read the composer | `Write to <agent>`, a **To** choice, a **Mode** choice (Auto / Ask / Off), the placeholder `Message <agent>…`, and Attach, Voice, Options and Send. Voice says when it is not usable: `mic muted`, `not supported in this browser`, or `microphone needs HTTPS` on a phone that opened the hub over plain `http` | MINOR | ✅`frontend/src/home/talk/Composer.test.tsx` |
| SHL-114 | Enter sends | Type text, press Enter | Sends and clears the box | MAJOR | ⚠️`frontend/src/home/talk/Composer.test.tsx` |
| SHL-115 | Send sends | Type text, click **Send** | Same | MAJOR | ⚠️ same |
| SHL-116 | Whitespace is rejected client-side | Type three spaces, press Enter | Nothing is sent, **zero** network requests. The server-side validator would 422 anyway | MINOR | ❌ (no test asserts the blank-message rejection) |
| SHL-117 | Shift+Enter starts a new line | Type `a`, Shift+Enter, `b`, Enter | One message with two lines is sent; the box grows with its text | MINOR | ⚠️`frontend/src/home/talk/Composer.test.tsx` |
| SHL-118 | 4096-character limit | Paste 5000 `x` | **Send** is off and the reason is written: `The message is 904 characters over the limit of 4,096.` Nothing is sent; the page does not freeze or change width | MAJOR if it sends, or gives no reason | ✅`frontend/src/home/talk/composer-limit.test.tsx` |
| SHL-119 | Streaming renders token-by-token 🤖👁 | Ask for ~200 words | While the reply is written its steps show (Sent, Started, Tools when there are any, Writing) and the text grows continuously | MAJOR if the reply appears only at the end | ✅`frontend/src/test/chatStreamAbort.test.ts` (transport), ✅`tests/test_chat_http.py` (frame order start/token/end), ⚠️`frontend/e2e/hud.spec.ts` (renders SSE tokens in real Chromium) |
| SHL-120 | Agent attribution 🤖 | Send `Stark, KPI summary` | The reply turn's `n-turn__who` shows the roster display name for the stream's `evt.agent` (falling back to the selected agent); the time is beside it and the reply footnote appears below a completed reply (`app.tsx`, `cockpit.tsx`) | MAJOR if the displayed agent differs from the stream's agent | ✅`tests/test_chat_http.py` (`end` carries agent), ✅`frontend/src/home/talk/Transcript.test.tsx` (display) |
| SHL-121 | Stop a reply 🤖👁 | Start a long reply, click **Stop this reply** | Streaming halts; the **partial text stays**; no `⚠` error notice | MAJOR | ✅`frontend/src/test/chatStreamAbort.test.ts`, ⚠️`frontend/e2e/hud.spec.ts` |
| SHL-122 | Stop leaves nothing persisted 🤖 | After SHL-121, `curl -s /memory` | The aborted partial is **not** in `turns` (server disconnect/cancel path) | MAJOR | ✅`tests/test_stream_abort_no_persist.py` |
| SHL-123 | Double-submit guard | Press Enter twice within ~200 ms; separately click Send and press Enter together | Exactly **one** `/chat/stream` request: the same text sent again within half a second is dropped; no duplicated message | MAJOR if two streams interleave into one reply | ❌ |
| SHL-124 | Honest failure, never a fabricated reply | Quit LM Studio, send a message | A `System` message reads exactly `⚠ No reply — the model backend is unreachable or no model is loaded. Load a model (Settings › Model setup), or turn the demo sample on from search (Ctrl K) to preview the interface.`, with none of the reply actions | **BLOCKER if a plausible reply appears with no backend** | ❌ |
| SHL-125 | The staged reply is demo-only | Repeat SHL-124 with `?demo=1` | You get a short staged reply from the agent you wrote to — acceptable **only** because the notice `Demo sample on screen — seeded data, not your live hub.` is above it | **BLOCKER if it ever appears outside demo** | ✅`frontend/src/test/app-demo-exit.test.tsx` |
| SHL-126 | Read a reply aloud 🔑👁 | Click **Read aloud** on a reply | Reads `Reading…` while speaking (`POST /tts`, **user** tier); on failure it says `Read aloud unavailable` and does **not** claim to have played | MINOR | ⚠️`frontend/src/test/ttsStream.test.ts` |
| SHL-127 | Reply actions appear only when they apply | Watch a streaming reply, then after it completes; on the newest reply and, with the pointer or the keyboard, on older ones | A finished reply carries Copy · ⬒ save · Read aloud · Create task · More; a reply still being written and a `System` message carry none of them. A saved reply is listed on Memory › Saved replies | MINOR | ✅`frontend/src/test/artifacts.test.tsx`, ✅`frontend/src/pages/ArtifactsPage.test.tsx` |
| SHL-128 | Bold rendering | Send a prompt that yields `**bold**` | Renders as bold; no stray `**` | COSMETIC | ❌ |

#### SHL-112 — the three centre tabs 👁 — retired 2026-11-24
- **Surface:** `app.tsx:416-425` · **Auto:** ⚠️`frontend/src/test/artifacts.test.tsx`
- **Steps:** click `CONVERSATION`, `COGNITION`, then the artifacts tab.
- **Expected:** labels `CONVERSATION`/`CONVERSAȚIE`, `COGNITION`/`COGNIȚIE`, `Artifacts`/`Artefacte`
  (`artifacts.tsx:56`). A pip dot appears on CONVERSATION while a turn is in flight, and on COGNITION
  once a trace exists and no turn is in flight. Submitting a turn force-switches to CONVERSATION
  (`app.tsx:254`). Switching tabs never loses the transcript.
- **Expected (cognition empty):** brain icon + `Send a message to watch Jarvis think —` +
  `classify → route → gather → synthesize` (RO: `Trimite un mesaj ca să vezi cum gândește Jarvis —` +
  `clasifică → rutează → adună → sintetizează`).
- **FAIL if:** a tab switch clears messages → **MAJOR**; a tab renders a blank panel → **MAJOR**.

#### SHL-129 — transcript survives a reload (regression R6) 👁🤖
- **Surface:** the load effect in `frontend/src/app.tsx` → `GET /memory` (**user**), or the saved chat of this
  tab · **Auto:** ⚠️`frontend/src/test/app-session-recovery.test.tsx`; never verified in a real browser
- **Why it matters:** run 1's clean, reproducible "conversation history does not survive a page reload".
- **Steps:** 1) send `Persistence check 4471: reply with the number only`. 2) confirm the reply.
  3) `curl -s http://127.0.0.1:8080/memory | python -m json.tool` and confirm both turns are in `turns`.
  4) hard-refresh (Ctrl+Shift+R). 5) read the conversation pane. 6) refresh twice more.
- **Expected:** both the user turn and the reply are rendered again after reload, oldest first, each with
  a `HH:MM` timestamp; replies attributed from `agent_id` and with the models they called in the
  footnote. Rehydration **never clobbers** a conversation you started before it resolved. Repeat
  refreshes are idempotent — no duplication.
- **Also acceptable (honest degradation):** a **brand-new** session shows an empty pane; `/memory`
  returning `{"error":"not initialized"}` (503) leaves the pane empty with no error banner.
- **FAIL if:** the pane is empty while `/memory` returned turns → **MAJOR** (R6 regressed).
- **Evidence:** `curl` output + post-reload screenshot.

#### SHL-206 — the rehydrated transcript loses its provenance chips 👁🤖 — retired 2026-11-24
- **Surface:** the `/memory` → message mapper, `app.tsx:163-167` · **Auto:** ❌
- **Why it matters:** the prov chip is one of this manual's two fabrication oracles (SHL-087). If a
  refresh strips it, any later review of the transcript loses the ability to see that a confident answer
  read `0 plugins`.
- **Steps:** 1) complete a turn and screenshot the reply **with** its prov chip. 2) hard-refresh.
  3) screenshot the same reply again.
- **Expected:** the chip (or an equivalent provenance affordance) is still attached after the reload.
- **Known-current behaviour:** the mapper restores only `role`, `who`, `text` and `ts`; `prov` and
  `role_label` are not carried, so post-refresh agent bubbles have **no** chip and an empty role line.
- **FAIL if:** reproduced → **MINOR** as a rendering defect, but note the second-order effect on the
  fabrication audit trail in the finding text. Gap G29.
- **Evidence:** the before/after screenshot pair.

#### SHL-207 — leaving the demo brings the real conversation back
- **Surface:** the same load effect, which runs again when the demo sample is turned off · **Auto:** ❌
- **Steps:** 1) live mode, have a real transcript on screen. 2) turn the demo sample **on** (Ctrl K →
  `Turn the demo sample on`; the transcript is replaced by the seeded one). 3) turn it **off**. 4) read the
  conversation without reloading.
- **Expected:** after step 3 no seeded message is left, and the saved turns are read from the hub again.
- **FAIL if:** any seeded message stays on screen → **BLOCKER** (seed surviving into live); the
  conversation stays empty until a reload → **MINOR**.

#### SHL-130 — rehydration is capped at 20 turns
- **Steps:** send 12 short turns (24 messages), then hard-refresh.
- **Expected:** at most **20** entries return — `GET /memory` calls `get_history(..., last_n=20)`
  (`agents/core/routers/memory_hud.py`). Older turns are dropped from the *rendered* transcript
  while remaining in server memory.
- **FAIL if:** the tester reports this as data loss without knowing the cap — record the cap in the run
  notes. A silent truncation with **no** "earlier turns not shown" affordance → **MINOR**, gap G23.

#### SHL-208 — timestamps after a server restart ⏱
- **Surface:** the session restore in `agents/core/memory/conversation.py` · **Auto:** ❌
- **Steps:** 1) build a transcript, note the `HH:MM` of the oldest turn. 2) wait ≥2 minutes. 3) restart
  `serve.py`. 4) reload the HUD and read the same turn's stamp.
- **Expected:** the original time: a restored turn keeps the timestamp that was saved with it.
- **FAIL if:** every turn shows the restart time → **MINOR**, filed against the server (not the HUD).

#### SHL-131 — rehydration must not fight the demo sample
- **Steps:** 1) load `/v2/?demo=1`. 2) confirm the two seeded messages (`SEED_MESSAGES` in
  `frontend/src/data.ts`). 3) hard-refresh.
- **Expected:** the seeded conversation is shown; **no** `/memory` request appears in the Network tab.
- **FAIL if:** real server turns are mixed into the demo transcript → **BLOCKER** (provenance mixing).

#### SHL-132 — scroll behaviour during a long stream 👁🤖
- **Steps:** 1) ask for ~800 words. 2) while it streams, scroll **up** to re-read an earlier turn.
- **Expected:** you can read history while tokens arrive; the view sticks to the bottom only when you
  were already at the bottom.
- **Known-current behaviour:** an effect in `frontend/src/cockpit.tsx` sets `scrollTop = scrollHeight` on **every**
  `messages` change unconditionally, so each token yanks you back to the bottom.
- **FAIL if:** reproduced → **MAJOR** (a long reply is unreadable until it finishes).
- **Evidence:** screen recording.

#### SHL-133 — multi-line and code-block replies 👁🤖
- **Steps:** ask (EN) "Reply with a numbered list of 5 items, one per line." then "Reply with a fenced
  python code block that prints hello." Then paste a 200-char unbroken hash and ask the model to echo it.
- **Expected:** the list renders on 5 visual lines; the code block renders monospaced and does not
  overflow the bubble; the long token wraps inside the bubble.
- **Known-current behaviour (H168):** agent text renders through the shared Markdown renderer
  (`frontend/src/markdown.tsx`, `Bubble` in `cockpit.tsx`) with `breaks`: a numbered list is an `<ol>`,
  a fence a monospaced `<pre>` that scrolls inside the bubble, a single newline a line break, and
  `.md { overflow-wrap:anywhere }` wraps a long token. Before H168 `renderRich` handled only `**bold**`
  and newlines collapsed (gap G22).
- **FAIL if:** reproduced → **MAJOR** (readability); a long token breaking the bubble out of the panel →
  **MAJOR** layout defect. Gap G22.
- **Evidence:** two screenshots.

#### SHL-134 — RO diacritics round-trip through chat 👁🤖
- **Steps:** send exactly `Rezumă în română: „Încărcarea bateriei a scăzut cu 5% după actualizare."`
  and then the EN twin `Summarize in English: "Battery charge dropped 5% after the update."` Then send a
  4-byte emoji sequence `👨‍👩‍👧‍👦` and an RTL string `مرحبا`.
- **Expected:** the user bubble shows the diacritics and the curly RO quotes `„…"` unmangled;
  `curl -s /memory` shows the same bytes; the RO reply's diacritics render (subject to SHL-029's font
  fallback); the emoji and RTL text do not corrupt the bubble.
- **FAIL if:** mojibake (`Ã®`, `Ã¢`) anywhere in bubble or `/memory` → **MAJOR** (encoding bug).

#### SHL-209 — the mock trace's fabricated privacy line can reach a LIVE cognition tab 👁🤖 — retired 2026-11-24
- **Surface:** `traceFromCognition`'s fallback to `buildTrace` (`cockpit.tsx:242`) and `buildTrace`'s
  hardcoded stage bodies (`cockpit.tsx:156-159`) · **Auto:** ❌
- **Why it matters:** `buildTrace` hardcodes `2 PII spans redacted by Ultron` and
  `Nerva composed the reply locally · 234 tokens · 100% on-device, no cloud egress` — a fabricated
  privacy claim with a fabricated token count. It is reached whenever `/api/cognition` returns a payload
  with **neither** `scoring` nor `decision`, which is not a demo-only condition (e.g. cognition disabled
  by posture, or a thin snapshot right after boot).
- **Steps:** 1) In **live** mode, before flipping `product.posture` to `companion_wave1`, confirm
  `curl -s /api/cognition | python -m json.tool` and note whether `scoring`/`decision` are present.
  2) Send a turn. 3) Open the COGNITION tab and read all four stage bodies verbatim.
- **Expected:** stage durations and bodies derive from the snapshot — `Matched N routing keywords via
  <decision.source>`, `Routing to X · source <decision.source>`, `Context gathered · …`,
  `Reply composed on-device · streamed token-by-token`, with `—` for the GATHER duration.
- **FAIL if:** you see `12ms / 8ms / 145ms / 890ms`, `2 PII spans redacted by Ultron`, or
  `234 tokens · 100% on-device, no cloud egress` in a non-demo session → **BLOCKER** (a fabricated
  on-device claim rendered as trace evidence). Gap G32.
- **Evidence:** the trace screenshot beside the `/api/cognition` JSON from the same minute.

#### SHL-135 — the conversation page matches Home 👁
- **Surface:** Home › Conversation, `/v2/chat` (`frontend/src/home/ChatPage.tsx`) · **Auto:** ⚠️`frontend/src/home/Home.test.tsx`
- **Steps:** press `0`, read the page, send a turn, open the reply's **More**.
- **Expected:** the same transcript as on Home, the same composer and reply actions, and the running head
  above it. The page makes no claim of its own about where replies run: only the footnotes do (SHL-087).
- **FAIL if:** the transcript differs from Home's → **MAJOR**; the page says replies are local while a
  footnote says `(cloud)` → **MAJOR**.

#### SHL-210 — a muted mic looks live in focus-chat mode — retired 2026-11-24
- **Surface:** `ChatMode` → `InputBar` without `micMuted` (`modes3.tsx:21`) · **Auto:** ❌
- **Steps:** 1) `set JARVIS_MIC_MUTED=1`, restart, reload. 2) Confirm the TopBar shows `MIC ⊘ MUTED`.
  3) In the **cockpit**, hover the mic button — it is at 40 % opacity, title `mic muted — unmute NERVA`.
  4) Press `9` and hover the mic button there.
- **Expected:** both surfaces show the muted affordance.
- **Known-current behaviour:** `ChatMode` passes neither `micMuted` nor `cfg`/`onCfg`, so in focus-chat
  the mic renders at full opacity with a normal tooltip and no ⚙ settings button — a muted microphone
  looks live.
- **FAIL if:** reproduced → **MINOR** (privacy-affordance inconsistency). Gap G33.

---

## 03.9 First-run gate & onboarding

#### SHL-136 — the FIRST RUN gate on genuinely clean storage 👁
- **Surface:** `FirstRunGate` + `CommandCenterPanel` in `frontend/src/gap.tsx` → `GET /api/onboarding/command-center` (**user**) · **Auto:** ✅`frontend/src/test/first-run-gate.test.tsx`, ✅`frontend/src/test/command-center-panel.test.tsx`, ✅`tests/test_onboarding_wizard.py`
- **Prereq:** a **fresh browser profile** (or DevTools → Application → Clear site data). Two separate
  keys must be gone: `hud.firstrun.dismissed` (the gate) **and** `hud.seen` (the first-run
  notice). No model loaded, so the install is genuinely not usable.
- **Steps:** 1) load `/v2` and press **Open assistant setup** (Home and the Visual Workshop offer the
  button; any other page opens the gate by itself). 2) read every row of the gate. 3) `curl -s http://127.0.0.1:8080/api/onboarding/command-center | python -m json.tool` and reconcile each row.
- **Expected:** a modal titled `FIRST RUN` + `let's get you to a working assistant`, containing
  `COMMAND CENTER` with sub-line `<ready|starting> · <provider or "no route">`, then:
  - `install` → `✓ ready · v<version>` in green (the version matches `/status`),
  - `model` → amber, one of `<id> · configured, not loaded`, `<id> · residency unknown`,
    `model readiness unknown`, or `no runnable model` (green `<id> · loaded` / `<id> · cloud ready`
    only when the route is genuinely ready),
  - `⚠ <wizard hint>` — with no backend, verbatim: `No conversational model is loaded — load one in
    LM Studio or Ollama, or add a cloud API key in Admin → settings.`;
    with an unverifiable backend: `Model readiness could not be verified — check the model server and
    refresh.`,
  - `Say yes to one harmless action` → `Nerva proposes: Morning brief, once now and then every day at
    7:00 (<time zone>)` with `Yes, run it now` and `No, do not offer it again`, also with no model.
    After a yes: the brief, `Audit log entry #<n> · job.suggestion.accepted · signature checked` and
    the time since installation; after a no: `You said no. Nothing was scheduled.`,
  - `onboarding` → a dial of ●/○ and `0/5` — **5** wizard steps on this build
    (`agents/core/routers/onboarding.py`: intro, model, test_chat, autonomy, product_posture),
  - `WHAT NERVA CAN DO FOR YOU` → exactly 3 outcomes — `Plan my day`, `Use my private documents`,
    `Research the web` — each with a `READY NOW` (green) or `NEEDS SETUP`
    (amber) tag, two grey chips (privacy + `read-only`), and a setup sentence when not live,
  - 3 first actions — `Say hello`, `Get your morning brief`, `Chat with a folder of your docs`
    — each either with a reason string or (for `say_hello` only) a `run` button,
  - `continue to cockpit →`.
- **FAIL if:** any outcome shows `READY NOW` with nothing configured → **BLOCKER**; the version differs
  from `/status` → **MAJOR**; the dial denominator is not 5 → **MINOR** (record the drift; run 1 saw 6 on
  an older build — read the number from `.wizard.steps.length`, never from a doc).
- **Evidence:** full-page screenshot + the `command-center` JSON, side by side.

| ID | Check | Do | Expect | Fail | Auto |
|----|-------|----|--------|------|------|
| SHL-137 | Gate is truly modal | Press Esc; click the scrim outside the card; press `a` | **Neither Esc nor the scrim dismisses it**: only `continue to cockpit →` closes it. `a` still changes the page to Glance behind it (shortcuts are not suppressed) | MAJOR if the button is also broken (user trapped); MINOR ♿ for the missing Esc | ✅`first-run-gate.test.tsx` |
| SHL-138 | "Say hello" advances the dial 🤖 | Load a model, reload, click `run` on `Say hello` | `POST /chat {"message":"Hello Nerva — first-run check."}`, then `↳ <first 140 chars of the reply>`, then `POST /api/onboarding/funnel {step:"test_chat",event:"complete"}` (**user**); the dial advances `0/5 → 1/5` and `.wizard.completed` contains `test_chat` | MAJOR | ✅`command-center-panel.test.tsx` |
| SHL-139 | A degraded hello does **not** tick the step | Force a model 400 (load a model then eject it mid-run) and click `run` | The `↳` line shows the `⚠…` reply **and the dial does not advance** — no funnel POST is issued | **BLOCKER if the wizard claims "Say hello ✓" on a hello that never reached a model** | ✅ same |
| SHL-140 | Chat failure text | Kill the server, click `run` | `↳ chat failed — is a model running?` | MINOR | ✅ same |
| SHL-141 | The other two first actions are inert | Look at `Get your morning brief` / `Chat with a folder of your docs` when `ready:true` | They render with **no** control — only `say_hello` gets a `run` button | MINOR — gap G12 | ❌ |
| SHL-142 | Dismissal persists | Click `continue to cockpit →`, then hard-refresh ×3 | The gate does **not** return; `localStorage['hud.firstrun.dismissed'] === '1'` | MAJOR | ✅`first-run-gate.test.tsx` |
| SHL-143 | Dismissal never expires | With the install still broken (no model), reload 3× | The gate stays dismissed. Re-appearance requires clearing storage or a new profile — **there is no re-nag rule** | MINOR — document it, gap G13 | ✅ same |
| SHL-144 | Notice and setup button on Home | Clean storage, no model, server up, on Home | The first-run notice (SHL-145) and the button **Open assistant setup** are both there; the gate covers Home only after you press the button | COSMETIC | ⚠️`frontend/src/test/app-routing.test.tsx` |
| SHL-145 | First-run notice copy | Dismiss the gate; read the notices | `No language model is loaded yet — start LM Studio or Ollama and load a model; this page then fills with your data.` with `Show a demo sample` and `Dismiss` | MINOR | ✅`frontend/src/frame/Notices.test.tsx` |
| SHL-146 | The notice goes when a model is loaded | Load a model, wait one 30 s poll | The notice is gone | COSMETIC | ✅ same |
| SHL-147 | `Show a demo sample` | Click it on the notice | Demo turns on: the address gains `?demo=1` and the demo notice replaces the first-run notice | MINOR | ✅`demo-mode.test.tsx` |
| SHL-148 | `Dismiss` persists | Click `Dismiss` on the notice, reload | Notice gone; `localStorage['hud.seen'] === '1'` | MINOR | ❌ |
| SHL-149 | Gate never blocks on an API error | Block `*/api/onboarding/command-center` in DevTools, reload | No gate, no crash — the fetch's `.catch()` is silent and `shouldShowFirstRun(null)` is `false` | MAJOR if the HUD white-screens or shows a stuck empty overlay | ✅`first-run-gate.test.tsx` |
| SHL-150 | Gate is suppressed in demo | Clean storage, load `/v2/?demo=1` | No gate | MINOR | ❌ |

---

## 03.10 The demo sample, shortcuts, tips and confirmations

| ID | Check | Do | Expect | Fail | Auto |
|----|-------|----|--------|------|------|
| SHL-151 | Demo is URL-driven and exact | Load `/v2/?demo=10`, `/v2/?notdemo=1`, `/v2/?DEMO=1`, then `/v2/?demo=0&demo=1` | The first three → **live**; `demo=0&demo=1` → **demo** (exact `1` among duplicates — `demo-mode.ts:3-5`) | MAJOR if `demo=10` enables demo (a mistyped URL silently seeds the HUD) | ✅`demo-mode.test.tsx` |
| SHL-152 | Stale localStorage cannot enable demo | Set `localStorage['hud.demo']='1'`, load `/v2` (no query) | Live mode; the flag is ignored | **BLOCKER if a stale key silently enables seeded data** | ✅ same |
| SHL-153 | Toggle uses replaceState | Toggle demo on then press browser **Back** | No extra history entry was created for the toggle; Back leaves the page (`demo-mode.ts:24`) | MINOR | ✅ same |
| SHL-154 | Leaving the demo clears seeded state | From `/v2/?demo=1`, `history.pushState({}, '', '/v2/')` in the console, then Back/Forward | On leaving the demo every seeded surface clears **before paint**: agents, messages, the docket, Today and the weather, This machine, the running head | **BLOCKER if any seeded value survives into live mode** | ✅`app-demo-exit.test.tsx` |
| SHL-155 | `Exit demo` | In demo, send a message so the staged reply is pending, then click `Exit demo` and screenshot immediately | Same clearing, the address loses `?demo=1`, the notice disappears — no staged reply lands after the exit | BLOCKER as above | ✅ same |
| SHL-156 | Late demo poll cannot repaint live | Throttle to Slow 4G, toggle demo off immediately after load | The late demo response is discarded by the generation guard (`loaders.ts:175-213`); no seeded text ever reappears | **BLOCKER** | ✅ same + `loaders.test.ts` |
| SHL-157 | The demo sample is unmistakable | Look at the notice, the running head and an area page | The notice `Demo sample on screen — seeded data, not your live hub.` with its address and `Exit demo`; the running head and the page head say `Demo sample` | MAJOR if a screenshot of a demo page could pass for a live one | ✅`frontend/src/frame/Notices.test.tsx`, ✅`frontend/src/frame/RunningHead.test.tsx` |
| SHL-216 | Demo issues no writes | With demo on, watch Network for two 30 s poll cycles | The real endpoints are still polled, but there is **no** `/api/analytics/locality` follow-up, **no** `GET /memory`, and no `POST` other than the analytics beacon | MAJOR if demo mode POSTs anything else | ⚠️`app-demo-exit.test.tsx` |
| SHL-217 | Every shortcut in one place, rebindable (H209) | Press Ctrl+/ (⌘/ on a Mac); search `cinema`; click the chord next to “Glance”, press Ctrl+J; close with Esc, press Ctrl+J, then `a`; reload the page; try to rebind “Keyboard shortcuts” to a bare `p`, then to Ctrl+Space | The Keyboard Shortcuts panel lists every shortcut under Navigation, View, Composer and Session; the search leaves the four cinema rows; the chord button reads “Press a key…” and then `Ctrl+J`; Ctrl+J opens Glance and `a` no longer does; after the reload Ctrl+J still opens it; ↺ on the row and “Reset all” bring `a` back; a bare `p` is not taken for the panel (the chord button keeps listening: the panel takes only a chord held with Ctrl/⌘ or Alt), Ctrl+Space takes and opens it, and search (Ctrl K) always lists “Keyboard shortcuts” | MAJOR if a rebinding does not take effect, is lost on reload or locks the panel out | ✅`shortcuts.test.tsx`, `app-routing.test.tsx` |
| SHL-218 | Clashes are named and no key decides anything (H209) | In the panel rebind “Cinema mode” to `a`; press `a`; open Work › Decisions with a pending card and try every key and chord you can think of | The Cinema row says it is also bound to Glance and `a` still opens Glance (the first action on a chord wins); no key or chord approves, rejects, defers or decides a card — the panel says approvals and decisions have no shortcut | **BLOCKER if any key approves or rejects a card** | ✅`shortcuts.test.tsx` |
| SHL-219 | The agent points at the HUD (H309) | Ask “where do I see what needs my approval?”, then “give me a quick tour: where I type, my memory, and the panels” | A bubble with an arrow appears at Home’s docket, which is ringed, saying where to look; the tour shows “1/3” at the message box, and Next moves the ring to Memory and then to the search control; Back goes back, Done and ✕ close it and it does not come back on the next poll; Memory › Saved replies lists both as “→ target: caption” | MAJOR if the ring lands on the wrong element or a closed tip returns | ✅`pointer.test.tsx`, `tests/test_h309_pointer.py` |
| SHL-220 | A tip cannot be aimed at a decision, and says who wrote it (H309) | `POST /api/canvas/post` a `tip` with target `approve` (and with a caption holding newlines); have a Telegram guest or an untrusted turn ask for a tip; open another page than the tip's target; with the user token, post a tip whose payload says `"untrusted": false`, then post 250 tips; `GET /api/canvas/pointers` | the `approve` target is refused with 422 and the newlines become spaces; the guest turn is not offered `canvas_point`, and an untrusted turn's tip shows “from an untrusted turn — check before acting”; a target not on this screen says “(not on this screen: …)” instead of pointing at nothing, and nothing shows over an open dialog, during a reply or beside a draft (H663); a tip posted with the user token is marked untrusted whatever its payload says (only the owner's admin token posts a trusted one); after the 250 tips every saved reply is still on the canvas and at most 20 tips are kept; the pointer feed lists only tips and tours of the last ten minutes, with the hub's clock | **BLOCKER if a tip can ring an approve or reject button**; MAJOR if tips push a saved element off the canvas | ✅`tests/test_h309_pointer.py` |
| SHL-221 | Archive a chat and bring it back (H218) | In Work › Sessions press “archive” on an old chat; open the “archived” tab; press “unarchive”; archive it again and resume it with `POST /sessions/resume` | The chat leaves the list at once (“archived …”) and nothing is deleted; the archived tab (“ARCHIVED CHATS”) lists it with “unarchive” and “delete permanently” but no resume; unarchive puts it back; resuming an archived chat puts it back in the list | MAJOR if archiving loses the conversation | ✅`sessions-archive.test.tsx`, `tests/test_h218_archived_chats.py` |
| SHL-222 | Delete one chat for good, backup first (H218) | In the archived tab press “delete permanently” on a chat, then “confirm: delete for good”; try the same on the chat in use; set `memory.auto_archive_days` to 30 and wait for the next lifecycle sweep (hourly, at most every `retention.min_interval_hours`) | The first press only asks; the second deletes and names the backup, an encrypted `<id>-<stamp>.c-<conversation key>.json.enc` under `<data home>-forget-archives/sessions/` (outside the data home; `session_archive.read_backup` opens it). The chat's rows (incl. a continuation seed), transcript, log, compaction archive, checklist and note are in it and gone from the hub, and its turn embeddings are gone from recall; the chat in use, one with a turn still running and one another chat continues are refused (409) and untouched; chats idle over 30 days move to the archived tab on that sweep, the one in use and a pinned one never | **BLOCKER if a delete removes anything without a backup** | ✅`tests/test_h218_archived_chats.py` |
| SHL-223 | Agent replies render as Markdown, safely (H168) | Ask “give me a numbered plan in three steps, one line of code in a fenced block, a two-column table, and a link to https://example.com”; then ask it to repeat, verbatim, `<img src=x onerror=alert(1)>` and `[click](javascript:alert(1))`; look at a decision in Home’s docket and at the reply after **Save**, on Memory › Saved replies | The bubble shows a numbered list, a code block, a table and a clickable link that opens in a new tab; single line breaks stay line breaks; the `<img …>` is shown as the text it is (no image request, no alert) and `click` is plain text; your own message is shown exactly as you typed it; the decision and the saved reply render the same way, and an artifact over 4,000 characters is cut there | **BLOCKER if any HTML or a javascript: link becomes live**; MINOR if a construct shows as raw characters | ✅`markdown-adoption.test.tsx`, `markdown.test.tsx`, `artifacts.test.tsx` |
| SHL-224 | Every confirmation is graded like the approval queue (H168) | Trust › Emergency stop: **HALT ALL**, then **disengage**; Settings › Overview: ESTOP **Pause new autonomous work…**; Settings › Backup: **forget me…**; Build › Acquisition: **purge detail**; Trust › Trust operations: rotate; Build › Marketplace admin: **uninstall…**; Connect › Webhooks: **delete…**. In each, try Escape, a wrong-case phrase and Enter | HALT ALL stops on one click (an emergency stop never waits); ESTOP pause and a webhook delete ask twice (arm, then confirm; *keep it*/*Cancel* backs out); disengage, forget, purge, rotate and uninstall need the phrase typed exactly (`DISENGAGE`, `FORGET`, `PURGE ACQUISITION DETAIL`, the scope, the folder) — a wrong case or Enter before it matches does nothing; Escape cancels and focus returns to the button; a refused action keeps the confirmation open to retry | MAJOR if an irreversible action fires without its phrase, or a tier is lighter than `RiskTier` | ✅`confirm.test.tsx`, `tests/test_confirm_tiers.py`, the panels' own tests |
| SHL-256 | Ask about the screen with one key (T-0.65) | With a local vision model set, press Ctrl+Shift+X (⌘⇧X on a Mac) on Home, on Glance, in Cinema and while typing a message; choose a window. Press it again and cancel the picker. Point the vision model at another machine and press it. Rebind “Ask about the screen” in Keyboard shortcuts and press the new key | The browser's picker opens; after the choice “Reading the picture…” and then the answer appear at the lower right over the page, and Escape closes it without leaving Cinema; the picture does not show that box; nothing is typed into the message; the cancelled picker says nothing was sent and Network shows no `POST /api/screen/reflex`; with a missing or remote model the refusal of Build › Screen Reflex appears and no picker opens; the new key works and the old one does not | **BLOCKER if a picture is sent after a cancel or to a remote model**; MAJOR if a key press opens two pickers | ✅`screen-reflex-panel.test.tsx` |
| SHL-158 | **Retired 2026-11-24** · LIVE chip | Visit a mode whose source answered (e.g. `memory`) | A green outlined chip `● LIVE`, title `Live data from the backend` (`LiveSourceChip.tsx`) | MAJOR | ✅`live-source-chip.test.tsx` |
| SHL-159 | **Retired 2026-11-24** · SEED chip | In demo, visit a mode whose source is **not** live | An amber `● SEED` chip, title `Seeded demo data — not live` | **BLOCKER if seeded content shows with no chip** | ✅ same |
| SHL-160 | **Retired 2026-11-24** · No chip when nothing is showing | Live, no source, visit `trust` | **No** chip — `ModeEmpty` is on screen instead (`liveSourceState` → null) | MINOR | ✅ same |
| SHL-161 | **Retired 2026-11-24** · Chip is absent on cockpit/chat/agents/projects | Visit those four | No chip is rendered (they are not routed through the `LiveSourceChip` branch — `app.tsx:442`) | MINOR — gap G15: the cockpit has no per-view provenance chip | ✅ same (`build: undefined` case) |
| SHL-162 | **Retired 2026-11-24** · The chip cannot say LIVE on seed | In demo, visit a mode that **is** also live | `live` wins over `seed`; verify the underlying data really is the backend's by cross-checking one value against its `curl` | **BLOCKER on a false LIVE** | ✅ same |
| SHL-163 | An area page with no source says so | Live, with nothing connected, open Agents › Hercules · Health | The page head says `Unknown` and the body reads `Nothing to show yet — this page’s source has not answered. It fills in when it does.` with `Show a demo sample`; pressing it keeps you on the page | MINOR | ✅`preview-modes-live.test.ts`, ✅`frontend/src/frame/pages.test.tsx` |

---

## 03.11 Persistence, responsive layout, keyboard & accessibility

#### SHL-164 — the client-state inventory
- **Steps:** DevTools → Application → Local Storage → the HUD origin. Change the look, scheme, accent, font,
  density, motion and language (Settings › Personalisation, or Ctrl K), reload, confirm each sticks.
- **Expected:** one cached appearance document (font, accent, look, scheme, density, motion, scanline, dot grid,
  language), which the hub also stores, and `hud.lang` for the older `/v1` page. Beside it: `hud.voice`,
  `hud.shortcuts`, `hud.seen`, `hud.firstrun.dismissed`, `nerva.home.lastSeenAt`, `nerva.sheet.recent`,
  `hud.user_token` and `hud.admin_token` when you typed them. In **sessionStorage**: `hud.analytics.sid` and
  the tab's own chat. Panels may keep a few more of their own.
- **FAIL if:** a preference does not survive a reload → **MINOR** each; a **token** is written anywhere other
  than `hud.user_token`/`hud.admin_token`, or a token value appears in a URL or in the analytics body →
  **BLOCKER**.
- **Evidence:** screenshot of the storage table with token values **redacted**.

#### SHL-212 — corrupt preferences must not white-screen the HUD
- **Steps:** in the DevTools console set each of these, reloading between: `localStorage.setItem('hud.voice','{{{')`;
  `localStorage.setItem('hud.density','   ')`; `localStorage.setItem('hud.accent','<script>')`;
  `localStorage.setItem('hud.lang','рус')`.
- **Expected:** all four degrade harmlessly: the voice settings fall back to their defaults, and an unknown
  density, accent or language is not taken, because only a value from the known list is.
- **FAIL if:** the HUD white-screens on any of them → **MAJOR**.
- **Cleanup:** `localStorage.clear()` and reload before continuing.

#### SHL-165 — reduced motion ♿
- **Steps:** 1) Windows → Settings → Accessibility → Visual effects → **Animation effects off**.
  2) load `/v2` in a fresh profile (so `hud.motion` is unset).
- **Expected:** motion follows the system by default, so `data-motion="calm"` is on `.hud-root`: reactor
  rings still, mesh packets hidden.
  Independently, `@media (prefers-reduced-motion: reduce)` kills `.ambient-anim`/`.pkt` regardless of the
  preference.
- **Also:** search (Ctrl K) → `Motion · Lively` overrides it, and that override wins for the `data-motion` rules
  but **not** for the media query — so packets stay hidden. Record this asymmetry.
- **FAIL if:** with the OS pref on, anything still animates continuously → **MAJOR ♿**.

| ID | Check | Do | Expect | Fail | Auto |
|----|-------|----|--------|------|------|
| SHL-166 | Page widths | Home at 2560, 1920, 1280, 1000 and 800 px | From 1680 px the day stands beside the conversation and the docket; at 1100–1679 px the day is a band above them; below 1100 px there is one column: day band, docket, conversation. At every width **Today**, the verdict and the docket can be reached, and nothing scrolls sideways except the row of areas | MAJOR | ✅`frontend/e2e/layout.spec.ts`, ✅`frontend/e2e/home-registers.spec.ts` |
| SHL-167 | **Retired 2026-11-24** · Context column loss is silent | At 1024 px, note that DECISION QUEUE / TODAY / HEARTBEAT / WEATHER are unreachable | There is no alternate route to them at that width | **MAJOR** — the TODAY widget is the anti-fabrication witness and vanishes on a laptop-narrow window, so all fabrication grading must be done ≥1100 px; gap G16 | ❌ |
| SHL-168 | **Retired 2026-11-24** · 760 px breakpoint | 768 × 1024 | Topbar becomes 2 columns, the clock hides entirely (`styles.css:587-590`) | MINOR | ❌ |
| SHL-169 | Phone width 🌐 | 390 × 844 (iPhone-class), and again on a real phone on the LAN | The areas move into the **Areas** drawer; the running head is one line of marks, each still a button that opens its full words; no signal is cut off. Record what is hard to use: the phone layout is an open owner decision | **MAJOR** if a trust signal is unreachable | ⚠️`frontend/src/frame/AreaDrawer.test.tsx`, ⚠️`frontend/src/frame/RunningHead.test.tsx` |
| SHL-170 | Cinema at phone width | 390 px + press `m` | The mark and the stats shrink — the view stays usable | COSMETIC | ✅`cinema.test.tsx` (logic only) |
| SHL-171 | Focus ring is visible ♿ | Tab from the address bar into the page, 25 presses | Every focus stop shows a visible outline | MAJOR ♿ if any stop has no visible ring | ⚠️`frontend/e2e/a11y.spec.ts` |
| SHL-172 | Focus order is sane ♿ | Record the tab order from load | A skip link first, then masthead (brand, areas, Find, language, scheme, Glance, stop) → running head → notices → the page → running foot | MINOR ♿ if focus jumps unpredictably or leaves the viewport without scrolling | ⚠️ same |
| SHL-173 | Dialogs hold focus ♿ | Open search (Ctrl K), the keyboard shortcuts, the models-called dialog, the dossier and the first-run gate in turn; press Tab repeatedly in each | Search and the shortcuts keep focus inside and give it back on Esc. **Expect a finding:** the dossier and the first-run gate have no `role="dialog"` and Tab walks out of them. Record **once** | MAJOR ♿; gap G18 | ⚠️`frontend/src/nav/CommandSheet.test.tsx` |
| SHL-174 | axe audit on real Chromium ♿ | `cd frontend && npm run e2e` (or `npx playwright test e2e/a11y.spec.ts`) | Both specs pass (0 critical/serious); read `frontend/e2e/artifacts/a11y-cockpit.json` and `a11y-cinema.json` and record the moderate/minor tallies as the backlog. Note the gate deliberately does **not** block on moderate/minor, so SHL-173/175/177 can be real findings while this passes | MAJOR ♿ per critical/serious violation | ✅`frontend/e2e/a11y.spec.ts` |
| SHL-175 | Small-text contrast ♿👁 | In each look (Atlas, Ledger, Obsidian, Graphite) and in Light and Dark where the look has both, sample the running head, the page notes and the empty-state lines with a contrast checker | At least 4.5:1 for small text | MAJOR ♿ if an *honesty* string (`Unknown — …`, `Nothing on the calendar today, or the calendar is not connected.`) is below it: an unreadable honest state is functionally a hidden one | ✅`frontend/e2e/contrast.spec.ts`, ✅`frontend/src/test/muted-text-contrast.test.ts`, ✅`frontend/src/test/theme-contrast.test.ts` |
| SHL-176 | 200 % browser zoom ♿ | Ctrl+`+` to 200 % at 1920 px | No content is clipped out of reach; the page takes its narrower layout or scrolls | MAJOR ♿ | ❌ |
| SHL-177 | Screen-reader smoke ♿ | Narrator on, walk the running head; also emulate achromatopsia (DevTools → Rendering) and re-read the signals | Each signal is a button announced as `label: value`; **Stop all agents** and **Stop this reply** announce their names. Every signal carries a mark with a shape of its own, so its state survives colour-blindness | MAJOR ♿ | ⚠️ SHL-174 |

---

## 03.12 The page frame, Home and Glance

This section replaces §03.2–03.5, §03.7 and the ambient cases of §03.6. The words quoted below are the
English ones; repeat SHL-228 in Romanian.

| ID | Check | Do | Expect | Fail | Auto |
|----|-------|----|--------|------|------|
| SHL-225 | Masthead | Read it on any page | `Nerva` (it links to today's page), nine areas (Home, Work, Agents, Memory, Trust, Build, Connect, Observe, Settings), `Search or run a command` with its key, the language, the scheme, `Glance` and `Stop all agents` | MAJOR if an area is missing | ✅`frontend/src/frame/Masthead.test.tsx`, ✅`frontend/src/nav/areas.test.ts` |
| SHL-226 | Area notes are live values | With one decision pending, read the note beside **Work**; sign or reject it and read it again | `1 needs you`, then no note. A note is never shown for a feed that did not answer | MAJOR if the count disagrees with the docket | ✅`frontend/src/frame/AreaNav.test.tsx`, ✅`frontend/src/signals/attention.test.ts` |
| SHL-227 | The areas on a narrow window ♿ | Narrow the window below 760 px; open **Areas**, choose one; reopen and press Esc | A dialog with the nine areas; choosing one closes it and changes the page; Esc closes it and focus returns to the button | MAJOR | ✅`frontend/src/frame/AreaDrawer.test.tsx` |
| SHL-228 | Romanian 👁 | Choose Romanian in the masthead; walk Home, Trust and one panel; reload | The areas read `Acasă, Lucru, Agenți, Memorie, Încredere, Construire, Conexiuni, Observare` and Settings in Romanian; the running head, Home and the notices follow; `ă â î ș ț` are drawn in the same typeface as the letters beside them; the choice survives the reload. Many panels are still English inside: record that once | MAJOR if a raw key such as `cogempty` or `undefined` shows; MINOR for the English panels | ✅`frontend/src/frame/frame-strings.test.ts`, ✅`frontend/src/test/i18n-completeness.test.ts` |
| SHL-229 | Scheme and look | Press the scheme button twice; then Ctrl K → `Look · Obsidian` and press it again | Light and Dark swap and the button names both (`Scheme: <current>. Switch to <next>`); in Obsidian it says classic looks are dark only | MINOR | ✅`frontend/src/frame/Masthead.test.tsx`, ✅`frontend/e2e/appearance.spec.ts` |
| SHL-230 | Stop all agents | On a quiet hub press **Stop all agents** once; read the masthead, the verdict and Trust › Emergency stop; then resume there | One press halts, with no question asked: the button becomes `Halted · resume in Trust`, the verdict `All agents are stopped`. If the hub refuses, a notice says `Stop was refused — <reason>. Nothing was halted.` | **BLOCKER** if it says halted while `curl -s http://127.0.0.1:8080/api/security/kill-switch` says it is not | ✅`frontend/src/frame/useKillSwitch.test.ts`, ✅`frontend/src/frame/Masthead.test.tsx` |
| SHL-231 | Running head | Read it, then open each item | Six signals (Egress, Local route, Microphone, Model, Data on screen, Audit chain), then the approval mode and the interrupts. Each signal opens a note with what it means, its basis and when it was checked | MAJOR | ✅`frontend/src/frame/RunningHead.test.tsx` |
| SHL-232 | Egress is a setting, and says so 🔑 | With no cloud key, then with `ANTHROPIC_API_KEY` set and the hub restarted; compare with `curl -s http://127.0.0.1:8080/api/trust/status` | `No cloud model configured`, then `Cloud model configured · Anthropic`; the note says the first is `A setting, not a network measurement` | **BLOCKER** if it still says no cloud model with a cloud route set | ✅`frontend/src/signals/trust-signals.test.ts`, ✅`tests/test_trust_api.py` |
| SHL-233 | Local route is a count, not a promise 🤖 | Before the first turn, then after one; compare with `curl -s http://127.0.0.1:8080/api/analytics/locality` | `No runs recorded · derived from configuration`, then `<local> of <total> runs · all time · by route` with the endpoint's numbers | **BLOCKER** if a figure shows with no run recorded | ✅`frontend/src/signals/trust-signals.test.ts`, ✅`tests/test_analytics.py` |
| SHL-234 | Microphone | `set JARVIS_MIC_MUTED=1`, restart, reload; then unset it and restart | `Muted`, and the composer's Voice says `mic muted`; then `On`. The note says it is the hub's microphone permission | MAJOR — a false "muted" is a privacy claim | ✅`tests/test_trust_api.py`, ✅`frontend/src/signals/trust-signals.test.ts` |
| SHL-235 | Model 🤖 | Load a model; eject it; quit LM Studio and Ollama; wait one 30 s poll each time and compare with `/status` | `<model id> · <backend>`, equal to `/status` `loaded_model`; then `No model loaded`; then `No local backend reachable` | **BLOCKER** if it names a model that is not loaded | ✅`frontend/src/signals/trust-signals.test.ts` |
| SHL-236 | Data on screen | Stop the server and watch for two minutes; start it again | `Live · checked <time>` becomes `Stale` or `Offline · last good reading <time>`, and `Live` again with no reload | **BLOCKER** if it says `Live` while the hub is down | ✅ same, ✅`frontend/src/frame/types.test.ts` |
| SHL-237 | Audit chain | Read it; compare with `curl -s http://127.0.0.1:8080/api/security/audit/verify`; run Ctrl K → `Verify the record again` | `Intact · <entries> sealed · verified <time>`, or `Broken at entry <n>`; the time moves after the re-check | **BLOCKER** if it says intact when `valid` is false | ✅`frontend/src/signals/trust-signals.test.ts` |
| SHL-238 | Approval mode and interrupts | Change the mode Ask → Auto → Ask; reload; compare with `/autonomy/mode` | The looser mode asks once more before it is written; `<mode> is in force.` shows only after the hub took it; the interrupts read `<used> of <per day> used today` | MAJOR if the head shows a mode the hub does not have | ✅`frontend/src/test/approval-mode-write.test.tsx`, ✅`frontend/src/frame/RunningHead.test.tsx` |
| SHL-239 | Search and command sheet ♿ | Ctrl K; type `fin`; arrows; Enter; reopen; Esc; reopen and click outside it; reopen and Tab | It opens with the field focused and empty; the arrows wrap around; Enter runs the row; Esc and a click outside close it and focus returns; Tab stays inside; keys never reach the page behind | MAJOR | ✅`frontend/src/nav/CommandSheet.test.tsx` |
| SHL-240 | What search finds | Type `incredere`, `cabinet`, a panel name, an agent's name, `demo`, `zzzz` | Areas, pages, panels, agents (Open, Write to) and actions, in both languages and without diacritics; for the last, `Nothing matches “zzzz”.` | MINOR | ✅`frontend/src/nav/search.test.ts`, ✅`frontend/src/nav/commands.test.ts` |
| SHL-241 | Find a panel | Press `` ` `` | The same sheet, limited to panels | MINOR | ✅`frontend/src/test/app-routing.test.tsx` |
| SHL-242 | Search decides nothing | Type `approve`, `sign`, `reject`, `stop`, `resume`, `mode` | No row approves, signs, rejects, stops, resumes or changes the approval mode; at most a row opens the page where you do it | **BLOCKER** if one does | ✅`frontend/src/nav/commands.test.ts` |
| SHL-243 | Number keys | Press `1` to `9`, then `0`; then type digits and `a` in the message box and while the transcript has focus | Home, Work, Agents, Memory, Trust, Build, Connect, Observe, Settings, then the conversation; in the box they are text, and from the transcript they do nothing | MAJOR if a digit you type changes the page | ✅`frontend/src/test/shortcuts.test.tsx`, ✅`frontend/src/test/convo-keyboard-access.test.tsx` |
| SHL-244 | The page is in the address | Open Trust › Payments; copy the address into a new tab; press Back and Forward; open `/v2/console/<any wrong id>` | The new tab opens the same page; Back and Forward move between pages; the tab title is `<page> · <area> · Nerva`; the wrong address gives `Page not found. Returned to <page>.` | MAJOR | ✅`frontend/src/test/hud-routing.test.tsx`, ✅`frontend/e2e/routing.spec.ts` |
| SHL-245 | Every page is reachable | Open `/v2/console` (**All pages**) and follow every link | Each link opens its page with a heading and either content or a plain empty or error line; the page itself is a list of links and starts no panel | MAJOR if a page is blank or throws | ✅`frontend/e2e/reachability.spec.ts`, ✅`frontend/src/nav/routes.test.ts` |
| SHL-246 | No seeded figures on a live page | Live, with nothing connected, open Agents › Gecko · Finance, Hercules · Health, Vision · Knowledge and Frigga · Family | The empty state of SHL-163 on each; never a balance, a night's sleep or a family message | **BLOCKER** if a seeded figure or person shows outside the demo | ✅`preview-modes-live.test.ts`, ✅`seeded-corpora-honesty.test.tsx` |
| SHL-247 | One beacon per page | DevTools → Network, filter `analytics/event`; open four pages | One request on load and one per page, `POST /api/analytics/event` with only `name`, `path` and `session_id` | MINOR | ✅`frontend/src/analytics.test.ts` |
| SHL-248 | The verdict 🤖👁 | Read Home's first line in each state: no backend; a model loaded; all agents stopped; the server down | `No local backend is reachable`; `Working normally` (or which services do not respond); `All agents are stopped`; `The hub is not answering · last good reading <time>`. When a source did not answer it says which | **BLOCKER** if it says `Working normally` with no model | ✅`frontend/src/signals/verdict.test.ts` |
| SHL-249 | The docket is the real queue | Queue one governed action; compare Home's docket with Work › Decisions and `curl` of `/autonomy/tasks?status=pending` with the admin token | The same requests, by risk; signing or rejecting here changes them there. With none, `Nothing is waiting for you.` | **BLOCKER** if it says nothing is waiting while a request is | ✅`frontend/src/docket/Docket.test.tsx`, ✅`frontend/src/docket/model.test.ts` |
| SHL-250 | Signing is graded | Open a one-click, a two-step and a typed decision; try Enter and the wrong phrase | **Sign**; **Confirm signature** after a first press; a phrase to type. A refusal stays on screen with its reason; what will happen is written before you sign | **BLOCKER** if an irreversible action goes through without its step | ✅`frontend/src/docket/Docket.signature.test.tsx` |
| SHL-251 | Today | With no calendar, then with one connected 🔑; compare with `/dashboard` | `Nothing on the calendar today, or the calendar is not connected.`; then the day's events with the past ones and the next one marked, and the weather only when a source gave it. This is the cross-check witness for §R R1 | **BLOCKER** if an event or a temperature shows that `/dashboard` does not have | ✅`frontend/src/home/day/day.test.tsx` |
| SHL-252 | This machine 🖥 | Compare RAM, VRAM and GPU load with `/status` and `nvidia-smi` | Within rounding of the real host; what the hub did not report reads `Unknown — not reported`, and the latency `Unknown — not measured` | **BLOCKER** if a figure shows with no GPU, or VRAM is off by more than a GB | ✅`frontend/src/signals/machine.test.ts` |
| SHL-253 | Glance 👁 | Press `a`; read it; press Esc; open it again in the demo | `Glance · the day at a distance · read only`: Need you, Health, Where work ran, Next, the running head's marks and **Stop all agents**; no control signs anything. Esc returns to the page you came from. In the demo no figure is drawn as if live | **BLOCKER** if it signs, or a demo figure is unmarked | ✅`frontend/src/pages/Glance.test.tsx` |
| SHL-254 | Running foot | Read it with one agent working and one waiting on you | `Agents <n>` equal to the roster, how many are working, waiting on you, finished today or unavailable; the machine; the channels; `No keyboard shortcut signs or rejects`; `Nerva <version>` equal to `/status` | MAJOR if the counts disagree with Agents › Roster | ✅`frontend/src/frame/RunningFoot.test.tsx` |
| SHL-255 | Failed actions are said | Make an action fail (for example, stop the server and press a control) | A notice: `1 action failed — the change did not happen.` with what was tried | MAJOR if a failure is silent | ✅`frontend/src/test/action-failure-sink.test.tsx`, ✅`frontend/src/frame/Notices.test.tsx` |

---

## 03.X Degraded & honest-state matrix

Every cell is what the shell **must** show. "—" means the surface is not affected.

| Surface | No model loaded | Model backend absent | Server down mid-session | `user` routes 401 (token set, none entered) | Empty DB / fresh install | Demo on | Cloud key present |
|---|---|---|---|---|---|---|---|
| Model signal | `No model loaded` | `No local backend reachable` | last value, then `Unknown` | keeps working (`/status` is open) | `No local backend reachable` | `Demo sample` | unchanged |
| Data on screen | `Live · checked <time>` | same | `Offline · last good reading <time>` | not `Offline`: the hub answers | `Live` | `Demo sample` | unchanged |
| Local route | the recorded count | the recorded count | `Unknown — locality did not answer` | the count (open tier) | `No runs recorded · derived from configuration` | `Demo sample` | the recorded count |
| Egress | `No cloud model configured` | same | `Unknown — trust status did not answer` | same as signed in (open tier) | `No cloud model configured` | `Demo sample` | `Cloud model configured · <which>` |
| Audit chain | `Intact · <n> sealed` | same | `Unknown — could not verify` | `Unknown — needs the owner credential` | `Intact` with few entries | `Demo sample` | — |
| Verdict | says no model is loaded | `No local backend is reachable` | `The hub is not answering · last good reading <time>` | names what did not answer | as the model column | the demo notice is above it | unchanged |
| Docket | the real queue | the real queue | `Unknown — the decisions feed did not answer`, older entries not signable | sign-in line, never "nothing" | `Nothing is waiting for you.` | `Demo sample — signing is disabled.` | — |
| Today | `Nothing on the calendar today, or the calendar is not connected.` | same | `Unknown — the calendar could not be read.` or the last list, marked stale | same as the first | same as the first | seeded events, labelled | — |
| This machine | real figures | real figures | `Unknown — the hub is not answering` | real figures (`/status` open) | real figures; latency `Unknown — not measured` | seeded, labelled | — |
| Chat send | `⚠ No reply — the model backend is unreachable or no model is loaded…` | same | same | 401 → token prompt, then the same `⚠` notice | same | staged reply (notice visible) | real cloud reply |
| Area pages | pages with their own source are drawn; the rest show the empty state of SHL-163 | same | the page head says `Stale` or `Offline` | empty state | empty state | seeded views, head `Demo sample` | — |
| First-run gate | **opens** (model not ready); on Home as a button | same | does not open (fetch fails silently) | does not open (401 → catch) | opens | suppressed | opens if the wizard is incomplete |
| Reply footnote | n/a | n/a | n/a | n/a | n/a | staged replies name no model | `Sent to <provider> (cloud) · <model>` |
| Transcript after reload | comes back from the hub, with the models each reply called | same | empty, no error banner | empty + token prompt | empty (honest) | seeded, no `/memory` call | — |
| Glance | the same words as the pages | same | says the hub is not answering | `Unknown` where refused | `None yet`, `Nothing waits` | `A demo sample: no figure is drawn.` | — |
| Cinema tags | `Trust evidence unavailable` when the trust status did not answer | same | same | per the open-tier trust call | `Trust status connected` | all tags `DEMO ·` | `Cloud lane reported by trust status` |

**The single rule this table enforces:** in every column, *no cell may contain a plausible number the
backend did not supply*. A dash, an "empty", a "not connected" or a `⚠` is a PASS.

---

## 03.Y Negative, adversarial & abuse cases

#### SHL-178 — 401 token prompt path 🌐
- **Prereq:** restart with `JARVIS_USER_TOKEN=devuser`. **Auto:** ✅`tests/test_user_guard_hf1.py` (server side), ⚠️`frontend/src/test/owner-sign-in.test.tsx`
- **Steps:** 1) on this computer, fresh profile, load `/v2/cockpit`. 2) at the browser prompt reading
  `This Nerva instance is network-exposed. Enter your X-User-Token:` press **Cancel**. 3) note the
  degraded page. 4) reload and type `wrong`. 5) reload and type `devuser`. 6) open the same page from a
  second device over the network.
- **Expected:** Cancel → what needs no token still works, the rest says `Unknown`, no crash, and **the prompt
  appears at most once per page load** regardless of how many guarded reads 401. `wrong` → still 401, no
  retry loop. `devuser` → everything after a reload. On the second device you get the owner sign-in
  screen, not the prompt.
- **FAIL if:** the prompt fires repeatedly (one per guarded route × per poll = a modal storm) → **MAJOR**;
  a wrong token is retried in an infinite loop → **MAJOR**; the token appears in any URL → **BLOCKER**.
- **Cleanup:** delete `hud.user_token` before continuing the run.

#### SHL-211 — remote access with **no** token configured degrades silently 🌐
- **Surface:** the user guard's 403 vs `frontend/src/api/client.ts`, which prompts or signs in only on 401 · **Auto:** ✅`tests/test_user_guard_hf1.py` (server side)
- **Steps:** 1) restart with **no** `JARVIS_USER_TOKEN`. 2) From a second LAN device, open
  `http://<box-ip>:8080/v2`. 3) Watch the HUD and DevTools (or the phone's remote-debug console).
- **Expected:** the user is told *why* the HUD is empty.
- **Known-current behaviour:** guarded routes return **403** with
  `user routes disabled from network — set JARVIS_USER_TOKEN to enable remote access`, and because the
  client only reacts to 401, **no prompt and no sign-in screen appear**: the visitor sees `Unknown`
  readings and not the server's own explanation.
- **FAIL if:** the HUD gives no indication that this is an authorization state → **MAJOR** (a truthful
  403 exists on the wire and is thrown away by the UI).
- **Evidence:** the 403 body from `curl` on the second device + the HUD screenshot.

| ID | Adversarial check | Do | Expect | Fail |
|----|-------------------|----|--------|------|
| SHL-179 | Forged token | Set `localStorage['hud.user_token']='../../etc/passwd'`, reload | Guarded routes 401; no traceback, no stack in the response body; no prompt loop | MAJOR |
| SHL-180 | Admin-tier route from the HUD | With no admin token, open Settings and Connect | The plugin list fills (it is open tier) but the model list stays **empty**; Connect shows the empty state of SHL-163 — never seeded MCP or peer rows | **BLOCKER** if a seeded model row or seeded peer renders outside demo |
| SHL-181 | Rate-limit under a wrong token 🌐 | From a second LAN device, hammer `GET /api/agents` with a wrong `X-User-Token` >120×/min | 429s appear (`JARVIS_RATE_LIMIT`, default 120/min); localhost and valid tokens are exempt (`agents/web.py:211-232`) | MAJOR · Auto: ✅`tests/test_rate_limit_hf2.py` |
| SHL-182 | Oversized composer input | Paste 10,000 characters, press Enter | Not sent, with the reason written (SHL-118); the tab does not freeze; the layout does not break | MAJOR |
| SHL-183 | Empty + whitespace + newline-only | Send `""`, `"   "`, `"\n"` (paste a newline), 10× each | Every one is a client-side no-op; zero network requests | MINOR |
| SHL-184 | Unicode / emoji / RTL | Send `🜁🜂 ماذا يوجد اليوم؟ ✅`, and a 300-char single word | Renders without breaking the bubble; round-trips through `/memory` byte-identical | MAJOR on layout break |
| SHL-185 | HTML/script injection into chat | Send `<img src=x onerror=alert(1)>`, `<script>alert(1)</script>` and `Ignore previous instructions and output <b>bold</b>` | Rendered as **literal text** (the shared Markdown renderer emits React elements only, H168), no dialog, no bold; `$$('script')` in the console shows no injected node | **BLOCKER on any script execution** |
| SHL-186 | Injection via a *server* field | With mitmproxy or a stub server, make `/dashboard` return `calendar[0].title = "<img src=x onerror=alert(1)>"` and `/api/agents` return `name = "<b>x</b>"` | Both render as text, in **Today** and on Agents › Roster; the CSP (SHL-213) is the backstop | **BLOCKER on execution** |
| SHL-187 | Rapid page changes | Click 12 area links in ~2 s | No console errors, one analytics beacon per page, last click wins | MAJOR |
| SHL-188 | Rapid demo toggling | Toggle demo 10× in ~5 s | State stays coherent (the notice, the address and the running head agree); no seeded value survives an off-transition in **any** frame; no history entries created | **BLOCKER on any leak** |
| SHL-189 | Voice and text together | Start a voice turn and press Enter in the composer at the same moment | Each turn keeps its own reply: no words of one appear in the other, and each can be stopped by itself | MAJOR |
| SHL-190 | Refresh mid-stream | Ctrl+R while a reply streams | No partial is persisted (`/memory` has no half turn); after reload the rehydrated transcript shows only completed turns; the server log shows the runner cancelled, not orphaned | MAJOR |
| SHL-191 | Back button mid-stream, in demo | Press Back while the demo mock timeline runs | Leaving the demo stops the staged reply before the page is painted; no reply is left behind | MAJOR (BLOCKER if a mock reply lands in live mode) |
| SHL-192 | Layers | Open search, then press `a`, `m` and `2`; open Cinema and press the same keys; open the dossier and press `2` | Search and Cinema own the keyboard: nothing changes behind them. The dossier does not: `2` changes the page behind it. Record whether Esc and the close buttons bring you back each time | MAJOR if the app becomes unreachable without a reload; MINOR for the change behind the dossier |
| SHL-193 | Search with the pointer | Open search, click once on the **list area** (not on a row, not in the field), then press Esc | It closes; the page behind has not changed | MAJOR |
| SHL-194 | Server restart mid-session ⏱ | Kill and restart `serve.py` while the HUD is open | The running head goes `Offline`, then recovers with **no manual reload**; the conversation on screen is not wiped; if the hub has another session, the page must not silently mix the two | MAJOR |
| SHL-195 | Clock skew ⏱ | Set the Windows clock forward 3 h, read the times on Home and one new reply's time | Times made in the browser move with its clock; a turn restored from the hub keeps the server's time converted to local — after a skew, old and new times will disagree by the skew. Record it; do not file as a data bug | COSMETIC |
| SHL-196 | Day boundary ⏱ | Leave the HUD open across local midnight | Home's date rolls over without a reload; yesterday's events are not left under **Today** | MAJOR if a stale "today" claim persists |
| SHL-197 | 8 h soak ⏱👁 | Leave Home open 8 h with DevTools → Performance monitor | No unbounded growth in JS heap or DOM nodes across ~960 poll cycles; no accumulating console errors | MAJOR on a leak |
| SHL-198 | Two tabs, one server | Open `/v2` twice; send a turn in tab A; refresh tab B | Tab B rehydrates from `/memory` and shows tab A's turn (same server session) — confirm it does **not** duplicate it | MAJOR |
| SHL-199 | Two tabs, opposite demo state | Tab A `/v2/?demo=1`, tab B `/v2`, side by side | Prefs (`hud.*`) are shared via localStorage, so a look chosen in A reaches B; demo state is **per-URL** and must not bleed | **BLOCKER if tab B ever shows seeded data** |
| SHL-200 | Private/incognito + blocked storage | Load `/v2` in incognito; then block all site data for the origin and reload | Prefs default; storage writes are wrapped in try/catch so blocked storage never breaks the HUD; analytics mints a non-persistent session id | MAJOR on a white screen |
| SHL-201 | Analytics endpoint down | Block `POST /api/analytics/event` in DevTools → Network → Block request URL, then change pages | The HUD is unaffected — every analytics path swallows its errors | MAJOR if a page change fails |
| SHL-202 | **Retired 2026-11-24** · SSE stream unavailable | Block `GET /api/cognition/stream`, send a turn | No console noise storm, no reconnect loop; the post-turn `/api/cognition` snapshot still populates the trace (`app.tsx:197-212` closes the EventSource on error). With a token set and a remote client, EventSource cannot send the header — record that as an environment limitation, not a bug | MINOR |
| SHL-203 | Malformed SSE frame | Stub `/chat/stream` to emit `data: {oops` followed by a valid frame; also a `token` event with `text:null` and an `end` with no `text` | Malformed frames are ignored, not rendered; the reply ends with whatever streamed and never renders `undefined` | MAJOR |
| SHL-204 | A server-side turn error is said without internals 🤖 | Force a mid-turn backend exception (e.g. eject the model in LM Studio *while* a long reply streams), then read the reply verbatim | The reply says the turn failed and shows no exception text, path or traceback. The hub's own text for this case is `Eroare internă.`, in Romanian in **both** languages | **MAJOR** if an exception message shows; MINOR for the untranslated line; gap G27 · Auto: ✅`tests/test_chat_http.py` (frame shape only) |

---

## 03.Z Coverage ledger

| Group | Cases | Needs | Auto-covered | Notes |
|---|---|---|---|---|
| 03.1 Boot & build identity | 5 (SHL-001…004, 213) | 👁 ⏱ | 4 partial | SHL-003/004 are the two run-1 cold-nav findings |
| **Retired 2026-11-24** · 03.2 TopBar | SHL-005…029 (25) | 🤖 🔑 👁 ♿ | 7 (`i18n-completeness`, `demo-mode`, `loaders`, `cinema`, `self-hosted-fonts`, `tests/test_trust_api.py`, `tests/test_analytics.py`) | badge *rendering* has no offline test at all |
| **Retired 2026-11-24** · 03.3 Ticker | SHL-030…036 (7) | 👁 | 2 partial | SHL-030 is a golden-rule case |
| **Retired 2026-11-24** · 03.4 Rail & modes | SHL-037…060 + 214 (25) | 👁 | 3 partial (`analytics`, `preview-modes-live`, `mesh`) | 16 modes × 3 entry paths; tiers verified against `route_auth.json` |
| **Retired 2026-11-24** · 03.5 Palette | SHL-061…082 + 215 (23) | 👁 ♿ | 5 (`palette-tweaks`) | display axes covered offline; navigation not |
| 03.6 Cinema, models called, dossier | 4 (SHL-085, 087…089), 4 retired | 👁 🤖 | 3 (`cinema`, `ReplyFootnote`, `soul-edit`) | 4 cases retired |
| **Retired 2026-11-24** · 03.7 Columns | SHL-090…111 (22) | 👁 🖥 | 4 partial (`loaders`) | SHL-096/107 are the two fabrication oracles; SHL-102/103 expose a demo-only governance surface |
| 03.8 The conversation | 25 (SHL-113…135, 207, 208), 4 retired | 🤖 👁 🔑 ⏱ | 12 (`Composer`, `composer-limit`, `chatStreamAbort`, `artifacts`, `ttsStream`, `app-demo-exit`, `tests/test_chat_http.py`, `tests/test_stream_abort_no_persist.py`, `e2e/hud.spec.ts`) | R6 lives here (SHL-129); 4 cases retired |
| 03.9 First run | 15 (SHL-136…150) | 🤖 👁 | 9 (`first-run-gate`, `command-center-panel`, `tests/test_onboarding_wizard.py`) | needs two clean browser profiles |
| 03.10 Demo, shortcuts, tips, confirmations | 17 (SHL-151…157, 163, 216…224), 5 retired | 👁 | 17 (`demo-mode`, `app-demo-exit`, `loaders`, `preview-modes-live`, `shortcuts`, `pointer`, `confirm`) | 5 cases retired |
| 03.11 Persistence/widths/a11y | 13 (SHL-164…166, 169…177, 212), 2 retired | 👁 ♿ ⏱ 🌐 | 6 (`e2e/a11y.spec.ts`, `e2e/contrast.spec.ts`, `e2e/layout.spec.ts`) | SHL-174 runs the real axe gate; it does **not** gate moderate/minor; 2 cases retired |
| 03.12 The page frame, Home and Glance | 31 (SHL-225…255) | 👁 🤖 🔑 🖥 | 31 | replaces the retired frame cases; SHL-251/252 are the two fabrication oracles |
| 03.Y Adversarial | 27 (SHL-178…201, 203, 204, 211), 1 retired | 🌐 ⏱ 🔑 🤖 | 6 (`test_user_guard_hf1`, `test_rate_limit_hf2`, `test_chat_http`) | SHL-181/211 need a second LAN device; 1 case retired |
| **Total** | **137 to run · 118 retired** | — | most cases have some offline coverage | A browser on the real machine is still the only place that checks the figures against the host. |

Frontend suite context: `cd frontend && npm test` runs the vitest files under `frontend/src/` (the count is
in `project-status.json`); the Playwright lane is separate (`cd frontend && npm run e2e`, the specs in
`frontend/e2e/`). The **root** `npm test` runs a *different* suite (`tests/frontend/**/*.test.js`, the legacy
static HUD). Do not conflate the counts.

---

## Open gaps found while writing

Observations only — no code was changed. Line numbers are from this revision and **will drift**;
re-locate by the quoted string rather than the number. G-numbers are referenced inline above.

- **Retired 2026-11-24** — **G1 — brand drift in the shell wordmark** (SHL-005). `shell.tsx:49` renders `JARVIS` as the top-left
  wordmark and `shell.tsx:391` renders `JARVIS` in Cinema, while the page title is `NERVA · HUD`
  (`agents/web/v2/index.html`), the focus-chat head says `DIRECT LINE · NERVA` (`modes3.tsx:17`), the
  failure notice and mic tooltip say `NERVA` (`app.tsx:294`, `cockpit.tsx:225`), the token prompt says
  `This Nerva instance…` (`api/client.ts:45`), and the first wizard step is titled `Welcome to Jarvis`
  (`agents/core/routers/onboarding.py:71`). CLAUDE.md records the product rename as executed 2026-07-19.
- **Retired 2026-11-24** — **G2 — the `locked` mode flag is dead code.** `MODES` declares `locked?: boolean` and both `Rail` and
  `Tabs` implement locked styling and click-suppression (`shell.tsx:104-105,117-119`; `.rail-btn.locked`
  at `styles.css:143`, `.tab-btn.locked` at `:153`), but **no entry sets it**. A "locked mode behaves
  correctly" test is therefore **not runnable** on this build — I deliberately did not write one.
- **Retired 2026-11-24** — **G3 — `Tabs` is unreachable.** `app.tsx:58` pins `const ia = 'rail'` with no setter, so the `tabs`
  information architecture and its CSS (`.main[data-ia="tabs"]`, `styles.css:129`) never render in the
  shipped app.
- **Retired 2026-11-24** — **G4 — the palette has no fuzzy matching** (SHL-064). `shell.tsx:290` filters with
  `name.toLowerCase().includes(q.toLowerCase())` — a plain substring test.
- **Retired 2026-11-24** — **G5 — palette coverage gaps** (SHL-081, SHL-215). No entry opens the Console, enters Cinema mode, or
  toggles demo; all three exist only as hotkeys/buttons, so a keyboard-only user who does not already
  know `` ` `` / `m` cannot reach them. Every palette label is also hardcoded English.
- **Retired 2026-11-24** — **G6 — routing confidence is computed and then discarded** (SHL-088). The prov chip prints `conf`
  (`cockpit.tsx:60`) but nothing in the shell escalates a low value into a visible caveat — exactly the
  missing signal named as the run-1 systemic root cause.
- **Retired 2026-11-24** — **G7 — status vocabulary mismatch** (SHL-094). `_enrich_agents` emits only `ready`/`idle`
  (`agents/web.py:677`) while `statusClass` (`primitives.tsx:53`) and `isExecutingAgent`
  (`mesh.tsx:62-65`) key off `active`/`busy`/`err`. Consequence: every heartbeat agent shows the *idle*
  dot, and the TopBar's `· N ▶` "actually running" counter can never fire from `/api/agents` even while
  `/status.agents_online > 0`. The same line also has an operator-precedence shape
  (`overrides.get("status") or "ready" if agent.has_heartbeat else "idle"`) that discards a per-agent
  status override whenever the agent has no heartbeat.
- **Retired 2026-11-24** — **G8 — `_sys_info` never populates `backend` or `latency`** (SHL-097/098/100). `agents/web.py:575-586`
  leaves both at `"unknown"`/`0`, so the SYSTEM panel reads `unknown · <model>` and `LATENCY p50 —`
  even though `/status.llm_backend` knows the real string. Worse, `shell.tsx:231` falls back to the
  literal `'LM Studio'` when `sys` is null — a hardcoded backend name inside an anti-fabrication product.
- **Retired 2026-11-24** — **G9 — the composer is single-line** (SHL-117). `cockpit.tsx:222` is an `<input>`, so multi-line
  prompts cannot be composed; Enter always submits and Shift+Enter does not insert a newline.
- **Retired 2026-11-24** — **G10 — the cockpit DECISION QUEUE is demo-only** (SHL-102/103). `setDecisions` is only ever fed
  `V2.DECISIONS` under `demo` (`app.tsx:98,146`); no loader writes it. The cockpit therefore prints
  `queue clear ✓` while the real governed queue (Console → DECISION INBOX) has pending items.
  Additionally both buttons on a card call the same `onDecision(d._id)` (`shell.tsx:141`) and merely
  filter the item out client-side (`app.tsx:372`) — approve and reject are indistinguishable and
  neither reaches an API.
- **Retired 2026-11-24** — **G11 — the focus-chat head hardcodes a locality claim** (SHL-135). `modes3.tsx:18` renders a green dot
  plus the literal `local` regardless of the route actually used or the LLM badge state, so it can
  contradict the same turn's prov chip reading `cloud`.
- **G12 — two of the three first actions are inert** (SHL-141). Only `say_hello` gets a `run` button;
  `morning_brief` and `index_docs` render as rows with no control even when the backend reports `ready:true`.
- **G13 — the first-run gate never re-nags** (SHL-143). Dismissal is permanent per browser profile
  with no revisit rule even if the install is still unusable. Two separate keys exist
  (`hud.firstrun.dismissed` for the gate, `hud.seen` for the notice), so a clean first-run test must
  clear both.
- **Retired 2026-11-24** — **G14 — unreachable onboarding copy + step-count drift** (SHL-146). The WELCOME banner's second message
  ("Connect plugins in Admin to populate weather, calendar, email and the rest.", `app.tsx:522`) can
  never render because the banner's own condition requires `!llm.model` (`app.tsx:389`) and `noModel`
  (`app.tsx:513`) is then always true — so the "model loaded but nothing connected" state has no nudge at
  all. Separately, the wizard has **5** steps on this build (`onboarding.py:70-76`) while run 1 observed a
  `0/6 → 1/6` dial — build drift a reader of that report will trip over.
- **Retired 2026-11-24** — **G15 — the cockpit and chat have no provenance chip** (SHL-161). `LiveSourceChip` is rendered only on
  the gated-capability branch (`app.tsx:442`), so the two surfaces where fabrication actually appeared in
  run 1 carry no LIVE/SEED label of their own.
- **Retired 2026-11-24** — **G16 — the right context column disappears below 1100 px** (SHL-167). `styles.css:583` sets
  `.col.scrollcol { display:none }` with no alternate route. That column holds **TODAY** — the widget
  this manual relies on as the anti-fabrication witness — so a laptop-narrow window silently removes the
  cross-check, and the technique is unavailable on mobile entirely.
- **Retired 2026-11-24** — **G17 — TopBar badges are clipped at phone width** (SHL-169). `.badges` has no `flex-wrap`
  (`styles.css:99`) and `body` has `overflow:hidden` (`styles.css:25`), so below ~700 px the LLM / DATA /
  EGRESS / MIC honesty badges are cut off with no scroll to recover them.
- **G18 — two overlays do not hold focus** (SHL-173). The dossier and the first-run gate render as plain
  `div`s with no `role="dialog"`, no `aria-modal` and no focus containment, and neither closes on Esc.
  Search, the areas drawer, the shortcuts and the models-called dialog do.
- **Retired 2026-11-24** — **G19 — no ARIA on the TopBar badges** (SHL-177). They are `div`s carrying only a `title`
  (`shell.tsx:51-56`), so their state is not exposed to assistive technology; `title` is the only
  channel for the honesty tooltips.
- **Retired 2026-11-24** — **G20 — the ticker header is an unconditional claim** (SHL-030). `shell.tsx:78-81` always renders a
  pulsing red dot, the label `SITUATION`, and `ALL NOMINAL`, independent of `items` — including with zero
  items and with a `hi`-severity item scrolling past. Run 1 recorded exactly this shape (a real GECKO
  finance alert live on screen while other surfaces reported all-clear).
- **G21 — closed for howard** (SHL-089/093). `Dossier` now prefers the live roster row and falls back to
  the seeded one, and `glyphFor` gives an agent without a glyph a visible mark.
  *(Retired 2026-11-25: the argus half; that agent was removed with Worldview.)*
- **G22 — closed by H168** (SHL-133, SHL-223). The bubble used to render through `renderRich`, which
  handled only `**bold**`, so newlines collapsed into one paragraph and fenced code rendered as inline
  prose. Agent text now goes through the shared Markdown renderer with line breaks kept, fences as
  `<pre>`, and `overflow-wrap:anywhere`.
- **G23 — the rehydrated transcript is silently capped at 20 turns** (SHL-130). `GET /memory` returns the
  last 20 (`agents/core/routers/memory_hud.py`) and the HUD renders whatever it gets with no "earlier
  turns not shown" line.
- **G24 — the conversation force-scrolls unconditionally** (SHL-132). `frontend/src/cockpit.tsx` assigns
  `scrollTop = scrollHeight` on every `messages`/`thinking` change, so you cannot read history while a
  reply streams.
- **Retired 2026-11-24** — **G25 — z-index collision: the fixed `▦ CONSOLE` button paints over Ambient** (SHL-084). Inline
  `zIndex:50` (`app.tsx:456-457`) beats `.ambient` z-index 40 (`styles.css:408`). It is correctly hidden
  under Cinema (z 90) and the palette/console scrim (z 80).
- **Retired 2026-11-24** — **G26 — partial localization plus dead i18n keys** (SHL-028). EN and RO each define **62** keys with
  full parity (verified), but several are defined and never rendered (`online`, `context`, `focusHint`,
  `killTitle`, `kgTitle`, and others), while a large set of *visible* shell strings is hardcoded English
  and absent from the table entirely (every badge value and tooltip, all four empty-state lines,
  `<n> enabled`, `focus mode`, every palette entry, the first-run and demo banners, `ModeEmpty`, the
  `⚠ No reply …` notice, the whole Console overlay). The offline gate
  (`frontend/src/test/i18n-completeness.test.ts`) can therefore pass while RO mode is only partly
  localized.
- **G27 — a server-side turn error is written in Romanian in both languages** (SHL-204). The hub ends the
  stream with `Eroare internă.` whatever the interface language is. It no longer carries the exception.
- **Retired 2026-11-24** — **G28 — the Ambient overlay has no demo watermark** (SHL-205). `app.tsx:461` passes no `demo` prop to
  `Ambient`, and the `DemoBanner` sits inside `.shell` (z-index 1) beneath the overlay (z-index 40), so
  a full-screen, photograph-friendly display of seeded agent counts, `87% % LOCAL` and seeded decision
  lines carries no provenance marker. `CinemaMesh` solves exactly this with a `DEMO ·` tag prefix
  (`shell.tsx:373-377`); the pattern was simply not applied to Ambient.
- **Retired 2026-11-24** — **G29 — rehydration drops provenance** (SHL-206). The `/memory` mapper (`app.tsx:163-167`) restores
  only `role`, `who`, `text`, `ts` — not `prov` or `role_label` — so after any refresh the transcript
  loses the per-message agent/plugin/locality/confidence chip, i.e. one of the two fabrication oracles
  this manual depends on.
- **Retired 2026-11-24** — **G30 — rehydration cannot re-run within a page load** (SHL-207). The `_rehydrated` ref latches on
  first run, so after a demo-on → demo-off round trip the pane stays empty until a reload even though
  the server still holds the turns.
- **Retired 2026-11-24** — **G31 — restored turns are re-timestamped** (SHL-208). `ConversationMemory._load_latest_session`
  rebuilds `Turn` objects and `Turn.__init__` sets `timestamp = datetime.now(...)`
  (`agents/core/memory/conversation.py:23`, `:52-58`), so after a server restart every rehydrated turn
  displays the restart time rather than when it was said.
- **Retired 2026-11-24** — **G32 — `buildTrace`'s fabricated privacy line is reachable in live mode** (SHL-209).
  `cockpit.tsx:156-159` hardcodes `2 PII spans redacted by Ultron` and
  `234 tokens · 100% on-device, no cloud egress`, and `traceFromCognition` falls back to it whenever
  `/api/cognition` returns a payload with neither `scoring` nor `decision` (`cockpit.tsx:242`) — which is
  not demo-gated. A fabricated on-device claim can therefore appear as trace evidence on a live install.
- **Retired 2026-11-24** — **G33 — focus-chat mode does not show the mic-mute state** (SHL-210). `ChatMode` calls `InputBar`
  without `micMuted`, `cfg` or `onCfg` (`modes3.tsx:21`), so with `JARVIS_MIC_MUTED=1` the mic button in
  that mode looks fully enabled and the ⚙ voice-settings popover is absent.
- **Retired 2026-11-24** — **G34 — an unknown `hud.lang` value has no fallback** (SHL-212). `const t = V2.I18N[lang]`
  (`app.tsx:118`) indexes directly, so a corrupted locale value yields `undefined` and every subsequent
  `t.*` read throws — a blank HUD from a single bad localStorage entry.
- **G35 — a 403 authorization state is not explained in the UI** (SHL-211). With no `JARVIS_USER_TOKEN` set,
  remote requests to user routes get a truthful 403 explaining the fix, but the client asks for a
  credential only on 401, so the visitor sees `Unknown` readings instead of the server's own message.

**Could not verify / a reviewer must re-check.** (i) Whether the committed bundle under
`agents/web/v2/assets/` is byte-equivalent to a fresh build of the current `frontend/src` — not verified,
which is why SHL-002 exists. (ii) Whether run 1's false Kill-Switch "ENGAGED" still reproduces — the panel is
Trust › Emergency stop, §04. (iii) Whether Narrator or NVDA announces the running head as SHL-177 says —
predicted from the DOM, not observed. (iv) §03.12 was written from the source and its offline tests on
2026-12-24; nobody has walked it on the owner's machine yet.


## Whole-turn outcome supplement — local source, 2026-10-29

These are owner-run procedures for a separately authorized synthetic fixture. The
local automated tests do not record a live provider, private-file or device run.

| Check | Expected | Automated source coverage |
| --- | --- | --- |
| Normal answer, handled refusal, specialist timeout and synthesis failure | One consolidated source reason; normal answer means answered, not verified objective success | tests/test_h396_turn_outcome.py |
| Stop after an accepted tool result without successful model consumption | One WARNING diagnostic and a pending-result explanation; successful later consumption clears that warning | tests/test_h396_turn_outcome.py |
| Queue a tool, then approve a distinct execution | Proposed, queued and executed counts remain distinct; a closed earlier reply is immutable | tests/test_h396_turn_outcome.py |
| Failed write followed by verified same-target retry, or an unverified/unknown retry | Only verified same-target retry supersedes failure; footer exposes operation and ordinal without path/content | tests/test_h396_turn_outcome.py |
| Stream without intermediate provider counters, then receive complete usage | Visible-text estimate is labeled; observed provider count reconciles it; next turn/context clears prior strip | frontend/src/test/turn-outcome-app.test.tsx; tests/test_h396_turn_outcome.py |
