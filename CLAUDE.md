# CLAUDE.md

Instrucțiunile pentru asistenți sunt în **`AGENTS.md`** (sursă unică, partajată cu opencode și Gemini).
Pentru campania Hermes locală curentă, citește fluxul canonic din
**`docs/hermes/autonomous-development-objective.md`** și checkpointul cumulativ din
**`docs/hermes/CAMPAIGN_HANDOFF.md`**; verifică SHA-ul și starea checkout-ului.
Integrează lotul curent înainte de alt contract din cele 697. Nu face stage,
commit, push, merge, deploy, actualizări de PR sau reactivări de programări.
Arhitectura e în **`NERVA.md`**; **pentru navigare AI există două hărți auto-generate (fără trunchieri artificiale): `docs/AI_MAP.md` (~5K tokeni, compactă pentru modele locale) și `docs/AI_MAP_CLOUD.md` (~60K–70K tokeni, harta completă necompactată a tuturor modulelor Python, fișierelor Frontend TS/TSX, uneltelor ToolRPC și rutelor HTTP pentru modele cloud), plus interogarea instantă `python scripts/ai_graph.py impact <modul> | find <termen> | route <cale> | traps` (`docs/ai_graph.json`)**, înainte de proza istorică din **`docs/ARCHITECTURE.md`**.

**⚡ Max:** când owner-ul scrie **„Max"** (singur sau drept codename, orice casing) → invocă skill-ul
`max` / execută **`MAX.md`** imediat — fără întrebări, fără explicații; continuă din `docs/MAX_RUNS.md`.
În timpul unui run Max, `MAX.md` §7 + `AGENTS.md` → „Max mode" streamline-uiesc ceremonia (context load
redus, design inline în PR); non-negociabilele din `MOONSHOT.md` §5 rămân intacte.

**Context mare (Fable 5 / 1M tokens):** `docs/AI_CONTEXT.md` — ce fișiere încarci, în ce ordine,
pe tier-uri și bundle-uri per task, cu estimări de tokeni. Nu încărca repo-ul brut (~2M tokeni).

