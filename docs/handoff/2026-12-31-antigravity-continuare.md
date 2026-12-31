# Raport de continuare — `antigravity/continuare` (2026-12-31)

Acest raport documentează lucrul efectuat pe ramura `antigravity/continuare` (pornită peste baza PR `#1572` `claude/admiring-bohr-a16pzi` @ `5e4fa3a272` și stiva de stabilizare CI din 2026-12-29 @ `dc2b3f483f`), conform instrucțiunilor din `docs/handoff/2026-12-28-external-agents.md`.

## 1. Auditul PR-urilor deschise și al ramurilor din depozit (2026-12-31)

- **Mainline (`origin/main` @ `8e5683cae4`):** `git merge-tree --write-tree` între `origin/main` și `antigravity/continuare` (precum și față de `#1572`) este **`CLEAN`** (zero conflicte de îmbinare).
- **12 PR-uri deschise verificate:**
  - `#1572` (`claude/admiring-bohr-a16pzi`, draft): ramura activă de integrare.
  - `#1553`..`#1559` (7 PR-uri draft `DIRTY`): 100% din fișierele sursă și testele lor au fost deja integrate pe `main` prin PR `#1560` și sunt prezente în `#1572` (pot fi închise de owner fără pierdere de cod).
  - `#1568` (Dependabot `npm-frontend`, inclusiv `jsdom 31.3.0`): cădea pe 4 aserțiuni Vitest din `hud-v2-build` — reparate în această ramură.
  - `#1574` (Dependabot `npm-mobile`) și `#1573` (Dependabot `python-deps`): rulările lor `ci.yml` erau anulate de propriul eveniment `pull_request: labeled` — concurența workflow-ului a fost izolată în această ramură (`#1573` necesită în continuare regenerarea `requirements-*.lock` cu hash-uri).
  - `#1566` (`superpowers 7.1.0`): creat de `GITHUB_TOKEN` (fără check-uri declanșate automat; necesită close/reopen sau rebase scurt după `#1572`).
- **264 ramuri remote non-`main` auditate programatic:** niciun cod unic nerecuperat în afara `#1572` (cele 7 commit-uri `Unfinished:` de pe `claude/p0-unfinished` și cele 11 ramuri `feat/p0-*` / `fix/p0-*` sunt deja absorbite complet).

## 2. Ce s-a închis și reparat pe `antigravity/continuare`

### A. CI, build frontend (`jsdom 31.3`) și stabilizare E2E
1. **Scanarea AST `H490` sub pragul implicit `--timeout=30` (`tests/test_h490_safe_mode_posture.py`):** pre-filtrarea literalilor din `FORCED_SETTINGS` și construcția leneșă a părinților AST au redus durata `test_no_forced_setting_is_read_past_safe_mode` de la `~50 s` la **`4,75 s`** (`75 passed`).
2. **Concurența GitHub Actions la etichetare (`.github/workflows/ci.yml`):** evenimentele `pull_request: labeled` fără eticheta `ci-full` folosesc grupul dedicat `ci-labeled-noop-${{ github.run_id }}` (`cancel-in-progress: false`), astfel încât etichetarea automată nu mai anulează rularea `synchronize`/`opened`.
3. **Compatibilitate Vitest cu `jsdom 31.3+` (`frontend/src/composer-images.tsx`, `frontend/src/test/theme-apply.test.ts`):** gardă `try/catch` pe `URL.createObjectURL` în `addFiles` și stub explicit `matchMedia = undefined` în cele 3 teste de fallback fără `matchMedia` (`97/97` teste Vitest verzi).
4. **Stabilizare `HUD E2E` pe WebKit și Firefox (`frontend/src/home/talk/TalkMenu.tsx`, `frontend/e2e/routing.spec.ts`, `frontend/e2e/a11y-modes.spec.ts`):** programarea `fit()` în `requestAnimationFrame` în `ResizeObserver`, filtrarea notificării benigne W3C `ResizeObserver loop ...` și reciclarea filei de browser între sweep-ul de scurtături și cele 9 arii `AxeBuilder` pe Firefox headless.