**Esențial:** când se discută "backlog"/"priorități"/"ce urmează" → **interoghează** `BACKLOG.md`, nu-l
încărca: `scripts/backlog.py counts | open | show <ID> | sections | find <regex>`. Fișierul are ~957 KB
(~176K tokeni) — lista completă a rândurilor deschise costă sub 4 KB prin unealtă. Deschide-l direct doar
când **scrii** în el, și atunci sari la secțiunea pe care ți-o dă `sections`. Ledgerul de absorbție Hermes
(1,4 MB JSON) are aceeași regulă: `scripts/ledger.py stats | clusters | list | show`.
(Include secțiunea **Competitive-Gap Roadmap** — cele ~48 teme din planul de produs, cu status DONE/PARTIAL/
SEED/MISSING; analiza de cod e în `docs/research/2026-06-21-roadmap-vs-codebase-audit.md`.)
**La o publicare autorizată ulterior**, sincronizează BACKLOG și dovezile în
unitatea de livrare. Campania locală curentă nu autorizează merge sau un PR de
catch-up; verifică și rândurile din tabele prin unealta de interogare, nu doar
numărul de checkboxuri.
Când se discută "viziune"/"north star"/"moonshot"/"strategie"/"suntem pe drumul bun?" → citește `MOONSHOT.md`
(north star: viziune, principii non-negociabile, phase gates, ritmul de lucru și harta documentelor).
Când se discută **"Nerva"/brand/sub-branduri (Cortex/Atlas/Synapse/Vision/Ultron)/"AI OS"/piloni de
capabilitate/"house brain"/media director/camere/computer operator/capability registry/"strategia
Hermes"/"superior lui Hermes"** → citește `NERVA_VISION.md` (viziunea de produs + capabilități:
brand architecture, cei 6 piloni, arhitectura țintă, registry, graduated autonomy, criteriile
S1–S8 vs Hermes; orizonturile ORIZONT 27–33 în `BACKLOG.md`). MOONSHOT.md rămâne north-star-ul
scurt. **Nerva = brandul de produs (rename-ul în cod/suprafețe de produs executat 2026-07-19); jarvis-hub = codename-ul repo-ului/engine-ului până la redenumirea repo-ului GitHub (owner).**
Când se discută **roadmap 1.x → 2.0 / "ce urmează după 1.0" / milestone-uri / "developerul continuă singur"** →
citește `docs/NERVA_2_ROADMAP.md` (secvența de release-uri 1.1.0 … 2.0.0 cu exit gates, livrarea 1.1.0, lane-ul owner-ului,
bara Hermes S1–S8). `docs/prompts/BACKLOG_DRIVER.md` este o procedură istorică,
nu ordinea activă de alegere pentru campania Hermes.
Taskurile care țin **doar de owner** (hardware, GitHub settings, decizii) → `docs/OWNER_TASKS.md`.
Când se discută **metrici/KPI/măsurarea north-star** (accepted actions, interrupt/reject rate, %-local, p95) → `docs/METRICS.md`
(definiții + endpoint `GET /api/metrics/north-star`). Retrospectiva anuală (status, învățăminte, gap-uri) → `docs/REVIEW_YEAR_ONE.md`.
Materiale de **marketing** (launch, teaser, campanie, brand review, competitive brief) → `marketing/`
(operațional) + `docs/marketing/` (announcement, teaser pack, design brief). Brand: `docs/BRAND_BOOK.md`.
Când se discută **produs B2B / „AI in a box” / Nerva Workspace / pilotul B2B / suită pentru companii / Digitaholic vinde Nerva / DGX Spark / multi-user, SSO, roluri pe departamente / conectori enterprise (ERP, CRM, contabilitate, e-Factura)** → **directiva owner-ului din 2026-10-17** (*„avansează, pregătește interfața B2B pentru un pilot … produsul să fie de nota 9/10 chiar și pentru pilot, toate funcțiile trebuie să funcționeze"*) a deschis pilotul **Nerva Workspace** pe ipoteze declarate pentru D1–D4. Contractul de build (schema, contractele Python, modelul de securitate, API-ul HTTP, codurile de eroare, Anexa A cu fapte verificate) este `docs/business/WORKSPACE_PILOT_SPEC.md` — cod și spec se schimbă în același commit, fără drift. Instalarea și operarea unui pilot (model local, Caddy, SSO, limite, backup, upgrade, recuperare din CLI, depanare) sunt în `docs/business/PILOT_GUIDE.md`; codul în `agents/core/workspace/`, routerele `agents/core/routers/workspace_*.py` și `frontend/src/workspace/`, în spatele flagului `NERVA_WORKSPACE` (default off). Întrebările de business rămân în `docs/decisions/2026-10-14-nerva-business-suite-kickoff-questions.md` (D1–D7 încă deschise, cu faptele de piață datate). Dincolo de contractul pilotului — conectori ERP/CRM, OIDC nativ, hardware — nu deschide lucrări până la răspunsurile owner-ului la D1–D3.
Când se discută **„ANDREI OS" / „Jarvis OS" / Second Brain / galaxia 3D de cunoștințe / 3D Workshop / portul 4719 / `apps/jarvis-os/`** → e interfața importată în `apps/jarvis-os/`, care rulează în două feluri din aceleași fișiere: **în hub la `/os/`** (`agents/core/routers/jarvis_os.py`: pagina + `/api/os/status|brain|brain/note|brain/retrieve` și `POST /api/os/brain/capture`, toate `user_guard`; chatul trece prin `/chat`-ul hub-ului cu notele din vault ca atașamente, vocea prin `/tts`; vault din `JARVIS_OS_VAULT_PATH` sau auto-detectat; `public/js/api.js` e singurul loc care face `fetch` și alege backend-ul după `<meta name="jarvis-os-hub">`; three.js e vendorizat în `public/vendor/three` fiindcă CSP-ul hub-ului blochează CDN-urile) și **standalone** (detalii: `apps/jarvis-os/README.md`, context pentru Gemini: `apps/jarvis-os/GEMINI.md`). `server.py` e un server Python 3.9+ fără dependențe (stdlib `ThreadingHTTPServer`, doar `127.0.0.1`, port `4719` sau `JARVIS_PORT`) care servește `public/` și rutele `GET /api/status`, `GET /api/brain`, `GET /api/brain/note`, `POST /api/brain/capture`, `POST /api/config`, `POST /api/claude/login`, `POST /api/chat`, `POST /api/tts`. Rulare: macOS/Linux `make jarvis-os` (sau `python3 apps/jarvis-os/server.py`); Windows `apps\jarvis-os\START.bat` (uv → `py -3` → `python`) sau `npm run jarvis-os` (`uv run --no-project --python 3.12 python apps/jarvis-os/server.py`). Vault-ul se auto-detectează la `~/Documents/Andrei OS Obsidian` (fără el → mod `demo_550`), iar `nervaPath` e rădăcina checkout-ului care conține aplicația (`_find_enclosing_hub_root()` urcă prin `ROOT_DIR.parents`) — fără căi hardcodate. **Nu comite niciodată** `apps/jarvis-os/config.json` (chei API), `apps/jarvis-os/vault/` (note personale) sau bundle-uri `*.zip`; toate sunt în `.gitignore`. Serverul standalone nu are legătură cu runtime-ul hub-ului (`serve.py`, `:8080`); ruta din hub e acoperită de `tests/test_jarvis_os_router.py`. Reguli de securitate ale aplicației (nu le slăbi): orice citire din vault/repo și orice creare de notă trece prin `apps/jarvis-os/vault_fs.py` (relativ la handle, fără symlink/junction urmat, hard link refuzat implicit — `JARVIS_OS_ALLOW_HARDLINKS=1` îl permite, util pentru foldere sincronizate cu Google Drive; fără fallback pe cale); ruta de note e un allowlist al fișierelor Markdown indexate (`read_indexed_note`), nu o verificare de cale; textul nesigur ajunge în DOM doar prin `public/js/templates.js`; serverul standalone nu trimite CORS și verifică `Origin`/`Host`. Testele native: `tests/test_jarvis_os_vault_fs.py` (rulează și pe Windows în `.github/workflows/jarvis-os-windows-native.yml`) și `tests/test_jarvis_os_templates.py`. Indexatorul de vault există o singură dată, în `apps/jarvis-os/server.py` — routerul din hub îl încarcă de acolo, nu-l duplica.