### B. Defectele din `small-manual-2` (`docs/handoff/2026-12-28-open-requirements/small-manual-2.md`)
1. **`NERVA_AUDIT_KEY` adăugată ulterior pe o instalare mediată existentă — ÎNCHIS:** tranziție explicită `key_epoch` semnată HMAC peste lanțul anterior verificat cu `IntentLog.previous_file_signers()`, fără ștergerea semnăturii de pe disc când cheia lipsește temporar (rămânând 100% fail-closed) și cu mesaje de remediere clare (`tests/test_continuare_december_31_security.py::test_adding_nerva_audit_key_later_transitions_mediated_chain_and_catches_tampering`).
2. **Cerere cu chitanță de kernel aprobată sub `Ask` sau `Off` — ÎNCHIS:** refuz upfront (`HTTP 409` pe `/autonomy/tasks/{id}/decision` și `ContractError` la `/approve` în chat) cu instrucțiunea de trecere pe `Auto`, păstrând cardul în așteptare (`blocked`), actualizat și în `docs/manual/tasks-and-approvals.md` (`tests/test_continuare_december_31_security.py::test_approving_kernel_receipt_request_under_ask_or_off_warns_before_decision`).
3. **`/rollback` răspunde cu JSON brut în chat — AȘTEAPTĂ DECIZIA OWNER-ULUI:** pagina `docs/manual/tasks-and-approvals.md` specifică explicit că răspunsurile `/rollback` sunt formatate pentru programe, iar trei suite de contract existente (`tests/test_h011_owner_checkpoint_commands.py`, `tests/test_h064_lifecycle_commands.py`, `tests/test_h442_remote_checkpoint.py`) validează `json.loads(outcome.reply)`.
4. **„Stop all agents” lasă programele de fundal pornite — ÎNCHIS:** `Processes` verifică atât `estop.is_engaged()`, cât și `kill_switch.is_halted(...)`, trezește imediat supervizorii prin `Processes.wake_all()` la activarea `/api/security/kill-switch` și actualizează `docs/manual/files-and-code.md` + `docs/manual/tasks-and-approvals.md` (`tests/test_continuare_december_31_runtime.py::test_stop_all_agents_ends_running_background_program`).
5. **Tabla Kanban afișează `ValueError` în loc de motivul lizibil când worker-ul nu mută cardul — ÎNCHIS:** motivul `NO_TERMINAL_TRANSITION` este păstrat pentru operator în timp ce excepțiile interne generice rămân curățate la numele clasei (`tests/test_continuare_december_31_runtime.py::test_kanban_worker_without_terminal_transition_reports_human_reason_in_cli`).
6. **Anunțul de repornire la `nerva config set llm.execute_code true` — DEJA ÎNCHIS ÎN COD ȘI MANUAL:** verificat direct (`llm.execute_code = true  (restart the hub to apply it)` la activare, aplicare imediată la `false`, documentat în `docs/manual/files-and-code.md`).

### C. Cele 7 defecte punctuale din secțiunea 3 a predării
1. **`POST /api/arena/run` cu listă de candidați text (`500` → `200`/`400`) — ÎNCHIS:** `normalize_candidates` acceptă atât dicționare `{model: text}`, cât și liste de texte sau obiecte `{model, text|response}`, întorcând `400` curat pe intrări invalide (`tests/test_h10_19_model_arena.py`).
2. **`MemoryStore()` fără argument scria în arborele instalării — ÎNCHIS:** `facts_path()` folosește `data_root()` în aplicațiile înghețate sau când `JARVIS_HOME`/`NERVA_HOME`/`JARVIS_USER_HOME` indică o rădăcină de date proprie (`tests/test_continuare_december_31_security.py::test_memory_store_default_does_not_write_inside_install_tree`).
3. **`agent_card.card()` număra greșit skill-urile generale vs restricționate — ÎNCHIS:** `SkillLoader.get_skills_for_agent` deleagă la `catalog_gate` (`SOFT_GATES`), incluzând skill-urile generale (`agents=[]`) și excluzând skill-urile dezactivate, neaprobate, ale altui agent sau de pe alt OS (`tests/test_h244_agent_card.py`).
4. **Migrarea `JARVIS_SECRET_KEY` din `.env` în OS keychain — ÎNCHIS:** `key_places.to_keychain(root)` permite migrarea cheii provenite din `.env` (Fernet sau frază PBKDF2), reîmpachetează magazinele din `root` și curăță `.env`, refuzând în continuare cheile fixate în mediul procesului sau de administrator (`tests/test_continuare_december_31_security.py::test_jarvis_secret_key_from_dotenv_migrates_to_os_keychain`).
5. **Turul de oaspete vedea numele din browser atașate ale owner-ului — ÎNCHIS:** `session_access.kept_apart()` izolează vorbitorii `GUEST`, iar `_browsers` întoarce `[]` pe tururile izolate (`tests/test_continuare_december_31_runtime.py::test_guest_turn_hides_owner_attached_browser_names`).
6. **Lacătul din `reality_harness` fără limită de timp — ÎNCHIS:** `CASE_LOCK_TIMEOUT_SECONDS = 30.0` și `CASE_PROBE_TIMEOUT_SECONDS = 60.0` (`tests/test_reality_harness.py`).
7. **Oaspeții din Telegram intrau în numărătoarea globală de buclă a hub-ului — ÎNCHIS:** tururile non-admin de pe canale folosesc `one_caller(f"{channel}:{caller_id}")`, aplicând limita proprie `CALLER_TOO_OFTEN` fără a declanșa `orch.loop_detector` (`tests/test_continuare_december_31_runtime.py::test_telegram_guest_repeats_do_not_trip_hub_loop_detector`).

### D. Cerința deschisă `page-skins` (`docs/handoff/2026-12-28-open-requirements/page-skins.md`)
- **`page-skins` — ÎNCHIS:** `nerva chat` (atât `Repl` interactiv, cât și modul linie cu linie pe TTY) folosește tema selectată (`nerva skin use` / `/skin`, inclusiv fișiere YAML custom validate din `<data_root>/skins/*.yaml`) pentru simbolul de prompt, titlul de pornire, etichetele vorbitorilor (`user_label` / `assistant_label`), liniile de unelte (`tool_prefix` + `tool_emojis`) și culorile ANSI 24-bit, revenind automat la text simplu fără secvențe ESC când `NO_COLOR` / `TERM=dumb` este activ sau ieșirea este redirecționată, și păstrând neschimbate cererile HTTP, răspunsurile de pe `stdout` și codurile de ieșire. Test principal: `tests/test_lot4_hermes_equivalents.py::test_page_skins_custom_skin_changes_nerva_chat_chrome_and_preserves_behavior`.

## 3. Ce rămâne deschis pentru `chatgpt/continuare` și owner

- **Felii de produs rămase deschise în `docs/handoff/2026-12-28-open-requirements/`:** `H660`, `H595`, `H229`, `H420`, `H291`, `H230`, `H228`, `H001`, `H358`, `H613`, `H237`, `H240`, `H545`, `H603`, `H639`, `H560`, `H614`, `H561`, `H325`, `H589`.
- **Decizii owner:** contractul de ieșire `/rollback` în chat (JSON pentru programe vs rezumat text), plus deciziile din `docs/OWNER_TASKS.md`.

## 4. Teste rulate și ce nu s-a rulat local

- **Rulate local (Windows, mediu izolat fără servicii locale/cloud active):**
  - `python -m ruff check .` → `0` erori.
  - `python scripts/ai_graph.py build --check` → în sincronizare (`exit 0`).
  - `tsc --noEmit`, `vite build` și Vitest (`theme-apply.test.ts`, `composer-skills.test.tsx`, `composer-images.test.tsx` — `97 passed`).
  - `pytest` izolat cu `--timeout=30` implicit pe suitele atinse și noi: `test_h490_safe_mode_posture.py` (`75 passed` în `4,75 s`), `test_h10_19_model_arena.py`, `test_h244_agent_card.py`, `test_reality_harness.py`, `test_continuare_december_31_runtime.py`, `test_hermes_kanban_dispatcher.py`, `test_hermes_kanban_cli.py`, `test_continuare_december_31_security.py`, `test_small_memory_faults.py`, `test_h484_approval_mode.py`, `test_h484_review2.py`, `test_task_mediation_evidence.py`, `test_lot4_hermes_equivalents.py`, `test_h223_terminal_client.py`, `test_h224_line_editor.py`, `test_h224_terminal_interaction.py`, `test_windows_text_encoding.py`, `test_web_asset_manifest_integrity.py`, `test_pwa_v2.py`.
- **Nerulate local:** joburile native macOS (`macos-seatbelt`, `voice-macos`, `terminal (macos-latest)`), matricea Playwright completă pe runnerii Linux GitHub Actions (WebKit/Firefox headless CI), o instanță `neo4j:5` live (`reality.yml`) și furnizori cloud cu chei plătite.
