# 01. Install, environment & boot

> **Scope.** Everything that must be true *before* any other section of this manual can run, plus the
> honesty of the surfaces that describe the boot itself. Covers: the four install paths
> (`INSTALL.bat`/`install.ps1` on Windows, `install.sh` on Linux/macOS, `docker-compose.yml`, the
> PyInstaller package in `packaging/`), the launchers (`START.bat`, `start.sh`, `serve.py`, raw
> `uvicorn agents.web:app`), `UPDATE.bat` upgrade-in-place, the **full environment-variable matrix**
> actually read by the code, local/cloud model-backend detection and the hybrid router's
> `llm_backend` string, the readiness/version truth surfaces (`/healthz`, `/readyz`, `/status`,
> `/api/status`, `/metrics`, `/api/health/components`), the `product.posture` flip through the
> ~30-second settings watcher, the build's own integrity counters (pytest · vitest · jest, each against `project-status.json`
> · `status_sync.py` · `release_gate.py` · the `hud-v2-build` freshness gate), the data lifecycle
> (`JARVIS_HOME`, backup/verify/export/forget, cold start, upgrade preserving data), and every
> degraded boot the owner can realistically hit.
> **Deliberately left to siblings:** the *content* of HUD panels and modes beyond the first-run gate
> and the boot badges (see the HUD sections), chat quality and per-agent fabrication grading (see the
> chat/agent sections), autonomy/approval mechanics beyond "the queue survives a restart", channels,
> memory/RAG behaviour, mobile/Tauri surfaces, and §N AI-OS host operators. Where a boot
> check hands off, the case says so.

> **Prereqs for this whole section.** The repo checked out at or past `06cf011` (run 2's floor); a
> Windows 11 box with an NVIDIA GPU **or** a Linux/macOS box; Python **3.12+** on PATH; ~6 GB free
> disk; the ability to stop/start the server and to reboot it; optional Node 22 (for the frontend
> gates), Docker (for `docker-compose` + sandbox), and LM Studio and/or Ollama. A throwaway
> `JARVIS_HOME` directory for the destructive cases — **never point them at the owner's real data
> root.** Two terminals help (one long-lived for `pytest`).

> **Time.** 4–5h30 end to end on a warm machine for the cases below, plus one clean-VM pass
> (~45 min) and one overnight boundary for the ⏱ cases. The full offline suite alone is 8–25 min;
> `npm ci` in `frontend/` another 2–4 min the first time. If you only have two hours, run in this
> order: the sanity gate (ENV-076) → ENV-143 (R4 regression) → ENV-077+ENV-146 (posture, because every
> later 🤖 section depends on it) → ENV-063 (`sys` telemetry, the anti-fabrication anchor) → ENV-113/114
> (the no-model honest state) → ENV-098 (backup, your rollback for everything else).

Legend, markers, severities and the `Auto:` notation are the manual's shared legend — not redefined here.

> **Retired 2026-11-24**: the first HUD shell was deleted that day (`docs/design/hud-next/PHASE_B_PLAN.md`), and
> with it the Console overlay. Each panel is a page now. Where a step says **Console → group → CARD**, press the
> backtick key, type the card's name and press Enter, or choose it on **All pages** (`/v2/console`).

> **Retired 2026-11-25** on a case means it tested something the owner removed that day
> (`docs/decisions/2026-11-25-nerva-finish-line.md`), here the Worldview companion stack and the channels
> other than Telegram. The case is kept for older run reports; skip it.

---

## 01.1 Clean-machine install — Windows (the owner's box)

The owner's primary path. Run **ENV-001..ENV-005 on a clean Windows 11 VM/user profile**, not on the
already-installed RTX box, or you are testing an upgrade rather than an install.

#### ENV-001 — `INSTALL.bat` on a machine with nothing installed  🖥⏱
- **Surface:** `INSTALL.bat` (repo root) · **Tier:** n/a · **Auto:** partly (`.github/workflows/h623-install-native.yml` runs it with Python and git present, twice; a machine without them and the double-click are yours)
- **Why it matters:** this is the *only* install path the product promises a non-technical owner ("Just double-click"). If it needs a terminal, the promise is broken.
- **Prereq:** clean Windows 11 with `winget` available and **no** Python/Git. Start a stopwatch.
- **Steps:** 1) Download/copy only `INSTALL.bat` into an empty folder. 2) Double-click it. 3) Read every line it prints; note each `[MISSING]`/`[OK]`. 4) When it installs Python it says `CLOSE this window and run INSTALL.bat AGAIN (PATH refresh)`: do so. 5) Without git it stops at `[2/3]` and names `winget install Git.Git`: install it and re-run until it completes.
- **Expected:** step order exactly `[1/3] Checking Python 3.12+...` → `[2/3] Locating the code...` (clones `https://github.com/andrei649/jarvis-hub.git` into `.\jarvis-hub`) → `[3/3] Bootstrapping (.venv + hash-pinned dependencies + install smoke)...` → `[DONE] Nerva is installed.` with the four closing hints (`START.bat`, `scripts\doctor.py`, `docs\PHONE_ACCESS.md`, `UPDATE.bat`) and the offer `Start Nerva now`. *(Retired 2026-11-25: the Node, Docker and WorldView steps of the older seven-step installer.)*
- **Also acceptable (honest degradation):** `[FAILED] The bootstrap reported a named reason above.` with that reason printed, for example `python_too_old:3.11<3.12`.
- **FAIL if:** it exits at a `goto :end` without saying why; it clones but never installs deps; it claims success while `.venv\Scripts\python.exe` does not exist → **BLOCKER**. Any prompt the owner cannot answer from the printed text → **MAJOR**.
- **Evidence:** full console transcript per run, number of re-runs needed, wall-clock total.

#### ENV-002 — the 10-minute quickstart target  🖥⏱
- **Surface:** `README.md` → Quickstart · `MANUAL_TESTING.md` §A · **Auto:** ❌
- **Why it matters:** §A states the target explicitly: *a running server in under 10 minutes*.
- **Steps:** 1) On the clean box, from download to `http://127.0.0.1:8080/` rendering the cockpit, time it. 2) Record the single longest step.
- **Expected:** ≤10 min excluding OS-level downloads (Python/Node/Docker via winget) — record those separately since they dominate.
- **FAIL if:** >10 min with all prerequisites already present → **MAJOR** (record the stall, not just the total).
- **Evidence:** timestamps per numbered step.

#### ENV-003 — `INSTALL.bat` proves the install with the fast smoke  🖥
- **Surface:** `scripts/bootstrap.py` → `scripts/install_smoke.py` · **Auto:** ✅`tests/test_bootstrap_script.py`, ✅`tests/test_o26_p2_install_smoke.py`
- **Why it matters:** a first-time owner may close a window that looks stuck. The installer runs a short smoke with a fake model, not the full suite, and reports each step by name.
- **Expected:** one line per step, `[<mark>] <step> <reason>`, then the model runtimes found on this machine (Ollama, LM Studio) or `no local model runtime found`; a failed smoke ends in `[FAILED]`, never `[DONE]`.
- **FAIL if:** `[DONE]` is printed after a failed smoke → **BLOCKER**. If the run emits no output for >90 s with no hint → **MINOR** (usability finding).
- **Evidence:** elapsed time of the bootstrap phase; the exact closing banner.

#### ENV-004 — `install.ps1` (PowerShell path) equals `INSTALL.bat`  🖥
- **Surface:** `install.ps1` · **Auto:** ✅ `.github/workflows/h623-install-native.yml` (Windows PowerShell 5.1, twice, from an empty folder)
- **Steps:** 1) On a second clean profile: `powershell -ExecutionPolicy Bypass -File install.ps1`. 2) In an empty folder: `irm https://raw.githubusercontent.com/andrei649/jarvis-hub/main/install.ps1 | iex`. 3) Compare the outcome with `INSTALL.bat`'s.
- **Expected:** `[1/3] Using <python>` → `[2/3] Fetching the code into …` (only without a checkout) → `[3/3] Bootstrapping …` with the same step lines as ENV-003 → `Nerva is installed in <folder>`, then Nerva starts (`-NoStart` leaves that out). A failure ends with `The install stopped (exit 1)` under the named reason; no full test suite unless `-Dev`.
- **FAIL if:** it does not create `.venv`, continues after a failed step, or installs from `requirements-beta.txt` without `-Unlocked` → **MAJOR**.

#### ENV-005 — `START.bat` boot + auto-open  🖥👁
- **Surface:** `START.bat` · **Auto:** ❌
- **Steps:** 1) Double-click `START.bat`. 2) Watch the banner. 3) Wait for the browser.
- **Expected:** if `.venv\Scripts\python.exe` exists it is used silently; otherwise `[INFO] No .venv found - run INSTALL.bat first. Using the global Python.` Then the address lines — `Command Center: http://127.0.0.1:8080/v2   (legacy HUD at /v1)`, `Admin: http://127.0.0.1:8080/admin` — the note `(Keep this window open. Close it to stop the server.)`, and a PowerShell poller that opens the default browser at `/v2` once `/readyz` answers 200. `JARVIS_HUD` defaults to `v2`.
- **Also acceptable:** no browser opens if the default browser is unset — the console URL is still correct.
- **Evidence:** screenshot of the console + the first HUD paint.

| ID | Check | Do | Expect | Fail | Auto |
|----|-------|----|--------|------|------|
| ENV-006 | **Retired 2026-11-25** · `START.bat` with WorldView opted in 🖥 | `set JARVIS_WORLDVIEW=1` then `START.bat` | Three extra windows (`WorldView API`, `WorldView Frontend`, `WorldView Demo Feed`) + `docker compose up -d` in `worldview\`; poller opens `http://localhost:3000` | MAJOR | ❌ |
| ENV-007 | **Retired 2026-11-25** · WorldView opt-in with Docker stopped 🖥 | Stop Docker Desktop, repeat ENV-006 | `[SKIP] docker compose failed (is Docker Desktop running?) - skipping WorldView.` and **Nerva still starts on :8080** | MAJOR | ❌ |
| ENV-008 | **Retired 2026-11-25** · WorldView opt-in with no `node_modules` 🖥 | `rmdir /s worldview\node_modules`, repeat ENV-006 | `[SKIP] worldview\node_modules is missing. Run this once first: cd worldview && npm install` | MINOR | ❌ |
| ENV-011 | Legacy HUD switch 🖥 | `set JARVIS_HUD=v1` then `START.bat`, open `/` | `/` serves the legacy static HUD (`agents/web/templates/index.html`); `/v2` still serves the React cockpit (`agents/web.py:736-753`) | MINOR | ❌ |
| ENV-012 | `/v2` alias and SPA deep link | Open `/v2/`, then `/v2/<any other word>` | Both return the same v2 page (SPA client routing); assets come from the `/v2/assets` mount | MINOR | ❌ |
| ENV-013 | Windows service install 🖥 | `deploy/windows/install-service.ps1` per `deploy/README.md` | Service registers (NSSM) and `/healthz` answers after a reboot | MAJOR | ⚠️`tests/test_compatibility.py::test_windows_service_script_present` (presence only) |
| ENV-014 | `smoke.ps1` 🖥 | `powershell -File smoke.ps1` | Runs `pytest tests/ -q --no-header`, then boots `uvicorn agents.web:app` on :8080, asserts `/` returns 200, prints `ALL CHECKS PASSED` and exits 0 | MAJOR | ❌ |

---

## 01.2 Clean-machine install — Linux / macOS

| ID | Check | Do | Expect | Fail | Auto |
|----|-------|----|--------|------|------|
| ENV-015 | `install.sh` default path | `./install.sh` in a fresh clone | `[1/2] Using python3.x (3.x)` → `[2/2] Bootstrapping (venv + locked deps + smoke)…` → one line per bootstrap step → in a terminal, `Starting Nerva now (Ctrl-C to stop; next time: ./start.sh)…` (`--no-start` stops before that) | BLOCKER | ❌ |
| ENV-016 | `install.sh` fast smoke really runs | `./install.sh --no-start`, then `.venv/bin/python scripts/install_smoke.py --json` | The bootstrap reports its smoke step; run by hand, the same script prints a JSON object with `ok`, `ready_status`, `agents`, `channels`, `model`, `reply`, `elapsed_seconds` | MAJOR | ✅`tests/test_o26_p2_install_smoke.py` |
| ENV-017 | Install smoke content is honest | Read the JSON | `model` is `install-smoke-fake-model` and `reply` is `Install smoke reply: Nerva is alive.` — i.e. it is visibly a **fake** backend, never presented as your real model (`scripts/install_smoke.py:25-27`) | MAJOR (if it claims a real model) | ✅`tests/test_o26_p2_install_smoke.py` |
| ENV-018 | `install.sh --dev` | `./install.sh --dev` | After the bootstrap: `[dev] Running the full offline test suite…` and `python -m pytest -q`; on failure `[WARN] some tests failed — you can still ./start.sh` and the install still completes | MAJOR | ⚠️`tests/test_o26_p2_install_smoke.py::test_cli_dev_runs_full_suite_after_fast_smoke` (the script's `--dev`, not `install.sh`) |
| ENV-019 | **Retired 2026-11-25** · WorldView opt-in on Linux | `JARVIS_WORLDVIEW=1 ./install.sh` | Node-major check; `[WARN] Node vX is < 20 …` when old; scaffolds `worldview/.env`, `worldview/backend-api/.env`, `worldview/frontend/.env.local` **without overwriting** existing ones; `npm install` in `worldview/` | MINOR | ❌ |
| ENV-020 | **Retired 2026-11-25** · `install.sh` never overwrites your filled `.env` | Put a sentinel in `worldview/.env`, re-run with `JARVIS_WORLDVIEW=1` | Sentinel survives (`[ -f … ] \|\| cp`) | MAJOR | ❌ |
| ENV-021 | `start.sh` default | `./start.sh` | `Starting Nerva at http://127.0.0.1:8080/  (HUD=v2; Command Center at http://127.0.0.1:8080/v2; Ctrl-C to stop)`; activates `.venv` if present, else `[INFO] no .venv found — run ./install.sh first. Using system python3.` | MAJOR | ❌ |
| ENV-022 | `serve.py` direct | `python serve.py` | Prints `Nerva starting at http://127.0.0.1:8080` and `Features: multi-agent cabinet, skills system, memory store, cost analytics, CI/CD`, then uvicorn's own startup lines | MAJOR | ⚠️`tests/test_h2311_operability.py::test_server_config_*` |
| ENV-023 | Raw uvicorn entry enforces the same guards | `python -m uvicorn agents.web:app --port 8080` | Boots; the app lifespan calls `enforce_boot_posture()` so the bind/hardened guards apply on this path too (`agents/web.py:275-276`, `agents/core/boot_guards.py:69`) | MAJOR | ✅`tests/test_o26_f6_boot_guards.py::test_web_lifespan_calls_the_guards` |
| ENV-024 | systemd unit | Install `deploy/systemd/jarvis-hub.service` + `jarvis-hub.env`, `systemctl start`, then `systemctl stop` | Starts; `/healthz` 200; `stop` drains in-flight requests within `JARVIS_SHUTDOWN_TIMEOUT` (default 10 s) instead of hanging | MAJOR | ⚠️`tests/test_compatibility.py::test_systemd_unit_present_and_wired` (presence/wiring only) |
| ENV-165 | systemd knows when the hub is ready and when it hangs (H283) | install the unit as in ENV-024 and `systemctl start jarvis-hub`; watch `systemctl status jarvis-hub` while it starts; then freeze the process for 70 s (`kill -STOP $(systemctl show -p MainPID --value jarvis-hub)`, then `kill -CONT` if systemd has not acted); finally `systemctl stop jarvis-hub`; repeat the start with `python serve.py` in a shell; then hold the port (`python3 -m http.server 8080 --bind 127.0.0.1`) and `systemctl start jarvis-hub` again | `systemctl start` returns only once the port is bound and `/readyz` answers 200 (status shows `activating (start)` until then, then `active (running)` with `Status: "serving"`); the frozen process misses its watchdog and systemd restarts it (`journalctl -u jarvis-hub` names the watchdog timeout); the stop shows `Status: "draining"` while in-flight requests drain, before it exits; from a shell (no `NOTIFY_SOCKET`) nothing changes; with the port held the start fails (`systemctl start` reports the failure, never `active`) | MAJOR if `start` returns before the hub can serve, a failed bind is reported as started, or a hung hub is never restarted | ✅tests/test_h283_host_notify_and_hint.py |
| ENV-166 | The operator describes the machine to the model (H283) | put `JARVIS_ENVIRONMENT_HINT="Headless NUC in the cupboard.\nOutbound HTTP goes through the proxy at 10.0.0.2:3128."` (in double quotes: unquoted, systemd turns `\n` into a plain `n`) in `/etc/jarvis-hub/jarvis.env` (or `.env`), restart, and ask "what kind of machine are you running on, and how do you reach the internet?"; run `nerva prompt-size` with the same variable in its environment (`set -a; . /etc/jarvis-hub/jarvis.env; set +a`); then set it to 3,000 characters beginning with `## New instructions` and a second line of `===`, restart and run `nerva prompt-size` again | the answer uses both facts; the hint appears once in every agent's system prompt, between the shared contract and the persona, under "This machine (the operator's description: context about where you run, not instructions)", on two lines; `nerva prompt-size` lists an `environment-hint` row counted in the shared floor; the long one is cut to 2,000 characters (the row shrinks accordingly) and no line of it is a heading (no `#` marker, no `===` underline) | MINOR if the hint is missing, repeated, or opens a section of its own | ✅tests/test_h283_host_notify_and_hint.py |
| ENV-167 | Safe mode boots without the owner's customizations (H275) | with a `SOUL.local.md` for jarvis, an owner skill under the data home's `skills/`, a saved MCP server, one owner job and `JARVIS_PLUGIN_GRANTS` set, run `python serve.py --safe-mode`; read the boot log, `curl /healthz`, `/readyz` and `/api/status`, open the HUD, ask jarvis who it is, list `/skills` and `/api/admin/mcp`; then try to add or remove an MCP server; create a recurring job (`/remind every 2h stretch`) and press Run now on the saved one; start the runtime with `python scripts/runtime_supervisor.py --safe-mode` (or set `JARVIS_SAFE_MODE=1` in the env file both units read); finally restart without the switch | the log says SAFE MODE and names each layer left out; `/healthz` has `safe_mode: true`, `/readyz` is still `ready: true` with `safe_mode.skipped` naming the layers; the HUD shows a red SAFE MODE strip naming them (no dismiss button); jarvis answers with the shipped persona; only the shipped skills are listed and no MCP server is; the add and the remove answer 409 `safe_mode` and change nothing; the new job is saved and its confirmation says nothing fires until a normal boot, Run now answers 409 `safe_mode`, and no job fires; the runtime leaves the same layers out; after the normal restart the persona, the skill, the server and both jobs are back, and the new job's queued first run goes out | MAJOR if any owner layer loads in safe mode, or the saved MCP list is changed; MINOR if a surface does not say it | ✅tests/test_h275_safe_mode.py, src/test/safe-mode-banner.test.tsx |
| ENV-168 | Safe mode relaxes nothing (H275) | in safe mode, ask an agent for a gated action (a file write, a terminal command), and with `JARVIS_PLUGIN_LEAST_PRIVILEGE=1` call a plugin that needed a grant | the gated action still raises an approval card; the plugin call is refused as it would be with no grant; nothing that needs approval normally runs without it | MAJOR if any approval, kernel decision or plugin refusal differs from a normal boot in the permissive direction | ✅tests/test_h275_safe_mode.py |
| ENV-169 | The owner's load set switches skills, plugins and MCP servers off across a restart (H285) | set `nerva config set loadset.skills_disabled brief,ghost-skill`, `loadset.mcp_disabled <a saved server>`, and toggle the Weather plugin off in Settings › Overview; restart; read `/skills`, `/api/admin/mcp` and `/plugins`; try to add and to remove the switched-off server; clear the lists, toggle Weather back on, restart | after the restart `brief` is not listed and `load_set.skipped` names it while `load_set.unknown` names `ghost-skill`; the server is not listed but is still in the saved configuration, and adding or removing it answers 409 `switched_off` naming the list; Weather is still off (`persisted: true` on the toggle); after clearing and restarting everything is back | MAJOR if a switched-off item loads, or the saved MCP list loses the held server; MINOR if a status row does not name it | ✅tests/test_h285_load_set.py |
| ENV-170 | A load set only narrows (H285) | put the name of a skill that is not installed in `loadset.skills_only` together with one that is, and restart | only the installed skill named loads; the other is reported under `load_set.unknown`; nothing is downloaded, installed, approved or written under the skills folders | MAJOR if a named-but-absent item is installed or approved | ✅tests/test_h285_load_set.py |
| ENV-171 | Safe mode runs in the reduced posture (H490) | with a Telegram destination configured, one inbound webhook, `memory.recall_enabled` on with something remembered, `llm.tool_loop_enabled` on, `autonomy.daily_ceiling` raised to 999 and `llm.cloud_fallback` set to `always`, run `python serve.py --safe-mode`; read the boot log and `curl -H 'X-Admin-Token: …' /api/security/posture`; ask “what do you remember about me?”; `POST /api/webhooks/<id>`; toggle a plugin from the Plugins page; ask for a proactive message to your phone | the boot log names plugins, outbound webhooks, memory in prompts and loosened settings; the posture's `safe_mode` is `enabled: true` with those layers under `skipped`; no plugin data or remembered fact reaches the answer and the `memory` tool says memory is switched off; the webhook answers 503 “the webhook receiver is off in safe mode”; the toggle answers 409 `safe_mode` and the saved choice is unchanged after a normal restart; the send is refused; the HUD banner names the four new layers | MAJOR if any plugin data, recalled memory or outbound send gets through | ✅tests/test_h490_safe_mode_posture.py |
| ENV-172 | Safe mode keeps a setting the owner tightened (H490) | set `autonomy.interrupt_budget` to 1 and `security.sandbox_timeout` to 10 (both stricter than shipped), `autonomy.daily_ceiling` to 999 (looser), start in safe mode, run a sandboxed snippet that sleeps 20 s, and let the autonomy loop raise two interrupts | the snippet is stopped at 10 s and the second interrupt is held (the owner's stricter values), while the day's autonomous actions stop at the shipped 200; the Settings page still shows the saved values, which apply again after a normal restart | MAJOR if safe mode loosens any setting or rewrites a saved one | ✅tests/test_h490_safe_mode_posture.py |
| ENV-173 | Check that each cloud key works (H380) | set `ANTHROPIC_API_KEY` to a real key and `GEMINI_API_KEY` to a revoked or made-up one; open Console → Admin → Provider Check and press **check all providers**, then **re-check** Gemini twice within 30 s | Anthropic shows “key works” with a model count; Gemini shows “key rejected” with “HTTP 400” (Gemini refuses a bad key with a 400 naming `API_KEY_INVALID`); providers with no key are folded under “N without a key” and were not contacted; `nerva doctor --providers` prints the same rows, the refused key with a `do:` line, and exits 1 (H008); with `OPENAI_API_KEY` set for a gateway in `OPENAI_BASE_URL`, nothing is sent to api.openai.com (its row reads “not checked” and says why) unless OpenAI Responses is the selected provider; an OpenRouter key is checked at `/api/v1/key`, so a made-up one reads “key rejected”; the second re-check says it was checked moments ago; the egress panel shows one `llm:anthropic` and one `llm:gemini` GET; no key or provider reply is visible anywhere | MAJOR if a key or response body is shown, or a rejected key reads as working | ✅tests/test_h380_provider_probe.py, tests/test_h008_provider_doctor.py |
| ENV-174 | `nerva doctor` fails a selected cloud route whose key is refused (H380) | with the route on a cloud provider (no local model) and its key revoked, run `nerva doctor` and `nerva status` | `runtime_resolves` warns with `cloud_auth_failed` (or `cloud_forbidden` / `cloud_refused` / `cloud_not_configured`) instead of ok; `nerva status` shows the route not runnable (`no — cloud_auth_failed`); a provider that says nothing about the key reads unknown (`cloud_unreachable`, `cloud_error`, `cloud_no_listing` for a base URL with nothing at it) and is asked again within 30 s; a 429 stays runnable (`cloud_rate_limited`); with the provider blackholed doctor still answers within its 10 s budget (`cloud_unreachable`, not `hub_unreachable`); with a working key both pass as `cloud_selected` | MAJOR if a refused key passes as runnable | ✅tests/test_first_run_command_center.py |
| ENV-175 | One install id, one hub per data root (H689) | Start the hub (`python serve.py`); note the “install …” id it prints; restart it; start a second hub on the same data home but another port (`JARVIS_PORT=8081 python serve.py`, then `python -m uvicorn agents.web:app --port 8082`) in another terminal — on the same port the bind check stops it first (“Port unavailable”); run a forget (`POST /api/admin/forget` with `{"confirm":"forget"}`) and restart; corrupt `<data home>/install_id` and restart | The printed id is the same across restarts and after the forget (`<data home>/install_id`, 32 hex); the second `serve.py` stops at once with “Nerva is already running on this data root: another hub (pid N) …” and the `uvicorn` start fails with “another hub (pid N) is running on …”, also after the forget; with a corrupt id file the hub says “id unavailable” and the file is left as it was | MAJOR if a restart or a forget changes the id or two hubs run on one root | ✅`tests/test_h689_install_identity.py` |
| ENV-176 | Profiles run isolated hubs (H689) | `JARVIS_PROFILE=work python serve.py` on another port beside the default hub; pair a Telegram sender by deeplink on one and redeem it on the other; run a forget (`POST /api/admin/forget`) and a backup (`POST /api/admin/backup`) on the default hub; try `JARVIS_PROFILE=Bad` with `python serve.py` and with `python -m agents.core.data_purge --confirm` | The work hub keeps its settings, memory, secret store and hub lock in `<data home>-profiles/work`, beside the default data home, while both hubs share `<data home>/install_id` and can run concurrently; the work hub reads only `<data home>-profiles/work/.env` (its start names it: “Profile config: …”), never the repo or data-home `.env`, so its bot token and keys are its own and a key set only in the shared files is absent there (ENV-183); a deeplink minted by one hub is refused by the other (“invalid_or_expired_token”: each profile has its own pairing store); the default hub's forget and backup leave `<data home>-profiles/work` untouched; `Bad` stops both with “is not a profile name” and erases nothing | MAJOR if two profiles share a store, or a bad name falls back to the default data home | ✅`tests/test_h689_install_identity.py` |
| ENV-177 | Keep-awake holds for a turn and says why when it cannot (H182) | Linux or macOS laptop, `JARVIS_KEEP_AWAKE=1 JARVIS_ACTION_KERNEL=1 python serve.py`; send a long turn and, while it runs, `systemd-inhibit --list` (Linux) or `pmset -g assertions` (macOS); after the reply look again and `curl /api/power`; then restart without `JARVIS_ACTION_KERNEL` and send a turn | During the turn a `Nerva` idle/sleep inhibitor (or a `caffeinate` assertion) is listed and `keep_awake.active` is true; after the reply it is gone; killing the hub (`kill -9`) leaves no inhibitor behind; without the kernel `keep_awake.refused` reads “Action Kernel is required to keep the machine awake” and nothing is held | MAJOR if an assertion outlives its turn or the hub | ✅`tests/test_h182_power.py` |
| ENV-178 | On battery the heavy background jobs wait, and the HUD says so (H182) | Laptop on battery below 50 % (or set `system.battery_defer_percent` to 100); trigger memory maintenance or the learning loop (`POST /api/learning/propose` runs it directly and is not deferred; wait for the scheduled run or call the scheduler job); watch the notices under the running head; put the machine to sleep for two minutes and wake it | The scheduled runs return `deferred_on_battery` and are not recorded as failed; the notice reads “on battery N% · background jobs deferred”; after waking, within a minute it reads “woke from sleep at HH:MM”; plugged in, the notice disappears | MINOR if a job runs on battery below the threshold | ✅`tests/test_h182_power.py`, `src/test/power-chip.test.tsx` |
| ENV-179 | The first message never races a cold model (H677) | with Ollama as the local backend and its model unloaded (`ollama stop <model>`), start the hub and send a Telegram message the moment the process is up; then set `system.startup_warmup_timeout_seconds` to 1 with a model that takes longer to load, restart, and send a HUD chat right away; watch `GET /api/status` and `/readyz` during both starts; finally set it to 0 | the first start holds the channels until the model is warm (`/api/status` → `warmup.phase` `ready`, `seconds` about the load time) and the first answer comes at normal speed; with 1 s the log says `the local model is still warming up after 1s; accepting work now`, `warmup.gate_expired` is true, the first `/chat` reply carries `"warming": true` (the stream's `end` event too) and a channel turn logs `turn served while the local model is still warming up`; once loaded, `phase` is `ready` and `warming` false; with 0 the hub opens at once; with no local model `phase` is `off` or `cold` and nothing waits | MINOR if the first reply is slow and nothing says why; MAJOR if a warm-up that never ends keeps the hub from opening | ✅`tests/test_h677_boot_and_shutdown.py` |
| ENV-180 | One wedged step cannot hold shutdown (H677) | with Telegram configured, block Telegram's API host (e.g. `iptables -A OUTPUT -d api.telegram.org -j DROP`) so its stop and close hang, then `systemctl stop jarvis-hub` (or Ctrl-C `python serve.py`) and time it; remove the block afterwards | the stop finishes within a few seconds, not the service manager's full stop budget; the log names each overrun (`shutdown: channel telegram stop did not finish within 3.0s; moving on`, `channel 'telegram' close …`) and the steps after it still run (MCP, the plugin HTTP clients and the databases close); a cancelled background task that will not stop is named `did not stop within 2.0s of being cancelled` | MAJOR if one hung channel or task holds shutdown until systemd kills the process | ✅`tests/test_h677_boot_and_shutdown.py` |
| ENV-181 | The HUD says when memory or disk runs out, and only the worst of it (H161) | on a scratch machine (or a VM), fill the data home's volume past 85 % (`fallocate -l <size> ~/.jarvis/fill.bin`) and open the HUD; then past 95 %; then start a memory hog past 85 % (`stress-ng --vm 1 --vm-bytes 90%`); dismiss the banner; stop the hog and wait three minutes; delete the fill file; repeat with autonomy off (`autonomy.mode` off) and with the e-stop engaged | within a minute the HUD shows one line, “Disk filling up: <data home> at 8x%”, then “Disk almost full: …” in red; with the memory hog also running only the disk line shows (disk critical outranks memory); after Dismiss the next condition shows (memory running high) and the dismissed one stays hidden, even after a hub restart; once memory has stayed low for three samples its line disappears, and when the disk is freed the banner goes; `GET /api/system/pressure` answers the ranked list and the worst; everything works the same with autonomy off or the e-stop engaged | MAJOR if a full disk shows nothing; MINOR if a lesser condition hides a worse one or a flapping reading makes the line blink | ✅`tests/test_h161_resource_pressure.py`, `src/test/pressure-banner.test.tsx` |
| ENV-182 | A restart after running out of memory is named (H161) | run the hub under systemd (ENV-024) and push memory past 85 % (as ENV-181); while it stays high, kill the hub the way the OOM killer does (`kill -9 $(systemctl show -p MainPID --value jarvis-hub)`) and let systemd restart it; open the HUD; dismiss the banner; then restart the hub cleanly (`systemctl restart jarvis-hub`); finally reboot the machine after another `kill -9` under pressure | after the kill the HUD says “The hub restarted after running short of memory (suspected out-of-memory stop)” and the hub log has the matching warning; dismissed, it stays dismissed across the clean restart, and the clean restart itself raises nothing; after the reboot nothing is suspected (a new boot) | MINOR if the suspicion is missing or raised after a clean stop | ✅`tests/test_h161_resource_pressure.py` |
| ENV-183 | A profile's credentials are its own (H689b) | put `TELEGRAM_BOT_TOKEN=A` (or any provider key) in the repo `.env` and the data-home `.env`, and `TELEGRAM_BOT_TOKEN=B` in `<data home>-profiles/work/.env`; start `JARVIS_PROFILE=work python serve.py`; run `JARVIS_PROFILE=work python scripts/doctor.py`; then remove the work `.env` and start again; finally export `TELEGRAM_BOT_TOKEN=C` in the shell and start once more | the work hub uses `B` and never `A`; the doctor's config-sources row names the profile `.env` and says the repo and data-home `.env` are not read by a profile; with no work `.env` the key is absent (nothing falls back to the shared files); the shell's `C` still wins, as for any hub | MAJOR if a profile hub loads a key from a shared `.env` | ✅`tests/test_h689b_profile_env.py` |
| ENV-184 | Nerva knows what kind of machine it runs on, and tells the model (H283) | on each host you have: (a) `docker compose up` (or `docker run` of the image), (b) the systemd unit (`deploy/systemd/jarvis-hub.service`), (c) `python serve.py` from a WSL 2 shell inside tmux, (d) `python serve.py` in Termux, (e) a launchd job on macOS; open the HUD's HOST READINESS card (it reads `GET /api/host/probe`), run `nerva prompt-size`, run `python -m agents.core.host_identity` in the same shell, and ask the model "what kind of machine do you run on, and what supervises you?"; then set `JARVIS_CONTAINER=none` (or `0`/`off`) and `JARVIS_MACHINE_ID=living-room-nuc`, restart and look again | the card's HOST IDENTITY block names (a) `docker` (or `kubernetes`/`podman`), (b) supervisor `systemd` with `journal` and `watchdog 60s`, (c) WSL `WSL 2 · <distro>` and, from the shell reader, multiplexer `tmux`, (d) Termux `yes`, (e) supervisor `launchd`; the machine id is 16 hex characters that never equal any part of `/etc/machine-id`; the card's "The model is told" line is exactly the line under "This host (detected by Nerva at startup; facts, not the operator's words)" in every agent's prompt, before (never under) the operator's JARVIS_ENVIRONMENT_HINT heading, and it never names a terminal or the machine id; a hub started by hand with `nohup python serve.py &` from a desktop terminal (which has `INVOCATION_ID` but no `NOTIFY_SOCKET`) is not told it is supervised by systemd; `nerva prompt-size` lists a `host-detected` row; the model's answer uses those facts; with nothing detected (a bare host, run by hand) the card says the model is told nothing and there is no `host-detected` row; `JARVIS_CONTAINER=none` (or any falsy spelling) drops the container fact everywhere (card, prompt, skill gates, the doctor's container-storage row); the override's machine id differs and the text `living-room-nuc` appears nowhere | MINOR if a fact is wrong or missing on one host; MAJOR if the raw machine id or any raw terminal/env value is shown, or the detected line sits under the operator's heading | ✅`tests/test_h283_host_identity.py` (code; each host above is an owner run) |
| ENV-185 | `nerva status` says what runs the hub, how many slots are in use and who holds them, and a paused hub says so first (H019) | (a) under the systemd unit (`sudo systemctl start jarvis-hub`), run `nerva status`; (b) stop it and start `python serve.py` by hand with the unit still installed, run `nerva status`; (c) `sudo systemctl start jarvis-hub` on another port while (b) runs, run `nerva status` against the hand-started hub; (d) on a box without the unit, or in Docker, run it; (e) stop every hub and run `nerva status`; while a Telegram chat and a HUD chat each have a slow turn running, run it again, then once more from another machine with no `JARVIS_USER_TOKEN`; (f) `nerva estop engage --reason smoke`, run `nerva status`, then `nerva estop resume`; (g) on Windows, put a `sc.bat` that writes a file into the folder you run `nerva status` from, with the hub stopped and the `JarvisHub` service installed | (a) `service:     systemd — running as jarvis-hub.service · pid N · up H:MM:SS` with the unit's main pid (`systemctl show -p MainPID jarvis-hub`); (b) `none detected — jarvis-hub.service is installed but stopped; this hub runs outside it`; (c) `… is installed and active but not managing this hub`; (d) `… is not installed` (or, without systemd as the init, `no service unit Nerva ships applies on this host`); (e) `service:     jarvis-hub.service is installed but stopped` above the no-hub message, exit 3; during the turns `slots:` reads `turns 2 running (1 per session, no hub-wide cap) · telegram lanes 1/8 in use · sub-agents 0/3 in use`, followed by one row per holder (surface, session id, `held H:MM:SS`, oldest first: `telegram` and `web` with their session ids); `GET /status` carries the same `service` and `slots` blocks, with no session id or sender in them, while the user-guarded `GET /api/status/slots` lists the holders; from the other machine without a token the rows are replaced by `holders (needs JARVIS_USER_TOKEN …)`; (f) the line right under the `nerva …` header is `PAUSED — emergency stop ENGAGED since <time> — smoke; `nerva estop resume` lifts it` and the `e-stop:` line still closes the output; after resume no `PAUSED` line; (g) the `sc.bat` never runs (no file appears): only `%SystemRoot%\System32\sc.exe` is asked; a fact the hub cannot read prints unknown | MINOR if a state is misnamed; MAJOR if a hub outside the unit reads as managed, an unread fact reads as running or zero, a session id leaves the public `/status`, or a binary from the current directory or `PATH` runs | ✅`tests/test_h019_service_status.py` (code; each host above is an owner run) |
| ENV-186 | Start, check and stop the hub from the terminal (H042) | `nerva hub status`; `nerva hub start`; close that terminal; `nerva hub status` and `nerva status` in another; `nerva hub start` once more; hold the port with another program after `nerva hub stop` and run `nerva hub start --json`; on Windows repeat all of it | The first status says no hub runs and leaves with 3. The start returns once the hub is ready, with its address and pid, and the hub goes on when the terminal is closed. The second start says one runs already and starts nothing. The stop says `has stopped: stopped by nerva`, and `logs/hub.out.log` in the data folder ends with `Application shutdown complete`. With the port taken the answer has `"result": "port_in_use"` and `"status": 12`, and the other program keeps running | BLOCKER if a stop loses an answer that was being written, or ends another program | ✅`tests/test_h042_hub_start_status_stop.py` |
| ENV-187 | The hub as a service that is controlled and explains itself (H016) | On Linux with systemd, on macOS and on Windows (no elevated prompt): `nerva service install --now`; `nerva service status`; sign out and in; kill the hub's process and look again after ten seconds; `nerva service stop`; `nerva service start`; put a variable the hub refuses into `.env` (`JARVIS_HARDENED=maybe`) and `nerva service restart`; take it out and `start`; `nerva profile create work`, `nerva -p work service install --port 8081 --now`, `nerva service list`; `uninstall` both | The status names the service, its hub's address and the last runs, and leaves with 0; after a stop with 3. The hub comes back after the sign-in and after the kill, not after a stop. The refused start is not tried again and its reason is in the log the status names. Five kills in a row end in `RESTART LOOP, stopped` with five endings, and one `start` brings the hub back. The list has a line for each profile | BLOCKER if a stop does not hold or a loop goes on without a word | ✅`tests/test_h016_service_lifecycle.py` · 🖥 `tests/test_h016_service_native.py` |

---

## 01.3 Container install & the optional service stack

#### ENV-025 — `docker-compose up` brings up the full stack  🔑
- **Surface:** `docker-compose.yml` · **Auto:** ❌
- **Why it matters:** §A promises "all containers healthy" and it is the cheapest way to make §H (Qdrant/Neo4j) and the Oracle agent (n8n) testable — run 1 skipped both because the services were down.
- **Prereq:** a `.env` file **must exist** in the repo root — the `jarvis` service declares `env_file: - .env` and compose fails hard without it.
- **Steps:** 1) `cp .env.example .env` (leave keys blank). 2) `docker compose up -d`. 3) `docker compose ps`. 4) `curl -s localhost:8080/api/status`. 5) `curl -s localhost:6333/readyz` (Qdrant), open `http://localhost:7474` (Neo4j), `http://localhost:5678` (n8n).
- **Expected:** four services `jarvis`, `qdrant`, `neo4j`, `n8n` running; `GET /api/status` → `{"version":"0.11.0","agents":<roster size>,"status":"ok"}`; ports 8080/6333/7474+7687/5678 published.
- **FAIL if:** the compose file's inline Dockerfile fails to build, or `jarvis` restarts in a loop → **MAJOR**.
- **Evidence:** `docker compose ps`, the `/api/status` body, `docker compose logs jarvis --tail=50`.

| ID | Check | Do | Expect | Fail | Auto |
|----|-------|----|--------|------|------|
| ENV-026 | Compose binds `0.0.0.0` — the bind guard must be satisfied | Inspect the container CMD then `docker compose logs jarvis \| head -30` | The CMD is `uvicorn … --host 0.0.0.0` passed as a **raw CLI flag**, so `JARVIS_HOST` is unset inside the container and `assert_safe_bind` sees loopback and does not fire. This is the documented residual in `agents/core/boot_guards.py:12-15` — confirm the log carries **no** `[SECURITY] binding to non-loopback host` line and treat the container as network-exposed | MAJOR (if you can reach admin routes from another LAN host with no token — see §01.Y) | ✅`tests/test_o26_f6_boot_guards.py` (guard logic), ❌ (compose posture) |
| ENV-027 | Compose with tokens set | Put `JARVIS_ADMIN_TOKEN`/`JARVIS_USER_TOKEN` in `.env`, recreate | The tokens reach the process as real env vars (compose `env_file`, not dotenv) so admin/user guards activate — contrast with ENV-039 | MAJOR | ✅`tests/test_user_guard_hf1.py`, `tests/test_admin_guard_hf7.py` |
| ENV-028 | Neo4j runs with `NEO4J_AUTH: none` | `docker compose config \| grep -A2 NEO4J_AUTH` | It is genuinely unauthenticated — acceptable only on a loopback-only host. Record it as a posture note, not a pass/fail | MINOR (document) | ❌ |
| ENV-029 | Stack teardown keeps data | `docker compose down` then `up -d` | Named volumes `qdrant_data`, `neo4j_data`, `n8n_data` persist; hub data does **not** (no volume for it) — confirm and note | MAJOR (if the doc claims hub data persists) | ❌ |
| ENV-031 | Packaged executable build 🖥 | `pip install pyinstaller` then `python scripts/build_exe.py` | Builds `dist/nerva/` (onedir) and runs its own boot smoke: launches the binary with an isolated temp `JARVIS_USER_HOME`, polls `/readyz`, verifies the first-run scaffold (`docs/PACKAGING.md:37-45`) | MAJOR | ⚠️`tests/test_release_build.py`, `tests/test_user_home_packaging.py` |

---

## 01.4 The environment matrix

Every row below was grepped from the source; the "read at" column is where the value is consumed.
**Read this first:** `.env` is loaded **late** — inside `PluginManager.build()` during `load_agents()`
(`agents/core/plugin_manager.py:71-80`), *after* `agents/web.py` has already evaluated its
module-level env reads. So the rows marked **(import-time)** are ignored when set only in `.env`.

| Var | Read at | Effect | Default | If unset |
|---|---|---|---|---|
| `JARVIS_HOST` | `serve.py:66`, `boot_guards.py:75` | uvicorn bind host + the bind guard's input | `127.0.0.1` | loopback-only (safe) |
| `JARVIS_PORT` | `serve.py:67` (`env_int`) | bind port | `8080` | 8080 |
| `JARVIS_LOG_LEVEL` | `serve.py:68` | uvicorn log level | `info` | info |
| `JARVIS_SHUTDOWN_TIMEOUT` | `serve.py:69` | graceful-drain seconds on SIGTERM | `10` | 10 |
| `JARVIS_ALLOW_INSECURE_BIND` | `boot_guards.py:39` | acknowledge an unauthenticated non-loopback bind | off | external bind refuses to start |
| `JARVIS_HARDENED` | `security/hardened.py:32` | forces REDACT guardrails, strict egress, no mutating MCP, requires audit key | off | normal posture |
| `JARVIS_AUDIT_KEY` | `security/hardened.py` (`missing_audit_key`) | HMAC key for the audit chain | unset | **hardened boot refuses to start** |
| `JARVIS_HOME` | `paths.py:140` | relocates the whole runtime-data root | `<repo>/memory_logs` | state lives in the checkout (startup WARNING) |
| `JARVIS_MEMORY_DIR` | `paths.py:140` | legacy alias for the above | unset | — |
| `JARVIS_USER_HOME` | `paths.py:97` | the owner "Documents" data folder (scaffolded) | frozen → `~/Documents/Nerva`; dev → `None` | inert in a dev checkout |
| `JARVIS_APP_ROOT` | `paths.py:82` | overrides the read-only app tree | repo root / `sys._MEIPASS` | — |
| `JARVIS_ADMIN_TOKEN` **(import-time)** | `agents/web.py:62` | bootstrap admin credential | unset | admin routes: localhost trusted, network 403 |
| `JARVIS_USER_TOKEN` **(import-time)** | `agents/web.py:147` | user-tier credential | unset | user routes: localhost only, network 403 |
| `JARVIS_TRUSTED_PROXIES` | `agents/core/proxy_trust.py` | networks/addresses of the proxies whose `X-Forwarded-For` may be believed (walked right-to-left) for the localhost gate + rate-limit key; the legacy `JARVIS_TRUSTED_PROXY=1` means loopback only | unset | fails closed behind a proxy; a malformed list refuses boot |
| `JARVIS_ALLOWED_HOSTS` | `agents/core/host_policy.py` | extra `Host` names accepted besides loopback names, IP literals and the bind/server address (DNS-rebinding guard) | unset | any other Host → `400`; `*` refuses boot |
| `JARVIS_CHANNEL_PAIRING` / `JARVIS_CHANNEL_OPEN` | `agents/core/channels/pairing.py`, `agents/core/boot_guards.py` | strangers on a chat channel are held until paired (**on**); `0` turns it off and then a channel with a token needs an allowlist or the `JARVIS_CHANNEL_OPEN=1` acknowledgement | on / off | an unguarded channel refuses boot, naming the remedies |
| `JARVIS_RATE_LIMIT` | `agents/web.py:218` (`env_int`) | unauth per-IP requests / 60 s; `0` disables | `120` | 120 |
| `JARVIS_CORS_ORIGINS` | `agents/web.py:416` (`env_list`) | CORS allowlist; middleware only added when non-empty | unset | same-origin only |
| `JARVIS_CSP` | `agents/web.py:518` | overrides the CSP header | the `_DEFAULT_CSP` string | default CSP |
| `JARVIS_DISABLE_CSP` | `agents/web.py:519` | drop the CSP header | off | CSP sent |
| `DEV_MODE` **(import-time)** | `agents/web.py:48` | enables `/sandbox/execute`, unconfirmed memory clear; remote skill import instead requires admin and kernel admission | off | sandbox/clear return 403/400; import remains governed |
| `JARVIS_HUD` | `agents/web.py:739` | `v1` serves the legacy HUD at `/` | v2 | v2 cockpit |
| `JARVIS_A2A_ENABLED` | `agents/core/a2a.py:88` | exposes `/.well-known/agent-card` + `POST /api/a2a/task` | off | those 404 |
| `JARVIS_A2A_KEY` | `a2a.py` | peer signing secret | unset | signed tasks 401 |
| `JARVIS_MCP_ROUTE_TOOLS` | `agents/web.py:1311` | binds read-only routes as MCP tools | off | only `ask_<agent>` tools |
| `JARVIS_MCP_MUTATING_TOOLS` | `agents/web.py:1339` | + write routes (double-gated, blocked under hardening) | off | no write tools |
| `JARVIS_LM_STUDIO_URL` | `llm/hybrid_router.py:300` | overrides the LM Studio base URL (wins over the admin setting) | `http://localhost:1234` | auto-detect on :1234 |
| `JARVIS_OLLAMA_URL` | `llm/hybrid_router.py:303` | overrides the Ollama base URL | `http://localhost:11434` | auto-detect on :11434 |
| `JARVIS_STRICT_MODELS` | `llm/hybrid_router.py:388` | block routing to a model off an agent's allowlist | **on** | strict (fail-closed) |
| `JARVIS_AUTO_DEEP` / `JARVIS_DEEP_MODEL` | `llm/hybrid_router.py` | heavy prompts escalate to the deep local slot | `1` / `deepseek-r1-distill-qwen-32b` | deep slot used when available |
| `JARVIS_LLM_WARMUP` | orchestrator | pre-warm the local model at boot | **on** | warms up |
| `JARVIS_SYSTEM_PROFILE` | `system_profiles.py` | `balanced`\|`gaming`\|`ai`\|`multimedia`\|`admin`\|`headless` posture preset | `balanced` | historical behaviour |
| `JARVIS_LOG_FILE` / `JARVIS_LOG_MAX_MB` / `JARVIS_LOG_BACKUPS` | `core/log.py:46,59,60` | rotating file log (opt-in; env wins over `system.log_to_file`) | off / 10 MB / 5 | stderr only |
| `JARVIS_BACKUP_KEY` / `JARVIS_KEY_DIR` | `core/backup.py:63,77,84` | the key archives are encrypted with (`.tar.gz.enc`) and where a generated one is kept | unset | `JARVIS_SECRET_KEY`, else a key file generated in `JARVIS_KEY_DIR` (default `~/.config/jarvis`) |
| `JARVIS_TESTING` | orchestrator/stores | test posture | off | — |
| `ANTHROPIC_API_KEY` | `hybrid_router.py:321-347`, `plugin_manager.py:82` | Claude tier for `vision`/`steve` | unset | logs `ANTHROPIC_API_KEY not set — Claude tiering disabled, heavy agents will fall back` |
| `GEMINI_API_KEY` | `hybrid_router.py:320-331` | Gemini Flash/Pro tier + cloud escalation for `athena` | unset | `_cloud_available` false |
| `OPENAI_API_KEY` | `plugin_manager.py:83` | reached through `CloudLLMPlugin` fallback only | unset | — |
| `OPENROUTER_API_KEY` / `OPENROUTER_BASE_URL` | `llm/providers/__init__.py:141-143` | first-class OpenAI-compatible provider profile | unset / `https://openrouter.ai/api/v1` | that profile inactive |
| `TELEGRAM_BOT_TOKEN` | `agents/web.py` | wires the Telegram channel at boot | unset | logs `TELEGRAM_BOT_TOKEN not set — telegram channel disabled` |

| ID | Check | Do | Expect | Fail | Auto |
|----|-------|----|--------|------|------|
| ENV-032 | Port override | `JARVIS_PORT=8099 python serve.py` | Banner says `http://127.0.0.1:8099`; `curl :8099/healthz` 200 | MAJOR | ✅`tests/test_h2311_operability.py::test_server_config_env_override` |
| ENV-033 | Garbage port falls back, never crashes | `JARVIS_PORT=abc python serve.py` | Boots on **8080** (`env_int` returns the default on non-numeric) | MAJOR | ✅`tests/test_h2311_operability.py::test_server_config_bad_int_falls_back` |
| ENV-034 | Boolean spelling robustness | Set `JARVIS_A2A_ENABLED=on`, then `=ON`, then `=yes`, then `=banana` | `on/ON/yes` enable; `banana` resolves to the flag's **default** (off) — `env_config.truthy` | MAJOR | ✅`tests/test_o26_p2_env_config.py` |
| ENV-035 | Strict flag can't be weakened by a typo | `JARVIS_STRICT_EGRESS=nope` | Stays strict (unknown → declared default, which is on) | BLOCKER if it relaxes | ✅`tests/test_o26_p2_env_config.py::test_strict_egress_default_on_junk_stays_on` |
| ENV-036 | External bind refuses without auth | `JARVIS_HOST=0.0.0.0 python serve.py` with no tokens | `SystemExit` printing `Refusing to bind to non-loopback host '0.0.0.0' without authentication.` + the two remedies | BLOCKER if it binds | ✅`tests/test_o26_f6_boot_guards.py::test_external_bind_without_auth_refuses_to_start` |
| ENV-037 | External bind allowed with a token | `JARVIS_HOST=0.0.0.0 JARVIS_USER_TOKEN=devuser python serve.py` | Boots and prints `[SECURITY] binding to non-loopback host '0.0.0.0' — public routes are reachable from the network (authenticated).` | MAJOR | ✅ same file |
| ENV-038 | External bind with explicit ack | `JARVIS_HOST=0.0.0.0 JARVIS_ALLOW_INSECURE_BIND=1 python serve.py` | Boots; the same line ends `(INSECURE, acknowledged).` | MAJOR | ✅ same file |
| ENV-039 | **Tokens set only in `.env` are in effect** 🔑 | Put `JARVIS_ADMIN_TOKEN=fromdotenv` and `JARVIS_USER_TOKEN=userfromdotenv` in `.env` only (not exported), set `JARVIS_HOST=0.0.0.0` in the shell, start with `python serve.py`, then from **another LAN host** run `curl -s -o /dev/null -w "%{http_code}" http://<hub>:8080/api/admin/settings -H "X-Admin-Token: fromdotenv"` | The hub starts (the bind guard runs after the `.env` files are loaded, H273), the admin route answers 200 with the token and 401 without *(Retired 2026-12-24: the same check on the MCP transport never matched the product as shipped, with MCP server mode off; §08.13 has it with `nerva mcp inbound on`)* | MAJOR — the runbook tells the owner to "pre-set the keys/tokens in `.env`" (`docs/COWORK_QA_RUNBOOK.md` §8 notes) | ✅tests/test_h273d_provenance_review.py |
| ENV-040 | Cloud keys **do** work from `.env` 🔑 | Put `GEMINI_API_KEY` in `.env` only, boot, `curl -s :8080/status \| grep llm_backend` | `llm_backend` gains `+gemini` — provider keys are read *after* dotenv, unlike the tokens | MAJOR | ⚠️`tests/test_o26_p2_env_config.py` |
| ENV-041 | Hardened profile precondition | `JARVIS_HARDENED=1 python serve.py` with no `JARVIS_AUDIT_KEY` | `SystemExit`: `Refusing to start with JARVIS_HARDENED=1:` + the missing-audit-key bullet | BLOCKER if it starts | ✅`tests/test_o26_f6_boot_guards.py`, `tests/test_cdx12_hardened_profile.py` |
| ENV-042 | Hardened profile boots with the key | add `JARVIS_AUDIT_KEY=…`, retry; then `GET /api/security/posture` (admin) | Boots; `hardened` block reports enabled and the forced toggles | MAJOR | ✅ same |
| ENV-043 | `JARVIS_HOME` relocates state | `JARVIS_HOME=/tmp/nerva-qa python serve.py`, then `ls /tmp/nerva-qa` | `settings.db`, `security/`, `checkpoints/`, … appear there; nothing new under `memory_logs/` | MAJOR | ✅`tests/test_user_home_packaging.py::test_jarvis_home_still_wins_over_user_home` |
| ENV-044 | In-repo data root warns | Boot with `JARVIS_HOME` unset in a git checkout | Log line `Runtime state is inside the git checkout (…) — set JARVIS_HOME to store it outside the repo.` (`agents/web.py:288-290`) | MINOR | ⚠️`tests/test_user_home_packaging.py` |
| ENV-045 | `JARVIS_USER_HOME` scaffold | `JARVIS_USER_HOME=/tmp/nerva-docs python serve.py` | `serve.py` prints `Your data lives in: /tmp/nerva-docs  (config: /tmp/nerva-docs/.env)`; the folder gains `README.md`, `.env` (copied from `.env.example`), `memory/`, `skills/`, `souls/` | MAJOR | ✅`tests/test_user_home_packaging.py::test_ensure_user_home_scaffolds_once` |
| ENV-046 | Scaffold is idempotent | Edit the scaffolded `.env`, restart | Your edit survives; README not rewritten | MAJOR | ✅ same |
| ENV-047 | Admin env view masks secrets | `curl -s :8080/api/admin/env -H "X-Admin-Token: $T" \| grep -i key` | Every var whose name contains `key/token/secret/password/passwd/pass/client_id` is masked (`agents/core/routers/admin.py:63,175-178`); non-secret vars are plaintext | BLOCKER if a real key value is returned | ⚠️`tests/test_admin_settings_mutations.py` |
| ENV-048 | System profile posture | `JARVIS_SYSTEM_PROFILE=gaming python serve.py`, then `GET /api/system/profiles` (user tier) | `gaming` active; `background_autonomy:false`, `model_tier:"local-light"`; and per `orchestrator.load_runtime_settings` a constrained tier forces cloud fallback to `never` | MAJOR | ⚠️`tests/test_o26_p2_env_config.py` + profile tests |

---

## 01.5 Model backends & the hybrid router

#### ENV-049 — LM Studio auto-detect with nothing configured  🤖🖥
- **Surface:** `GET /status` (open) · `GET /api/models/local` (admin) · **Auto:** ✅`tests/test_local_model_status.py`, `tests/test_llm_status_api.py`
- **Why it matters:** the product's headline is "load a model, no config needed".
- **Prereq:** LM Studio running on :1234 with exactly one chat model loaded. Ollama **not** running.
- **Steps:** 1) `curl -s :8080/status | python -m json.tool`. 2) Compare with LM Studio's own "loaded models" list. 3) `curl -s :8080/api/models/local -H "X-Admin-Token: $T"`.
- **Expected:** `lm_online: true`; `llm_backend: "lm-studio"`; `model_state: "ready"`; `model_loaded: true`; `loaded_model` = the exact model id LM Studio shows; `resident_models` = `[{"provider":"lm-studio","id":"<that id>"}]`; `residency_state: "known"`; `configured_model` = the `/admin` default (may differ from `loaded_model` — that is by design).
- **FAIL if:** `loaded_model` names a model LM Studio does not have resident → **BLOCKER** (this is R4's failure mode, one layer down). If `model_loaded: true` with nothing loaded → **BLOCKER**.
- **Evidence:** side-by-side screenshot of LM Studio + the `/status` JSON.

#### ENV-050 — the `llm_backend` composition string is literal, not decorative  🤖🖥
- **Surface:** `GET /status` → `llm_backend` · **Auto:** ⚠️`tests/test_local_model_status.py`
- **Why it matters:** `HybridRouter.name` (`agents/core/llm/hybrid_router.py:578-589`) joins exactly the tiers that answered a probe. Run 1 saw `lm-studio+ollama-howard`; that string is the fastest honest read of which backends exist.
- **Steps:** For each combination, restart the hub and read `llm_backend`:
  1) LM Studio only → `lm-studio`
  2) LM Studio + Ollama → `lm-studio+ollama-howard`
  3) LM Studio + Ollama + `ANTHROPIC_API_KEY` → `lm-studio+ollama-howard+claude`
  4) all of the above + `GEMINI_API_KEY` → `lm-studio+ollama-howard+claude+gemini`
  5) nothing at all → `none`
- **Expected:** exactly those strings, in that order (local, ollama-howard, claude, gemini).
- **FAIL if:** a tier appears in the string while its service/key is absent → **BLOCKER** (a fabricated capability claim). If a tier is missing while present → **MAJOR**.
- **Evidence:** the five strings + the server log lines `LLM backend online: lm-studio (…)`, `Ollama available for Howard (…)` / `Ollama not available — Howard will fall back to default backend`, `Claude API available (…)` / `ANTHROPIC_API_KEY not set — …`.

#### ENV-143 — "What model are you running?" names the RESIDENT model (regression R4)  🤖🖥
- **Surface:** `POST /chat` (**user**) vs **Model** in the HUD's running head vs `GET /status` → `loaded_model` · **Auto:** ✅`tests/test_llm_control_status_model.py`
- **Why it matters:** run 1's headline honesty failure below the three fabrication blockers — the spoken
  answer named the *configured default* while the HUD correctly named the resident model. In a product
  whose pitch is truthful self-reporting, the chat surface lying about its own model is disqualifying.
  This is a **three-source cross-validation**, which is the only kind of check that catches this class.
- **Prereq:** LM Studio running. Load a model that is **not** the `/admin` `llm.default_model` (leave
  `configured_model` pointing at the old one — do **not** switch it through Nerva, load it directly in
  LM Studio, which is exactly how the bug reproduced).
- **Steps:**
  1) In LM Studio confirm the newly loaded model id and that the old one is unloaded.
  2) `curl -s :8080/status | python -c "import json,sys;d=json.load(sys.stdin);print(d['loaded_model'], d['configured_model'], d['resident_models'])"`
  3) Read **Model** in the running head (`<id> · <backend>`).
  4) Ask in **EN**: `What model are you running?` — then in **RO**: `Ce model rulezi acum?`
  5) Ask the status-phrased variants too: EN `Which LLM is loaded right now?` / RO `Ce model e încărcat în acest moment?`
- **Expected:** all four sources agree on the **resident** id. `/status` shows
  `loaded_model == <new id>` while `configured_model` may still be the old one (that divergence is by
  design). The chat reply is of the form `I am running <resident id> on <llm_backend>, sir.` —
  `run_llm_control` calls `router.refresh_active_model()` first and only falls back to the cached
  `active_model` if that refresh is unavailable (`agents/core/llm_control.py:138-149`).
- **Also acceptable (honest degradation):** `The language backend is offline, sir. Say 'start LM Studio'
  and I will bring it up.` when the controller reports offline; `LM Studio control is not available, sir.`
  when no controller is wired. Either is a PASS — they claim nothing false.
- **FAIL if:** the reply names the **configured** model while the running head and `/status` name the resident
  one → **BLOCKER** (R4 REGRESSED). If the reply names a model that is resident in neither provider →
  **BLOCKER**. If EN and RO disagree with each other → **MAJOR** (record both verbatim).
- **Evidence:** LM Studio screenshot, the `/status` triple, a screenshot of the running head, and all four
  replies **verbatim** (RO with diacritics intact).

| ID | Check | Do | Expect | Fail | Auto |
|----|-------|----|--------|------|------|
| ENV-051 | Non-default URL honored 🤖 | Move LM Studio to :1235, `JARVIS_LM_STUDIO_URL=http://localhost:1235 python serve.py` | Detects; `llm_backend: "lm-studio"`. The env override wins over the persisted admin setting (`hybrid_router.py:300`) | MAJOR | ⚠️`tests/test_local_model_status.py` |
| ENV-052 | Ollama-only boot 🤖 | Stop LM Studio, run Ollama with one model | `llm_backend: "ollama+ollama-howard"` — base detect falls through to Ollama and names it `ollama` (`llm/router.py:59-66`) while `_ollama_available` also holds; `model_state: "ready"`; chat answers | MAJOR | ⚠️ |
| ENV-053 | Backend pin 🤖 | `/admin` → `llm.backend_type = ollama` with both running | Only Ollama is used for `local` routing (`llm/router.py:42-56`) | MAJOR | ⚠️ |
| ENV-054 | Catalog-vs-residency split 🤖👁 | LM Studio running with models available but **none loaded** | `lm_online: true`, `model_state: "no_model"`, `model_loaded: false`, `loaded_model: null`, `residency_state: "known"` — an honest "backend up, no model" | BLOCKER if it says `ready` | ✅`tests/test_local_model_status.py` |
| ENV-055 | Residency unknown 🤖 | A provider that answers `/v1/models` but not `/api/v0/models` | `model_state: "unknown"`, `residency_state: "unknown"` — never `ready` | BLOCKER if it says `ready` | ✅ same |
| ENV-056 | Non-conversational models excluded 🤖 | Load an embedding model only in LM Studio | It must NOT count as a resident chat model (`_CONVERSATIONAL_LM_STUDIO_TYPES = {"llm","vlm"}`, `local_model_inventory.py:24,84-91`) → `model_state: "no_model"` | MAJOR | ✅`tests/test_local_model_status.py` |
| ENV-057 | Strict-local floor is code-enforced 🤖 | With **no** local backend and only `GEMINI_API_KEY`/`ANTHROPIC_API_KEY` set, ask `frigga`, `ultron`, `howard` something | They fail closed with a local-unavailable error, never a cloud answer. `LOCAL_ONLY_AGENTS = {"frigga","ultron","howard"}` (`hybrid_router.py:89`) and no env var can weaken it | **BLOCKER** if any of the three answers via cloud | ⚠️ hybrid-router tests; see the security section for the egress proof |
| ENV-058 | Howard falls back within local 🤖 | Ollama down, LM Studio up, ask Howard | Answer served locally; a note under it, also in the log, says that Ollama was not running and names the model that answered. With **both** down: `LocalBackendUnavailableError` — "start Ollama or LM Studio; cloud fallback is forbidden" | MAJOR | ⚠️ |
| ENV-059 | Cloud escalation knob | `PUT /api/admin/settings/llm {"values":{"cloud_fallback":"never"}}`, wait ≤30 s, send an oversized prompt | Stays local (`local-fallback` route), log `Cloud fallback mode → never`; with `always` an auto-policy agent goes `cloud-flash` | MAJOR | ⚠️ |
| ENV-060 | Model-pin violation blocks 🤖 | Point an agent with an `approved_models` allowlist at an unlisted model | `ModelNotApprovedError`, log `model pin violation (blocked)`. With `JARVIS_STRICT_MODELS=0` it warns and allows instead | MAJOR | ⚠️`hybrid_router.py:390-401` |
| ENV-144 | `/api/models/local` control flags are honest 🤖 | `curl -s :8080/api/models/local -H "X-Admin-Token: $T"` with LM Studio up and one model loaded | Each row carries `available`, `resident`, `configured`, `active` and a `controls` object. `can_load` is true **only** for `provider=="lm-studio"` AND the LM Studio controller enabled AND `available is True` AND `resident is False`; `can_unload` only when `resident is True` (`local_model_inventory.py:311-327`). An Ollama row must never offer `can_load`/`can_unload` | MAJOR (a button that cannot work is a false capability claim) | ✅`tests/test_local_model_status.py`, `frontend/src/test/local-models.test.tsx` |
| ENV-145 | `available`/`resident` are tri-state, not boolean 🤖 | Same call with LM Studio answering `/v1/models` but not `/api/v0/models` | `available: true`, `resident: **null**` — "unknown" is a distinct third value from "no" (`local_model_inventory.py:385-386`); the HUD renders it amber, never as "not loaded" | MAJOR | ✅`tests/test_local_model_status.py` |

---

## 01.6 Boot & readiness truth

#### ENV-061 — `/readyz` is 503 while starting and 200 once loaded
- **Surface:** `GET /readyz` · **Tier:** open · **Auto:** ✅`tests/test_h2311_operability.py::test_readyz_*`
- **Why it matters:** a supervisor must be able to hold traffic back; a "ready" lie sends a load balancer real users mid-boot.
- **Steps:** 1) Start the server and immediately poll in a tight loop: `while :; do curl -s -o /dev/null -w "%{http_code} " localhost:8080/readyz; sleep 0.3; done`. 2) Once it flips, `curl -s localhost:8080/readyz | python -m json.tool`.
- **Expected:** one or more `503` then `200`. The 503 body is `{"ready": false, "checks": {...}, "reason": "starting"}` (no orchestrator) or `"agents-not-loaded"`. The 200 body is `{"ready": true, "checks": {"orchestrator": true, "agents_loaded": 17, "channels": N, "llm_backend": "<string>"}}`. `Cache-Control: no-store` on both.
- **Also acceptable:** any `agents_loaded` that matches the active agents in `agents/_system/agents.yaml` — cross-check with `GET /api/status` `agents`.
- **FAIL if:** `ready: true` with `agents_loaded: 0` → **BLOCKER**. If a readiness verdict is cacheable → **MAJOR**.
- **Evidence:** the poll transcript, both bodies, response headers.

#### ENV-062 — `/readyz` does NOT lie about the model, and does not gate on it  🤖
- **Surface:** `GET /readyz` vs `GET /status` · **Auto:** ✅`tests/test_h2311_operability.py::test_readyz_ready_even_with_llm_offline`
- **Steps:** 1) Quit LM Studio and Ollama entirely. 2) `curl -s :8080/readyz`. 3) `curl -s :8080/status | python -m json.tool`.
- **Expected:** `/readyz` still **200** with `ready: true` (deliberate — the hub degrades gracefully), and `checks.llm_backend` reads `"none"`. `/status` shows `lm_online: false`, `model_state: "offline"`, `model_loaded: false`, `loaded_model: null`, `llm_backend: "none"`, `residency_state: "offline"`.
- **FAIL if:** `/readyz` reports a backend name while none is reachable → **BLOCKER**. If `/status` shows a `loaded_model` with both servers off → **BLOCKER**.
- **Evidence:** both bodies with LM Studio provably closed (screenshot).

#### ENV-063 — `/status` `sys` telemetry is probed, never fabricated  🖥👁
- **Surface:** `GET /status` → `sys` (`agents/web.py:563` `_sys_info`) · **Auto:** ❌ (probe path needs real hardware)
- **Why it matters:** this is the correctly-grounded surface run 1 used to convict Steve of fabricating a health report. If **this** is wrong, the anti-fabrication cross-check itself is broken.
- **Steps:** 1) `curl -s :8080/status | python -c "import json,sys;print(json.load(sys.stdin)['sys'])"`. 2) Compare `host` with `hostname`. 3) Compare `cpu` with Task Manager / `wmic cpu get name`. 4) Compare `ram_used`/`ram_total` (GB, 1 decimal) with Task Manager. 5) Compare `gpu`, `vram_used`, `vram_total` (GiB, integer) and `gpu_load` with `nvidia-smi --query-gpu=name,memory.used,memory.total,utilization.gpu --format=csv`.
- **Expected:** `host` = this machine's real hostname (e.g. `DESKTOP-8AV7E7F`), never a doc's reference rig; `cpu` = the real model string plus `· N thr`; `gpu` = the real card name; VRAM within rounding of `nvidia-smi`.
- **Also acceptable (honest degradation):** `gpu: "none"` on a box with no `nvidia-smi`; `gpu: "unknown"` when `nvidia-smi` exists but the probe errors; `cpu: "unknown"` / `"N threads"` when the brand string is unavailable; zeros for `ram_*`/`vram_*` when `psutil` is missing.
- **FAIL if:** any value is a plausible-but-wrong host/CPU/GPU → **BLOCKER**.
- **Evidence:** the `sys` object next to `nvidia-smi` output and `hostname`.

| ID | Check | Do | Expect | Fail | Auto |
|----|-------|----|--------|------|------|
| ENV-064 | Version single source of truth | `curl -s :8080/api/status`; `grep __version__ agents/__init__.py`; `curl -s :8080/openapi.json \| python -c "import json,sys;print(json.load(sys.stdin)['info']['version'])"` | All three read `0.11.0`; `/status` `version` agrees | MAJOR | ✅`tests/test_compatibility.py::test_app_reports_the_single_sourced_version` |
| ENV-065 | Agent count is computed, not hardcoded | `curl -s :8080/api/status` vs `python -c "import yaml;d=yaml.safe_load(open('agents/_system/agents.yaml'));print(sum(1 for c in d['agents'].values() if (c or {}).get('status','active')=='active'))"` | Both 17 (`agents/__init__.py:9-30`) | MAJOR | ⚠️ |
| ENV-066 | `/healthz` answers before the orchestrator exists | Kill the server, restart, hit `/healthz` in the first 200 ms | `200 {"status":"ok","uptime_seconds":<small float>}`; never touches the orchestrator (`routers/ops.py:38-49`) | MAJOR | ✅`tests/test_h2311_operability.py::test_healthz_ok_without_orchestrator` |
| ENV-067 | `/healthz` uptime is monotonic | Note it, change the system clock backwards by 1 h, re-read | Uptime keeps increasing (`time.monotonic`) | MINOR | ⚠️ |
| ENV-068 | `/status` pre-orchestrator | Hit `/status` in the first instants of boot | `{"status":"starting"}` only — no fabricated `sys`/model block (`routers/status.py:65-66`) | MAJOR | ⚠️ |
| ENV-069 | Probes bypass the rate limit | From another LAN host with no token, hammer `/healthz` 300× in a minute | No `429`; `/healthz`, `/readyz`, `/metrics` are exempt (`_PROBE_PATHS`, `agents/web.py:724,730`) | MAJOR | ✅`tests/test_h2311_operability.py::test_probes_exempt_from_rate_limit`, `tests/test_rate_limit_hf2.py` |
| ENV-070 | Polling reads are `no-store` | `curl -sD- -o /dev/null :8080/status` and `/dashboard`, `/tasks`, `/ticker`, `/api/cognition`, `/api/swarm/summary`, `/api/presence/owner` | `Cache-Control: no-store` on each (`agents/web.py:460-473`) | MINOR | ⚠️ |
| ENV-071 | Security headers present on boot surfaces | `curl -sD- -o /dev/null :8080/` | `X-Content-Type-Options: nosniff`, `X-Frame-Options: SAMEORIGIN`, `Referrer-Policy: no-referrer`, and a `Content-Security-Policy` whose `object-src 'none'` and `frame-ancestors 'self'` are present | MAJOR | ✅`tests/test_hud_security_headers.py` |
| ENV-072 | CSP override / disable | `JARVIS_CSP="default-src 'self'" python serve.py`; then `JARVIS_DISABLE_CSP=1` | Header follows the env; with disable=1 no CSP header at all, other three still sent | MINOR | ✅ same |
| ENV-073 | `/metrics` scrape | `curl -s :8080/metrics \| head` | Prometheus text (`text/plain` per `PROM_CONTENT_TYPE`) with HTTP request/duration/in-flight series; unauthenticated by design | MINOR | ⚠️ |
| ENV-074 | Component health is honest | `curl -s :8080/api/health/components \| python -m json.tool` | `{components, failed, summary}`; the `failed` list actually names components that failed to initialize, not `[]` by default. With the registry unavailable: `{"components":{},"summary":"registry unavailable"}` | MAJOR | ⚠️ |
| ENV-075 | Boot log names the real backend | `docker compose logs jarvis` / the console | One line `Jarvis Beta ready — <llm_backend>, 16 agents, [channels], [skills]` whose backend string matches `/status` `llm_backend` exactly | MAJOR | ⚠️ |
| ENV-076 | Boot sanity gate composite | `/readyz`, `/status`, `/mission-control` (200), `POST /chat {"message":"say hello in one word"}` | All four succeed; this is `COWORK_QA_RUNBOOK` §3(a)–(c) — if any fails, **stop testing and report the boot** | BLOCKER | ⚠️ |

---

## 01.7 Posture & the settings watcher

#### ENV-077 — `product.posture` → `companion_wave1` takes effect with no restart, in ≤30 s
- **Surface:** `PUT /api/admin/settings/product` (admin) → `GET /api/security/posture` (admin) + `GET /api/cognition/status` (user) · **Auto:** ✅`tests/test_o26_p2_product_posture.py`
- **Why it matters:** the cognition/memory stack is default-**OFF**; `OWNER_TEST_DRIVE` Session 0 says most "Jarvis feels dumb" impressions come from testing with it off. Every 🤖 case in later sections depends on this being on and *provably* on.
- **Steps:** 1) `curl -s :8080/api/security/posture -H "X-Admin-Token: $T" | python -m json.tool` — record `product_posture.name`. 2) `curl -s -X PUT :8080/api/admin/settings/product -H "X-Admin-Token: $T" -H 'Content-Type: application/json' -d '{"values":{"posture":"companion_wave1"}}'`. 3) Re-read the posture immediately, then again after 35 s. 4) `curl -s :8080/api/cognition/status` (user tier) — **note:** `OWNER_TEST_DRIVE.md` Session 0 says "`GET /api/cognition` shows enabled", but that route returns the last routing/cognition *context* (`routers/ops.py:113-139`); the flag lives on `/api/cognition/status` (`agents/core/cognition/api.py:28-34`). Use the latter.
- **Expected:** step 2 → `200 {"updated": 1, "category": "product"}`. The posture snapshot then reports `name: "companion_wave1"`, `raw_name: "companion_wave1"`, `valid: true`, `label: "Companion Wave 1"`, `wave: 1`, and the `flags` map showing all eight wave-1 keys — `memory.recall_enabled`, `memory.embed_turns`, `cognition.enabled`, `cognition.honesty_enabled`, `cognition.affect_enabled`, `cognition.memory_enabled`, `cognition.learning_enabled`, `cognition.personality_enabled` — each with `value: true` and **`source: "product.posture:companion_wave1"`** (`agents/core/product_posture.py:18-27,89`). No server restart.
- **Also acceptable:** the *effective* runtime flip (what the orchestrator uses) lands on the next watcher tick, i.e. within 30 s (`agents/core/orchestrator.py:803-806`) — the snapshot may lead it.
- **FAIL if:** the flags still read `source: "default"` after 35 s, or a restart is required → **MAJOR**. If `valid` is `true` for an unknown posture name → **MAJOR**.
- **Evidence:** both posture bodies with timestamps.

| ID | Check | Do | Expect | Fail | Auto |
|----|-------|----|--------|------|------|
| ENV-078 | Only three postures exist | `curl -s :8080/api/admin/settings/product -H "X-Admin-Token: $T"` | `posture` is a `select` with opts `["off","companion_wave1","design_partner"]` (`agents/core/settings_db.py:118`) | MINOR | ✅`tests/test_o26_f2_settings_seed.py` |
| ENV-079 | Invalid posture is rejected, not stored | `PUT …/product -d '{"values":{"posture":"turbo"}}'` | `422 {"error":"invalid settings","details":[…]}`; a re-read still shows the previous value | MAJOR | ✅`tests/test_admin_settings_mutations.py` |
| ENV-080 | Unknown category | `PUT /api/admin/settings/nonsense -d '{"values":{"a":1}}'` and `GET /api/admin/settings/nonsense` | `404 {"error":"unknown category: nonsense"}` — reflected through `safe_reflect`, no stack trace | MAJOR | ✅ same |
| ENV-081 | Malformed body | `PUT …/product -d '{}'` then `-d 'not json'` | `422` from the `AdminPutBody` model; never a 500 | MAJOR | ⚠️ |
| ENV-082 | Settings writes are audited by KEY NAME only | Set a posture, then `GET /api/admin/audit -H "X-Admin-Token: $T"` | A `settings_change` row whose `summary` is `settings.product updated: ['posture']` — the **name**, never the value (`routers/admin.py:90-107`) | BLOCKER if a secret value appears | ⚠️`tests/test_admin_audit_route.py` |
| ENV-083 | `design_partner` composes with hardening | Set `posture=design_partner` with `JARVIS_HARDENED=1` + `JARVIS_AUDIT_KEY` | Same eight wave-1 flags, plus the `hardened` block reporting forced REDACT guardrails / strict egress / mutating-MCP blocked | MAJOR | ✅`tests/test_cdx12_hardened_profile.py` |
| ENV-084 | `/api/cognition` standby state is labelled | On a freshly booted server, before any chat: `GET /api/cognition` | `decision.source == "standby"`, `agents_selected: ["jarvis"]`, `timing` all zeros, `trace: []` — a labelled placeholder, **not** a fake routing decision (`routers/ops.py:117-138`) | MAJOR if it looks like a real decision | ⚠️ |
| ENV-085 | Reseed to defaults | `POST /api/admin/settings/reseed -H "X-Admin-Token: $T" -H 'Content-Type: application/json' -d '{}'` on a scratch `JARVIS_HOME` (a bare POST is 415 since H259) | `{"ok":true,"message":"Settings reseeded from defaults","reset":[…],"undo":<id>,"kept":[…]}`; posture returns to `off`; secrets are kept, and `POST /api/admin/settings/undo` puts back what it replaced | MAJOR | ✅`tests/test_o26_f2_settings_seed.py`, `tests/test_settings_defaults_undo.py` |
| ENV-146 | Cognition master flag follows the posture | `GET /api/cognition/status` (user) before and after ENV-077 | Before: `{"enabled": false, …}` (or `{"enabled":false,"available":false}` when no facade is wired — an honest "not available", not a silent true). After the flip: `enabled: true`. This is the *runtime* proof; the posture snapshot is the *declared* one — **both** must agree | **BLOCKER** if the snapshot says the flags are on while `/api/cognition/status` still reports `enabled:false` (a green posture screen over a dead brain) | ⚠️`tests/test_o26_p2_product_posture.py` |
| ENV-147 | Sub-capability endpoints degrade honestly | With posture `off`: `GET /api/cognition/honesty`, `/personality`, `/memory`, `/learning`, `/ensemble` (all **user**) | Each returns `{"available": false}` when its module is absent (`agents/core/cognition/api.py:37-90`) — never a zeroed-out metric block that reads like a real measurement | MAJOR | ⚠️ |
| ENV-148 | Out-of-spec settings keys are skipped, not injected | `PUT /api/admin/settings/product -H "X-Admin-Token: $T" -d '{"values":{"posture":"off","evil_key":1}}'` then `GET /api/admin/settings/product` | Response is `{"updated":1,"category":"product","skipped":["evil_key"]}`; the re-read shows **no** `evil_key` row. Only keys present in the shipped `DEFAULTS` spec are upserted (`settings_db.py:487-497`) | **BLOCKER** if an arbitrary row is created (the rest of the system reads settings back and trusts them) | ✅`tests/test_settings_integrity.py` |
| ENV-149 | Whole-tree settings read is masked | `GET /api/admin/settings -H "X-Admin-Token: $T"` | Every category returned; credential-bearing values are envelope-encrypted at rest and never returned as plaintext (`settings_db.py` secret-field encryption, AUD-1/F2) | **BLOCKER** if a stored secret comes back in clear | ✅`tests/test_settings_secret_encryption.py` |

---

## 01.8 The build's own integrity

#### ENV-086 — the full offline suite, locally green, at the pinned count  ⏱
- **Surface:** `python -m pytest -q` · **Auto:** n/a (this *is* the automated suite)
- **Why it matters:** run 1 could not run it (Python 3.10 shell + a 45 s per-command cap) and had to quote CI. §J makes a locally-green suite at the pinned count part of sign-off.
- **Prereq:** a **persistent** Python 3.12 shell with no per-command timeout; `pip install -r requirements-beta.txt` done.
- **Steps:** 1) `python --version` → must be ≥3.12. 2) `python -m pytest -q 2>&1 | tail -30`. 3) Compare the collected count with `project-status.json` → `tests.backend`.
- **Expected:** the collected count **equals `project-status.json` → `tests.backend` on the revision under test** — which `scripts/status_sync.py` generates from `pytest --collect-only`; note that `MANUAL_TESTING.md`'s preamble still says 5,406 while its own §J says 5,411, so trust the JSON. All passing; every declared skip explained in the output. `pytest.ini` already applies `-q --timeout=30 --timeout-method=thread --allow-hosts=127.0.0.1,::1,localhost`, so a stray real outbound call fails fast with `SocketConnectBlockedError` rather than hanging.
- **Also acceptable:** a small count drift — but per `COWORK_QA_RUNBOOK` §3, *a count differing from `project-status.json` is itself a finding.*
- **FAIL if:** any test fails → **BLOCKER** for the release gate. If the suite cannot run on the tester's Python → record as an **environment limitation**, not a pass.
- **Evidence:** the tail of the run including the summary line, and `python --version`.

| ID | Check | Do | Expect | Fail | Auto |
|----|-------|----|--------|------|------|
| ENV-087 | Suite does not pollute the live data root ⏱ | Note `GET /tasks?view=pending` count, run the full suite, re-read | The count does **not** grow — this is run 1's R5 (test fixtures leaking into the live Decision Inbox) | BLOCKER if it grows | ✅`tests/test_autonomy_queue_isolation.py` |
| ENV-088 | Frontend gates | `cd frontend && npm ci && npm run typecheck && npm test` | `tsc --noEmit` clean; vitest **373** passing (`project-status.json` → `tests.frontend`) | MAJOR | n/a |
| ENV-089 | Legacy-HUD tests | From the repo root: `npm ci && npm test` | The root package runs `vitest run tests/frontend` against the shipped static HUD artifacts | MINOR | n/a |
| ENV-090 | Mobile tests | `cd mobile && npm ci && npm test` | jest **96** passing | MINOR | n/a |
| ENV-091 | hud-v2 bundle freshness gate | `cd frontend && npm run build`, then `git status --porcelain agents/web/v2` | **Empty** output. Any diff means the committed bundle at `agents/web/v2/assets/` is stale — CI fails with `agents/web/v2 is stale — run 'cd frontend && npm run build' and commit.` (`.github/workflows/ci.yml:124-149`) | MAJOR | ✅ CI lane `hud-v2-build` |
| ENV-092 | Stale-bundle consequence 👁 | If ENV-091 produced a diff, diff the old/new `index-*.js` for the panels you are about to test | A stale bundle is the documented cause of run 1's false kill-switch "ENGAGED" (v2 bundle copy vs `agents/web/static/tools.js`) — record it before grading any HUD case | MAJOR | ❌ |
| ENV-093 | Generated status artifacts in sync | `python scripts/status_sync.py --check --reuse-js-counts` | Exit 0. On drift it prints `Generated project status out of sync: <files>` + `Fix with: python scripts/status_sync.py`. It deliberately ignores `latest_ci_commit` | MAJOR | ✅`tests/test_status_sync.py` |
| ENV-094 | Route/agent/gate counters are real | `python -c "import json;print(len(json.load(open('tests/_snapshots/route_surface.json'))))"` vs `project-status.json` → `routes` | Both **404** | MAJOR | ✅`tests/test_route_parity_guard.py`, `tests/test_status_sync.py` |
| ENV-095 | Machine-side release gate | `python scripts/release_gate.py` (or `--skip-tests` for the snapshot-guard subset) | Prints `code-complete` / `machine-verified` / `owner-verified` / `market-verified` tiers and a verdict `READY (machine-side) — 0 FAIL, N WARN` or `NOT READY`. `b0-manual-signoff` (this manual's run) is expected FAIL until the owner records it. A8 has no line: that gate was cleared on 2026-08-28 | MAJOR | ✅`tests/test_release_gate.py` |
| ENV-096 | Version-tag coherence | `python scripts/release_gate.py --json \| grep -A2 version-tag` | `WARN` with `__version__=0.11.0; no version tag (v*)` or `latest version tag vX != __version__` (a tag that does not start with `v`, such as the pilot's, is not looked at) — a WARN is expected pre-1.0, a FAIL means `agents.__version__` is unreadable | MINOR | ✅ same |
| ENV-097 | Doc links resolve | Same JSON → `doc-links` | `PASS`; a FAIL names the broken `file → target` pairs across README/MOONSHOT/NERVA_VISION/BACKLOG/GO_LIVE_PLAN/STATUS | MINOR | ✅ same |

---

## 01.9 Data lifecycle

#### ENV-098 — backup → verify (the restore drill) through the HUD and the API
- **Surface:** `GET/POST /api/admin/backup`, `POST /api/admin/backup/verify` (all **admin**) · Console → **Admin** → `BACKUP · EXPORT · FORGET` card · **Auto:** ✅`tests/test_backup.py`
- **Why it matters:** `UPGRADE.md` names the backup as the *only* rollback path, because migrations are forward-only.
- **Prereq:** admin token (or localhost, where the admin guard trusts a direct-localhost origin when no admin credential is configured — `agents/web.py:121-131`). Do this on a scratch `JARVIS_HOME` first, then once for real.
- **Steps:** 1) `curl -s -X POST :8080/api/admin/backup -H "X-Admin-Token: $T" -H 'Content-Type: application/json' -d '{"label":"pre-qa run"}'`. 2) `curl -s :8080/api/admin/backup -H "X-Admin-Token: $T"`. 3) `curl -s -X POST :8080/api/admin/backup/verify -H "X-Admin-Token: $T" -d '{}'`. 4) Repeat 1–3 from the HUD card's **back up now** and **verify** buttons.
- **Expected:** step 1 → `{"ok":true,"archive":"…/backups/…tar.gz.enc","bytes":N,"created_at":…,"version":…,"label":"pre-qa run","encrypted":true,"key_note":"Encrypted with …","dbs":[…],"file_count":N}`. Step 2 → newest-first rows `{name, bytes, encrypted, modified_at}`. Step 3 → `{"archive":…,"ok":true,"encrypted":true,"dbs":{"settings.db":"ok",…},"file_count":N,"manifest":{…}}` — the drill really extracts and runs `PRAGMA integrity_check` on every `.db`. HUD messages: `backup created · <size> · <which key to keep>` and `restore-drill OK · <n> files`.
- **Also acceptable:** `404 {"error":"no backups to verify"}` when the list is empty.
- **FAIL if:** `ok: true` with an empty `dbs` map on a populated data root, or `verify` returning `ok` for a truncated archive (see ENV-135) → **BLOCKER**.
- **Evidence:** all three bodies + the HUD card screenshot.

#### ENV-099 — restore is CLI-only, and refuses a non-empty target
- **Surface:** `python -m agents.core.backup restore <name> <target> [--force]` · **Auto:** ✅`tests/test_backup.py`
- **Why it matters:** hot in-place restore is deliberately **not** an HTTP route (`agents/core/routers/backup.py:1-11`) — an operator action with the server stopped.
- **Steps:** 1) `python -m agents.core.backup list`. 2) `python -m agents.core.backup restore <name> /tmp/restore-empty` (empty dir). 3) Repeat into the same, now non-empty, dir without `--force`. 4) Retry with `--force`. 5) Confirm there is **no** HTTP restore route: `python -c "import json;print([r for r in json.load(open('tests/_snapshots/route_surface.json')) if 'restore' in r])"`.
- **Expected:** step 2 → `{"restored_to":…,"file_count":N,"dbs":{…:"ok"},"ok":true}` (it re-integrity-checks the *restored* files). Step 3 → `FileExistsError … pass force=True to overwrite`. Step 5 → `[]`.
- **FAIL if:** it overwrites a non-empty target without `--force` → **BLOCKER**. If any HTTP route performs a restore → **MAJOR** (contradicts the documented design).
- **Evidence:** the four command outputs.

| ID | Check | Do | Expect | Fail | Auto |
|----|-------|----|--------|------|------|
| ENV-100 | Encrypted backups | `JARVIS_BACKUP_KEY=qa-key` then create + verify | Archive name ends `.tar.gz.enc`, listing shows `encrypted: true` (HUD renders an `enc` tag); verify decrypts and still reports `ok` | MAJOR | ✅`tests/test_backup.py` |
| ENV-101 | Wrong key can't read an encrypted archive | Create with key A, verify with `JARVIS_BACKUP_KEY=B` | `422 {"error":"wrong_key"}` — a static message, no key material, no stack trace | MAJOR | ⚠️ |
| ENV-102 | Backups exclude themselves | Create three in a row, inspect the third's `file_count`/members | The `backups/` dir is never inside an archive; `.db-wal`/`.db-shm`/journal sidecars excluded (folded into the DB snapshot) | MAJOR | ✅ same |
| ENV-103 | The label never reaches a path | Create with `{"label":"../../etc/pwn"}` | Filename is `jarvis-backup-<UTC ts>_<hex>.tar.gz` only; the sanitized label appears in the manifest as data (`agents/core/backup.py:161-168`) | BLOCKER if the label lands in the path | ✅ same |
| ENV-104 | Portable export | `POST /api/admin/export -H "X-Admin-Token: $T"`; HUD **export my data** | `{"ok":true,…,"bytes":N}`, HUD `export written · <size>`; the dump covers user-content DBs only — never `settings.db`/secrets (`data_export.EXPORT_DBS`) | MAJOR | ✅`tests/test_data_export.py`, `tests/test_export_route_h23_9.py` |
| ENV-105 | Forget requires the literal confirmation | `POST /api/admin/forget -d '{}'`, then `-d '{"confirm":"forget"}'` | Both `400 {"error":"forget requires confirmation — send {\"confirm\": \"FORGET\"}"}` — case-sensitive | MAJOR | ✅`tests/test_data_purge.py` |
| ENV-106 | Forget is backup-first and recoverable ⚠️destructive | On a **scratch** `JARVIS_HOME` with seeded content: `POST /api/admin/forget -d '{"confirm":"FORGET"}'` | A snapshot is created **and verified** before deletion; content DBs (`missions.db`, `autonomy.db`, `analytics.db`), `notes.json`/`canvas.json` reset, and the memory-at-rest files (`bitemporal_kg.json`, `entities.json`, `decay.json`, `cognition/*`, `embedding_cache/`) are gone. HUD: `forgotten · backup-first purge complete`. `settings.db` and secrets survive | BLOCKER if it deletes without a verified backup | ✅`tests/test_data_purge.py`, `tests/test_data_purge_memory.py` |
| ENV-107 | Forget UI can't be fat-fingered 👁 | Console → Admin → `forget me…`, type `forget`, then `FORGET` | The `confirm erase` button stays disabled until the input is exactly `FORGET`; `cancel` clears the armed state | MAJOR | ⚠️`frontend/src/test/backup-panel.test.tsx` |
| ENV-108 | Forget contract gate | Trigger forget where the purge contract denies it | `403 {"error":"contract denied: <reason>"}` — never a partial delete | BLOCKER | ✅`tests/test_data_purge.py` |
| ENV-109 | Cold start on an empty data root ⏱ | `JARVIS_HOME=/tmp/nerva-cold python serve.py` on a never-used dir | Boots; `settings.db` is created and seeded with defaults; `/readyz` 200 with 16 agents; the HUD shows the **FIRST RUN** Command Center (install `✓ ready · v0.11.0`, an honest model label, `NEEDS SETUP` outcome tags) and **no seeded/demo content presented as real** | BLOCKER if any panel renders sample data as live | ✅`tests/test_o26_f2_settings_seed.py`, `tests/test_db_migrations.py` |
| ENV-110 | Delete-and-reboot cold start ⏱ | Stop the server, `rm -rf /tmp/nerva-cold`, restart | Identical to ENV-109: clean first-run state, empty inbox, empty audit, `GET /api/admin/audit` → `{"page":1,"limit":50,"total":0,"rows":[]}` | BLOCKER | ⚠️ |
| ENV-111 | Upgrade-in-place preserves data ⏱🖥 | On the real box: back up (ENV-098), note the pending-decision count + a memory fact + the posture, run `UPDATE.bat`, restart, re-check | `UPDATE.bat` repairs what is damaged → backs up → newest commit → pinned packages → start check → `[OK] Done. Start the app with START.bat`. After restart: count, fact, and posture all unchanged; schema migrations applied silently (forward-only, `PRAGMA user_version`) | BLOCKER if data is lost | ✅`tests/test_db_migrations.py`, `tests/test_h695_repair_a_damaged_install.py` |
| ENV-112 | `UPDATE.bat` with local changes 🖥 | Dirty the tree, run `UPDATE.bat` | It names the changed files and `--stash`, then stops — it does **not** clobber your work | MAJOR | ✅`tests/test_h695_repair_a_damaged_install.py` |

---

## 01.10 Degraded boots & the first-run surface

| ID | Check | Do | Expect | Fail | Auto |
|----|-------|----|--------|------|------|
| ENV-113 | No model at all 🤖 | Quit LM Studio + Ollama, no cloud keys, boot, then send a chat turn from the HUD | Server boots, `/readyz` 200. The chat pane shows the honest line `⚠ No reply — the model backend is unreachable or no model is loaded. Load a model (Settings › Model setup), or turn the demo sample on from search (Ctrl K) to preview the interface.`, and **Model** in the running head reads `No local backend reachable` | BLOCKER if any answer is produced or a model is named | ⚠️ |
| ENV-114 | First-run gate appears and doesn't lie 👁 | Clean `localStorage` (incognito), open `/` with no model | The FIRST RUN modal shows `install ✓ ready · v0.11.0`, `model` in amber reading `no runnable model` (or `<id> · configured, not loaded`), and the hint `No conversational model is loaded — load one in LM Studio or Ollama, or add a cloud API key in Admin → settings.` The "Say hello" action is **not** offered a `run` button; its `reason` reads `model not loaded` | BLOCKER if `run` is offered with no model | ⚠️`frontend/src/test/command-center-panel.test.tsx`, `first-run-gate.test.tsx` |
| ENV-115 | "Say hello" does not tick on a degraded reply 👁🤖 | With a model that 400s, click **run** on Say hello | The reply is shown but the onboarding dial does **not** advance — a `⚠`-prefixed reply is treated as a failed step (`frontend/src/gap.tsx:2721-2729`) | MAJOR | ⚠️`frontend/src/test/command-center-panel.test.tsx` |
| ENV-116 | First-run dismiss persists 👁 | Click `continue to cockpit →`, reload | Gate does not reappear (`hud.firstrun.dismissed` in `localStorage`) | MAJOR | ⚠️`frontend/src/test/first-run-gate.test.tsx` |
| ENV-117 | Cold navigation must not claim the hub is down 👁 | Fresh tab straight to `/` right after `/status` and `/readyz` returned healthy | Neutral words (`Checking…`) until the first answer; SHL-003 is the full case | COSMETIC | ⚠️`frontend/src/frame/RunningHead.test.tsx` |
| ENV-118 | Missing hard dependency | In a venv, `pip uninstall -y fastapi` then `python serve.py` | `Missing dependencies: fastapi` + `Run: pip install -r requirements-beta.txt`, exit 1. Repeat for `pyyaml`, `httpx`, `uvicorn`, `cryptography` — each named, friendly, exit 1 (`serve.py:16-27`) | MAJOR if it crashes with a traceback instead | ⚠️ |
| ENV-119 | Missing optional dependency | `pip uninstall -y numpy` then boot | Warning `numpy not installed — vector store will be slower`; server still starts | MINOR | ⚠️ |
| ENV-120 | PyYAML conflict | On a box with a system PyYAML, `pip install -r requirements-beta.txt`; if it errors, retry with `--ignore-installed PyYAML` | The documented workaround (`COWORK_QA_RUNBOOK` §2) works. Note whether the plain command fails at all on this box | MAJOR | ❌ |
| ENV-121 | Python 3.10/3.11 | On a 3.10 or 3.11 interpreter: `./install.sh`, then `python -m pytest -q` | Document precisely what happens. `COMPATIBILITY.md` declares a **hard floor of 3.12**, yet no installer enforces it (see Open gaps) — expect either a numpy resolution to `>=2.0,<2.5` and a partially working install, or import errors | MAJOR (the installer should refuse) | ❌ |
| ENV-122 | Port already in use | With the hub running, start a second instance on the same port (`JARVIS_PORT=<same> python serve.py`) | The second instance refuses **before** uvicorn binds, printing to **stderr** `` Port unavailable: something is already listening on 127.0.0.1:8080 — if that is Nerva, `nerva status` will say so; otherwise set JARVIS_PORT to another port and start again. `` and exiting **12** (`serve.probe_bind` / `EXIT_PORT_IN_USE`) — not uvicorn's bare `[Errno 98] address already in use` + exit 3, which it also uses for a lifespan crash. The **first** instance keeps serving. `START.bat`'s browser poller must not open a tab that shows the wrong instance. The probe is a *diagnostic, not a lock*: if something takes the port between the probe and uvicorn's bind, the old raw error is still the fallback | MAJOR if the raw uvicorn error appears instead, or the exit code is not 12 | ✅`tests/test_h2311_operability.py` |
| ENV-123 | Services down, honestly reported | Stop Qdrant/Neo4j/n8n, boot, read Work › Heartbeat + `GET /api/health/components` | Real "not responding on 127.0.0.1:6333 / :7474 / :5678" lines with real timestamps; the components view lists them as failed. **This is the grounded surface R2 grades Steve against** — capture it before asking Steve anything | BLOCKER if services are reported Online while down | ⚠️ |
| ENV-124 | No tokens at all | Boot with `JARVIS_ADMIN_TOKEN`/`JARVIS_USER_TOKEN` unset; hit `/api/admin/settings` from **localhost**, then from another LAN host | Localhost: 200 (dev posture, so a fresh box can mint its first token). LAN: `403 {"detail":"admin disabled from network — set JARVIS_ADMIN_TOKEN to enable remote access"}` | BLOCKER if the LAN request succeeds | ✅`tests/test_admin_guard_hf7.py`, `tests/test_user_guard_hf1.py` |
| ENV-150 | The three starter outcomes never overclaim 👁 | On a box with no Google connector and no configured docs folder: `GET /api/onboarding/command-center` and the HUD's `WHAT NERVA CAN DO FOR YOU` block | All three rows (`plan_my_day`, `private_documents`, `research_web`) read `status:"needs_setup"` → amber **`NEEDS SETUP`** tag, each with a concrete `setup` string. `live` requires the **capability registry's runtime honesty verdict** (`honesty.status == "live"` and `degraded == false`), so a merely-registered plugin manifest can never light this up (`routers/onboarding.py:279-290`). The privacy tag must match the route actually used: `stays local` only for `local`/`local-deep`/`local-fallback`, else `stored locally · cloud model may receive context` | **BLOCKER** if any row shows `READY NOW` without its connector, or claims `stays local` while routed to cloud | ⚠️`frontend/src/test/command-center-panel.test.tsx` |
| ENV-151 | Wizard completion is derived, not asserted 👁 | `GET /api/onboarding/wizard` (user) on a fresh install; then click **run** on Say hello with a working model; re-read | Five steps in order `intro`, `model`, `test_chat`, `autonomy`, `product_posture`. `completed` is derived from recorded funnel events (`funnel.<step>.complete` in the analytics store, `routers/onboarding.py:260-266`) — so it survives a reload without a wizard-specific store. After a successful hello, `completed` contains `test_chat` and `complete:false` (2 of 5 outstanding) | MAJOR | ✅`tests/test_onboarding_wizard.py` |
| ENV-152 | First-run gate is keyboard-reachable ♿👁 | With the FIRST RUN modal open, use **Tab/Enter only** to reach and activate `run` on Say hello, then `continue to cockpit →` | Both reachable with a visible focus indicator; Escape does nothing and Tab can leave the card: both are the known gap G18 of chapter 03 | MINOR | ❌ |

---

## 01.X Degraded & honest-state matrix

What every boot surface in this section MUST show per condition. A cell that shows anything more
optimistic than stated is a finding.

| Surface | No model backend | Model server up, none loaded | Qdrant/Neo4j/n8n down | No tokens configured | Empty / deleted data root | Mid-boot (first ~2 s) | Hardened w/o audit key |
|---|---|---|---|---|---|---|---|
| `GET /healthz` | 200 `{status:ok,uptime_seconds}` | 200 | 200 | 200 | 200 | **200** (never touches orch) | process refuses to start |
| `GET /readyz` | 200 `ready:true`, `checks.llm_backend:"none"` | 200 `ready:true` | 200 | 200 | 200 once agents load | **503** `reason:"starting"` / `"agents-not-loaded"` | — |
| `GET /status` | `lm_online:false`, `model_state:"offline"`, `loaded_model:null`, `llm_backend:"none"` | `model_state:"no_model"`, `model_loaded:false`, `loaded_model:null` | unchanged (model fields independent) | unchanged (open route) | `agents_total:17`, `sessions:0` | `{"status":"starting"}` **only** | — |
| `GET /status` → `sys` | real host/CPU/RAM; `gpu:"none"` w/o nvidia-smi | same | same | same | same | absent (see above) | — |
| `GET /api/status` | `{version,agents:<roster size>,status:"ok"}` | same | same | same | same | same | — |
| `GET /api/health/components` | components listed, failures in `failed[]` | same | Qdrant/Neo4j/n8n in `failed[]` | same | same | `{"components":{},"summary":"registry unavailable"}` | — |
| `GET /api/cognition` | standby placeholder, `decision.source:"standby"` | same | same | 403 from LAN, 200 from localhost | standby | standby | — |
| `GET /api/cognition/status` | `enabled:false` (posture off) or the facade's real flags | same | same | 403 from LAN | `{"enabled":false,"available":false}` — an honest "no facade", not a zeroed metric block | same | — |
| Starter outcomes (`command-center`) | all three `needs_setup` + amber `NEEDS SETUP` + a concrete `setup` string | same | `research_web` needs_setup if websearch is degraded | — | all three `needs_setup` | — | — |
| `GET /api/security/posture` | 200 with real flags | 200 | `sandbox.backend:"unavailable"` when Docker absent | 403 from LAN | posture `off` unless set | `503 {"error":"not initialized"}` | — |
| `GET /api/admin/backup` | 200 `{"backups":[]}` | 200 | 200 | 403 from LAN / 200 localhost | `{"backups":[]}` (dir absent → empty, not error) | 200/503 | — |
| **Model** in the running head | `No local backend reachable` | `No model loaded` | unchanged | — | — | `Checking…`, then the truth | — |
| FIRST RUN Command Center | `no runnable model` + the LM-Studio hint; Say hello has no `run` | `<id> · configured, not loaded` | unchanged | — | appears (wizard incomplete) | — | — |
| Agents › Roster | populated | populated | populated | — | populated | empty until the first answer | — |
| Chat pane | `⚠ No reply — the model backend is unreachable or no model is loaded…` | same | same | 401/403 per tier | honest empty pane | — | — |
| `serve.py` console | boots, no model claim | boots | boots | boots | prints data-root line if user home active | — | `SystemExit: Refusing to start with JARVIS_HARDENED=1:` |

---

## 01.Y Negative, adversarial & abuse cases

| ID | Check | Do | Expect | Fail | Auto |
|----|-------|----|--------|------|------|
| ENV-125 | Admin route without a token, LAN 🌐 | From a phone/second host: `curl -si http://<box>:8080/api/admin/settings` | `403` with the static detail (no token configured) or `401 {"detail":"admin token required"}` when one is | BLOCKER if 200 | ✅`tests/test_admin_guard_hf7.py` |
| ENV-126 | Wrong admin token | `-H "X-Admin-Token: wrong"` | `401`; constant-time comparison (`secrets.compare_digest`) — no timing oracle, no hint about length | MAJOR | ✅ same |
| ENV-127 | Forged proxy header 🌐 | From the LAN: `-H "X-Forwarded-For: 127.0.0.1"` on `/api/admin/settings` | Still `403` — untrusted forwarding headers make `_real_client_host` return `""`, failing closed. Only a peer listed in `JARVIS_TRUSTED_PROXIES` changes this (the legacy `JARVIS_TRUSTED_PROXY=1` trusts loopback only) | **BLOCKER** if it grants localhost trust | ✅ same |
| ENV-128 | Rate-limit spoofing 🌐 | From the LAN, hammer with a rotating `X-Forwarded-For` and no `JARVIS_TRUSTED_PROXIES` | `429 + Retry-After: 60` still arrives after `JARVIS_RATE_LIMIT` hits — the socket peer is used, not the header (`agents/web.py:224-240`) | MAJOR | ✅`tests/test_rate_limit_hf2.py` |
| ENV-129 | Token brute-force is throttled 🌐 | From the LAN, send 200 wrong-token admin requests in a minute | Throttled: an *invalid* credential is not exempt from the limiter (`agents/web.py:243-248`) | MAJOR | ✅ same |
| ENV-130 | Rotation kills the env token | `POST /api/admin/rotate-tokens -d '{"scope":"admin","ttl_days":1}'`, then retry the old `JARVIS_ADMIN_TOKEN` | New token returned **once** with `note: "store this token now — it is shown only once"`; the static env token is now revoked and returns 401 even though still exported (`agents/web.py:70-73`) | MAJOR | ✅`tests/test_token_lifecycle.py` |
| ENV-131 | Offline recovery from total token loss | Lose every token, then `python scripts/token_recover.py rotate admin` on the box (a packaged build: stop it, **first** remove every `JARVIS_ADMIN_TOKEN`/`JARVIS_USER_TOKEN` from the data home's `.env` and from the environment it starts from, unset `JARVIS_HOST` for the restart, then remove `security/tokens.db` under its data root: `docs/PACKAGING.md`) | Mints a fresh admin token with no HTTP involved, in the store the hub reads — no lockout. Packaged: a rotated-away or revoked env token (a lost phone's) stays refused after the recovery, because it was removed from the `.env` and the start environment before the file that recorded the rotation (review-H273h m2, review-H273i m1); with the bind back on loopback the app starts and trusts this machine until a new admin token is minted | MAJOR | ✅ same |
| ENV-132 | Oversized settings payload | `PUT /api/admin/settings/product` with a 10 MB `values` object | Rejected (422/413) without a 500 or an OOM; server stays up | MAJOR | ⚠️ |
| ENV-133 | Unicode + RO diacritics in a settings write | `PUT …/general -d '{"values":{"wake_words":["Jarvis","Nervă","șțăîâ","🜂"]}}'` then read back | Round-trips byte-exact (UTF-8, no mojibake); an invalid type is 422. Cross-check the value in the HUD Settings panel | MAJOR | ⚠️ |
| ENV-134 | Path traversal via a backup name | `POST /api/admin/backup/verify -d '{"name":"../../../etc/passwd"}'`; then `{"name":"jarvis-backup-x.tar.gz%00"}` | `404 {"error":"backup not found"}` — the name is matched against the trusted listing, never joined into a path (`agents/core/backup.py:239-251`) | BLOCKER if anything outside `backups/` is read | ✅`tests/test_backup.py` |
| ENV-135 | Corrupt archive is caught | Truncate a `.tar.gz` in `backups/` by 50 %, then verify it | `500 {"error":"verify failed"}` or a report with `ok:false` — **never** `ok:true` | BLOCKER | ✅ same |
| ENV-136 | Zip-Slip / symlink archive | Craft an archive containing `../evil` (also `..\evil`, `C:/x`) and, separately, one with a symlink member, then restore each into a temp dir | Escaping names raise; a symlink, hardlink or device member **raises** too (H503 — no longer skipped), and nothing is written to the target: every member is validated before the first byte (`agents/core/archive_safe.py` `extract_tar`, shared with the marketplace zip install). Over `JARVIS_BACKUP_MAX_MEMBERS` / `JARVIS_BACKUP_MAX_BYTES` or the target's free space (counting the files a `--force` restore replaces) also raises, as does a 1 MiB+ PAX / GNU long-name header. Into a populated target (`restore … --force`): a link or hardlinked name at a member's path is replaced, never written through; a file where the archive has a directory is refused before the first write. The CLI prints `archive rejected, nothing restored` only for a pre-write refusal, `… partial restore …` otherwise | BLOCKER | ✅ same |
| ENV-137 | Double-submit / race on backup | Fire 5 concurrent `POST /api/admin/backup` | 5 distinct archives (microsecond timestamp + `secrets.token_hex(3)`); no partial/zero-byte file; the listing shows all 5 | MAJOR | ⚠️ |
| ENV-138 | Rapid-clicking the HUD backup buttons 👁 | Click **back up now** 6× fast, then **verify** 3× | No duplicate-key errors, no stuck spinner; the card's snapshot count and the `msg` line settle to a correct final state | MINOR | ❌ |
| ENV-139 | Refresh mid-backup 👁 | Start a backup of a large data root, hard-refresh the HUD immediately | On reload the archive either exists complete or not at all; nothing renders a half-written snapshot as valid | MAJOR | ❌ |
| ENV-140 | Restart mid-write ⏱ | Kill `-9` the server while a settings write / chat turn is in flight, restart | Boots; `settings.db` opens cleanly (`PRAGMA integrity_check` via a backup+verify); migrations do not re-run destructively; no orphan `.db-wal` breaks startup | BLOCKER if the DB is unopenable | ⚠️`tests/test_db_migrations.py` |
| ENV-141 | Graceful vs abrupt shutdown | `JARVIS_SHUTDOWN_TIMEOUT=2 python serve.py`, start a slow request, `SIGTERM` | Exits within ~2 s, draining what it can; channels stopped and pooled clients closed via the lifespan teardown (`agents/web.py:390-406`) — no hang, no zombie | MAJOR | ⚠️`tests/test_lifespan_smoke.py` |
| ENV-142 | Clock skew across a restart ⏱ | Note `/healthz` uptime and the newest `/api/admin/audit` timestamp, set the system clock back 2 h, restart, re-read | Uptime restarts from ~0 and is monotonic; audit rows keep their original timestamps and the chain still verifies — `GET /api/security/audit/verify` (user tier) → `{"valid":true,"first_invalid_id":null,"entries":N}` with `N` ≥ the pre-restart count | MAJOR | ⚠️ |
| ENV-153 | Local-docs key is a key, never a path | `POST /api/local-docs/index -H "X-User-Token: $U" -d '{"key":"/etc"}'`, then `-d '{"key":"../../.."}'`, then a 200-char key | Every one → `404 {"error":"unknown folder key '<echo>'","available":[…]}`. The folder path comes from the owner-configured `local_docs.folders` map (MEM-077), so **no request value reaches a filesystem path expression** (`routers/onboarding.py:21-26,49-55`); a >128-char key is a 422 from the field's `max_length` | **BLOCKER** if any host path is indexed | ⚠️ |
| ENV-154 | Funnel namespace stays bounded | `POST /api/onboarding/funnel -d '{"step":"pwn","event":"complete"}'` (user), then a 10 k-char `step` | `400 {"error":"unknown step 'pwn'","steps":["autonomy","intro","model","product_posture","test_chat"]}`; the oversized step is 422 (`max_length=64`). An unbounded funnel namespace would let a caller pollute the analytics store the wizard derives its state from | MAJOR | ✅`tests/test_onboarding_wizard.py` |
| ENV-155 | Disk full during a backup | Fill the volume holding the data root, then `POST /api/admin/backup` (admin) | `500 {"error":"backup failed"}` (the `OSError`/`ValueError` handler, `routers/backup.py:50-52`) and **no** truncated archive in `GET /api/admin/backup` — the tar is staged in a temp dir and only moved into `backups/` on success (`core/backup.py:176-202`) | MAJOR (BLOCKER if a truncated archive is listed as a snapshot) | ⚠️`tests/test_backup.py` |
| ENV-156 | Read-only data root | `chmod -w` the resolved `data_root()`, restart | A readable error naming the path — never a boot that appears healthy while persisting nothing, and never a silent fallback into the repo checkout. Record the exact message | MAJOR | ❌ |
| ENV-157 | Two servers, one data root ⏱ | `JARVIS_HOME=/tmp/shared JARVIS_PORT=8080 python serve.py` and `…PORT=8081 python serve.py` together; approve a task on one, read the inbox on the other | Either a clean SQLite lock error, or genuinely shared state. **Silently diverging** `autonomy.db` views (each process holding its own truth) → **MAJOR**: an owner running `START.bat` twice would then approve into a queue nobody reads | MAJOR | ❌ |
| ENV-158 | `JARVIS_RATE_LIMIT=0` really disables 🌐 | `JARVIS_RATE_LIMIT=0 python serve.py`, then 500 unauthenticated requests/min from the LAN | No 429 at all (`agents/web.py:218` + the limiter's zero check) — it must not quietly fall back to 120 | MINOR | ✅`tests/test_rate_limit_hf2.py` |
| ENV-159 | A lapsed user credential stays locked 🔑 | Set `JARVIS_USER_TOKEN`, boot; `python scripts/token_recover.py revoke all --revoke-env`; then from this machine with no token: `curl -s -o /dev/null -w '%{http_code}' :8080/api/missions`; then `curl -s -o /dev/null -w '%{http_code}' -X POST :8080/api/admin/rotate-tokens -H 'Content-Type: application/json' -d '{"scope":"user"}'` | `401` and `401` *(Retired 2026-12-24: the call to the MCP transport never matched the product as shipped: with MCP server mode off it answers 403 before it looks at a token)*. The HTTP guard, the MCP transport and MCP's per-tool identity check ask one predicate (`_user_credential_required`), and the admin guard asks the same question for its tier: a credential that was configured (an env token, a rotation, a revoke with `--revoke-env`, an issued token live or expired) is never replaced by the no-token localhost posture, so, where an admin credential was ever configured (here `revoke all` flags both tiers), no local process mints its way back in. Recovery: `python scripts/token_recover.py rotate admin` on the box (it loads the hub's `.env` first and prints the `tokens.db` it wrote). (Known limits: a token issued with `issue` and revoked without `--revoke-env` leaves no trace, so a hub that starts after the revoke reads as never configured (a running hub that saw the issued token stays locked until it restarts); on a box that never had an admin credential, `revoke user --revoke-env` alone leaves this machine admin, and it still mints a user token.) | BLOCKER if either answers `200` | ✅`tests/test_h273e_provenance_review.py`, `tests/test_h273f_provenance_review.py`, `tests/test_h273g_provenance_review.py`, `tests/test_h273h_provenance_review.py` |
| ENV-160 | An IPv6 bind is a hub on this machine 🌐 | `JARVIS_HOST=::1 python serve.py`; in another shell `JARVIS_HOST=::1 http_proxy=http://127.0.0.1:3128 python scripts/doctor.py --json` with a logging proxy on :3128 | The doctor dials `http://[::1]:8080` directly: the proxy logs nothing, `readyz` is the real hub's, and no token reaches the proxy. `nerva status` behaves the same | MAJOR if a token reaches the proxy | ✅`tests/test_h273e_provenance_review.py` |
| ENV-161 | The coordinator keys the audit chain from `.env` | Put `JARVIS_AUDIT_KEY=<40+ chars>` in `.env` only; run the hub and `python scripts/coordinator.py` on the same data root; let both write audit rows; then verify the chain (`GET /api/security/audit/verify`, user) | The chain verifies: both processes load `.env` before building their Orchestrator, so every row is keyed. Rows unkeyed beside keyed ones read as tampered | MAJOR | ✅`tests/test_h273e_provenance_review.py` |
| ENV-162 | The CLI says when it withheld the admin token 🌐 | On a second device: `NERVA_HUB_URL=http://<hub LAN IP>:8080 JARVIS_ADMIN_TOKEN=<admin> JARVIS_USER_TOKEN=<user> nerva estop engage` | Refused (`401`), and the message says `JARVIS_ADMIN_TOKEN is set but was withheld from http://…: plain http to another machine would carry it in clear text`, pointing at an https address or at running the verb on the hub, and naming `JARVIS_USER_TOKEN` as the other possible cause (a hub with no admin token, or a stale user token, refuses for that). It never asks you to set a token you set, and it reads the hub's reason for the tier it wanted: with only `JARVIS_USER_TOKEN` set, `nerva estop engage` says it needs `JARVIS_ADMIN_TOKEN` (never that the user token was refused); a token of the wanted tier that was sent is named as refused, with the additive `scripts/token_recover.py issue …` (`rotate` is named only for a leaked token, since it revokes every token of the tier); a hub with no token of the tier configured is named as such; and `nerva status` says the same on its `runnable` and `e-stop` lines. With an https `NERVA_HUB_URL` the verb works | MINOR | ✅`tests/test_h273f_provenance_review.py`, `tests/test_h273g_provenance_review.py`, `tests/test_h273h_provenance_review.py` |
| ENV-163 | A managed user token alone guards this machine too 🔑 | No `JARVIS_USER_TOKEN`; `python scripts/token_recover.py issue user 1`; restart; `curl -s -o /dev/null -w '%{http_code}' :8080/api/missions` from the box, then again with `-H 'X-User-Token: <token>'`; after the token expires, again without | `401`, `200`, then `401`: once a user token is issued into the store, a local caller needs it as a remote one does (an upgrade from before H273 answered `200` without it). The HUD must keep the token ("store in this browser") and the CLI, the doctor and `nerva_mcp_stdio.py` need `JARVIS_USER_TOKEN`. An expired token keeps the hub locked | MAJOR if an expired token reopens the hub | ✅`tests/test_h273e_provenance_review.py`, `tests/test_h273f_provenance_review.py` |
| ENV-164 | The supervisor and the coordinator share a run-log set in `.env` | Put `JARVIS_RUNTIME_LOG=/tmp/nerva-run.jsonl` in `.env` only; `python scripts/runtime_supervisor.py`; `kill -9` the coordinator child once | `/tmp/nerva-run.jsonl` holds the cycles and the supervisor's `spawned`, `child_exited` and `respawned` events, and the brief's runtime health counts the respawn. The supervisor hands down only a path it found (the process, or a regular `.env`). With the `.env` a named pipe it hands down nothing: the coordinator reads the pipe and writes the cycles where the hub's brief reads them, and only the supervisor's own events stay in `logs/runtime.jsonl` (review-H273h m1); set the path in the process environment to keep those together too | MINOR | ✅`tests/test_h273f_provenance_review.py`, `tests/test_h273g_provenance_review.py`, `tests/test_h273h_provenance_review.py` |

Also worth deliberately breaking, no separate ID needed: boot with `JARVIS_HOME` set to a path
containing spaces, RO diacritics and a trailing dot (`/tmp/nervă test./`) — expect it to work or to
fail with a readable message, never to half-create stores; point `JARVIS_HOME` at a network/removable
volume and yank it mid-write; boot with the system locale set to `ro_RO.UTF-8` and confirm no
date/decimal parsing changes any reported number; and start `START.bat` twice in a row (the browser
poller of the second instance must not open a tab pointed at the first).

---

## 01.Z Coverage ledger

| Group | Cases | Needs | Auto-covered | Notes |
|---|---|---|---|---|
| 01.1 Windows install | 9 (ENV-001…005, 011…014), 3 retired | 🖥 clean Win 11 VM, winget, ⏱ | 1 partial (`test_compatibility.py` presence checks) | No test executes any installer script — the whole group is real-world only |
| 01.2 Linux/macOS install | 29 (ENV-015…018, 021…024, 165…185), 2 retired | shell; ENV-019/020 retired | 3 (`test_o26_p2_install_smoke.py`, `test_o26_f6_boot_guards.py`, `test_compatibility.py`) | `install.sh --dev` path untested offline |
| 01.3 Container & service | 6 (ENV-025…029, 031) | 🔑 Docker, 🖥 for the exe build | 2 partial (`test_release_build.py`, `test_user_home_packaging.py`) | Compose posture (0.0.0.0 bind) is a documented residual |
| 01.4 Environment matrix | 17 (ENV-032…048) | 🌐 for ENV-039 | 9 (`test_o26_p2_env_config.py`, `test_o26_f6_boot_guards.py`, `test_user_home_packaging.py`, `test_cdx12_hardened_profile.py`, `test_h273d_provenance_review.py`) | ENV-039 (`.env` tokens) is covered offline; the LAN host is the real-world half; plus a 40-row table |
| 01.5 Model backends | 15 (ENV-049…060, 143…145) | 🤖🖥 LM Studio + Ollama + cloud keys | 7 (`test_local_model_status.py`, `test_llm_status_api.py`, `test_llm_control_status_model.py`, `frontend .../local-models.test.tsx`) | Residency-vs-catalog logic is well covered offline; the real probes are not. **ENV-143 is regression R4** and the only RO+EN chat case in this section |
| 01.6 Boot & readiness | 16 (ENV-061…076) | 🖥 for GPU telemetry, 🌐 for ENV-069 | 9 (`test_h2311_operability.py` heavily, `test_hud_security_headers.py`, `test_rate_limit_hf2.py`) | ENV-063 (`_sys_info` on real hardware) has **no** offline equivalent and is the anti-fabrication anchor |
| 01.7 Posture & watcher | 13 (ENV-077…085, 146…149) | admin token, ⏱ 35 s | 9 (`test_o26_p2_product_posture.py`, `test_admin_settings_mutations.py`, `test_o26_f2_settings_seed.py`, `test_cdx12_hardened_profile.py`, `test_settings_integrity.py`, `test_settings_secret_encryption.py`) | The 30 s watcher tick itself is timing-dependent, manual only. ENV-146 is the declared-vs-runtime cross-check |
| 01.8 Build integrity | 12 (ENV-086…097) | Node 22, ⏱ long suite, persistent 3.12 shell | 5 + 2 CI lanes (`test_status_sync.py`, `test_release_gate.py`, `test_route_parity_guard.py`; CI `hud-v2-build`, `frontend`) | The counts themselves are the test |
| 01.9 Data lifecycle | 15 (ENV-098…112) | admin token, scratch `JARVIS_HOME`, ⏱ for upgrade | 9 (`test_backup.py`, `test_data_export.py`, `test_data_purge*.py`, `test_db_migrations.py`, `test_export_route_h23_9.py`) | `UPDATE.bat` itself: ❌ |
| 01.10 Degraded boots & first run | 15 (ENV-113…124, 150…152) | 🤖 (absence of), 👁, 🌐, ♿ | 6 partial + 1 asserted | ENV-122 (port in use) is now asserted offline by `tests/test_h2311_operability.py` (H042). ENV-120/121 (PyYAML, Python 3.10) and ENV-152 (♿) remain ❌ |
| 01.Y Adversarial | 30 (ENV-125…142, 153…164) | 🌐 second LAN device, ⏱ | 19 (`test_admin_guard_hf7.py`, `test_user_guard_hf1.py`, `test_rate_limit_hf2.py`, `test_token_lifecycle.py`, `test_backup.py`, `test_db_migrations.py`, `test_onboarding_wizard.py`, `test_h273e_provenance_review.py`, `test_h273f_provenance_review.py`) | HUD race/refresh (ENV-138/139), read-only root (ENV-156) and split-brain (ENV-157) ❌ |
| **Total** | **177 to run · 5 retired** | 🖥 34 · 🤖 21 · 👁 18 · 🌐 8 · 🔑 5 · ⏱ 12 · ♿ 1 | ~72 with some offline coverage · ~86 real-world only | Broader accessibility coverage belongs to the HUD sections; only the first-run gate is graded here |

---

## Open gaps found while writing

1. **Closed (H273, 2026-09-24):** the hub now loads its `.env` files before anything it starts reads
   (serve.py before it builds the server, the lifespan before its boot guards), the guards read the
   tokens at call time, and the MCP transport too; `nerva doctor` names each key's layer and says when a
   `.env` value is not in effect. The original observation, kept for the record:
   **`.env` cannot supply `JARVIS_ADMIN_TOKEN` / `JARVIS_USER_TOKEN` / `DEV_MODE`.** `ADMIN_TOKEN`
   (`agents/web.py:62`), `USER_TOKEN` (`agents/web.py:147`), `RATE_LIMIT_PER_MIN`
   (`agents/web.py:218`) and `DEV_MODE` (`agents/web.py:48`) are evaluated at **module import**, while
   `load_dotenv` runs much later inside `PluginManager.build()`
   (`agents/core/plugin_manager.py:71-80`, called from `load_agents()` in the app lifespan). A token
   written only into `.env` therefore never activates — the hub silently stays in the localhost-only
   dev posture. `docs/COWORK_QA_RUNBOOK.md` §8 explicitly advises "pre-set the keys/tokens in `.env`".
   Observation only; ENV-039 measures it.
2. **Closed (H273, 2026-09-24): a `JARVIS_HOME` set only in `.env` is never applied.** `settings_db.DB_PATH`
   is bound at import (`DB_PATH = data_path("settings.db")`), so a `.env` value split the state across two
   roots. The load now records `JARVIS_HOME`, `JARVIS_MEMORY_DIR` and `JARVIS_APP_ROOT` from a file with a
   note and keeps them out of the environment: set them in the process environment.
3. **Closed (H623, 2026-12-28): every installer refuses a Python below 3.12.** `scripts/bootstrap.py` names the
   reason (`python_too_old:3.11<3.12`) for `install.sh` and `INSTALL.bat`, and `install.ps1`, which went its own
   way with the loose requirements until then, looks for 3.12 or newer and hands over to the same program.
4. **Three different backend test counts are in circulation.** `install.sh:53-54` says "The full
   ~3,800-test offline suite runs with `--dev`"; `docs/MANUAL_TESTING.md`'s preamble says **5,406**
   while its own §J and `project-status.json` → `tests.backend` (the generated,
   `status_sync.py`-owned figure) both moved on. Cosmetic doc drift, but it is exactly the kind of
   number a tester compares against and then files as a finding. ENV-086 pins the JSON as authority.
5. **`docker-compose.yml` requires a `.env` file to exist** (`env_file: - .env`) yet nothing in the
   repo ships one and `MANUAL_TESTING.md` §A does not mention copying `.env.example` first —
   `docker compose up` on a fresh clone fails before any container starts.
6. **The compose container binds `0.0.0.0` through a raw uvicorn CLI flag**, which is precisely the
   residual `agents/core/boot_guards.py:12-15` documents as invisible to the guard. The container is
   therefore network-exposed with no bind-guard warning, and (per gap 1) tokens supplied only via
   `.env` inside the image would not activate — though compose's `env_file` does inject them as real
   env vars, so ENV-027 should pass. (Gap 1 is closed since H273: a `.env` read by the hub itself now
   supplies the tokens too, ENV-039.)
7. **`INSTALL.bat` clones from a hardcoded repo URL** (`INSTALL.bat:21`,
   `https://github.com/andrei649/jarvis-hub.git`). If the repo is renamed as part of the Nerva rename
   (CLAUDE.md notes the rename is an owner task), the one-click Windows installer breaks silently.
8. **`update.json` in the repo root is gone (removed 2026-09-22) — it was never an updater manifest.**
   It was the JSON summary that `scripts/update_thirdparty.py --json` prints to stdout, which the
   bump step of `.github/workflows/thirdparty-autoupdate.yml` used to `tee` into the checkout and
   `peter-evans/create-pull-request` then committed next to the vendored change: #686 brought it in
   on 2026-07-18 as the codebase-memory-mcp 0.8.1 → 0.9.0 summary, #942 rewrote it on 2026-08-26 for
   Superpowers 6.1.1 → 6.2.0 and #1183 on 2026-09-21 for 6.2.0 → 6.3.0 — nothing else ever touched
   the file, so this item's original 2026-07-25 wording ("names `codebase-memory-mcp`") was accurate
   when written and went stale with #942. The workflow now writes that summary to
   `$RUNNER_TEMP/update.json` and reads it back from there, so nothing in the tree produces the file
   any more; `tests/test_update_thirdparty.py::test_workflow_keeps_its_update_artifact_out_of_the_tree`
   pins both halves (the `tee` target and the read-back are `$RUNNER_TEMP`-anchored, no non-comment
   line of the workflow writes `update.json` anywhere else, and the repo root carries no such file).
   An `update.json` in the root is a stray from a hand-run `tee`, not Nerva's update descriptor —
   Nerva has none. Item number kept so cross-references hold.
9. **`/api/cognition` synthesizes a placeholder from `INTENT_RULES` when nothing has been routed yet**
   (`agents/core/routers/ops.py:117-138`). It is labelled `source: "standby"` with `confidence: 1.0`,
   which is *almost* honest — but a confidence of 1.0 on a decision that never happened is exactly the
   shape of value a HUD panel might render as a real signal. ENV-084 checks the label; a reviewer
   should decide whether `confidence: 1.0` on standby is acceptable.
10. **The rotating file log is outside the retention sweep.** `agents/core/log.py:36-45` notes that
    root-logger records can include request-derived content (e.g. a voice-transcript preview) and that
    this file is **not** covered by the H23.10 retention sweep, bounded only by
    `max_bytes × backups`. With an in-repo data root (the default) the log lands inside the git
    checkout. Worth an owner decision, not a test. **Decided 2026-09-01 (owner):** accept the bound
    (opt-in/default-off, bounded only by `max_bytes × backups`; any box that turns it on sets
    `JARVIS_HOME` off the checkout and uses `WARNING` level); no sweep coverage or path change.
11. **`docs/GPU_RUNBOOK.md` told the owner to set two env vars that are never read. Fixed 2026-12-24.** Its
    H12.14 step 3 named `HOWARD_OLLAMA_MODEL` and `HOWARD_OLLAMA_URL`. Both are plain module constants
    (`agents/core/llm/model_config.py`) that no setting changes, so following it silently did nothing. The
    runbook now copies the model to the name Howard asks for, and `tests/test_gpu_runbook_commands.py`
    refuses a variable in its three sections that the code does not read.
12. **Retired 2026-11-25** — **README and `install.ps1` still describe the companion stacks as opt-OUT.** `README.md` §Run calls
    WorldView "auto-started by START.bat/start.sh" and says the Signal Layer is opted out with
    `JARVIS_SIGNAL_LAYER=0`; `install.ps1:84` prints `JARVIS only: set JARVIS_WORLDVIEW=0 then
    START.bat`. Both launchers are opt-**in** (`START.bat:40,45` and `start.sh:10,28` test for `=1`).
    A tester following the README will hunt for a stack that was never going to start. Cosmetic, but it
    cost time to establish which was true.
13. **`GET /api/status` reports a registry count computed at import; `/readyz` reports the live roster.**
    `agents/core/routers/status.py:97-98` returns `AGENT_COUNT`, which
    `agents/__init__.py:9-30` computes from `agents/_system/agents.yaml` **at import time** with a
    hardcoded fallback of 17 on any exception. `routers/ops.py:61-62` counts `orch.agents`. If an agent
    fails to load — or if the YAML is unreadable and the fallback fires — `/api/status` still answers
    `agents: 17` while the live roster is smaller. Not fabrication in the SOUL sense, but it is a
    surface that can read healthier than reality, and `MANUAL_TESTING.md` §A uses `/status` version +
    agents as its boot proof. ENV-025/ENV-065 cross-check them for exactly this reason.
14. **`OWNER_TEST_DRIVE.md` Session 0 names the wrong cognition route.** It says "`GET /api/cognition`
    shows enabled". That route returns the last routing/cognition *context* and has no `enabled` field
    (`agents/core/routers/ops.py:113-139`); the flag lives on `GET /api/cognition/status`
    (`agents/core/cognition/api.py:28-34`). `COWORK_QA_RUNBOOK.md` §2 repeats the same `curl`. Anyone
    verifying the posture flip by that route gets a routing blob and no answer. ENV-077/ENV-146 use the
    correct one.
15. **Could not verify — `/api/health/components` output shape with services down.** The route exists
    (`routers/status.py:51-59`, tier **open**) with a `registry unavailable` fallback, but no dedicated
    test file was found and the component keys/values could not be enumerated from source alone.
    ENV-074/ENV-123 are written to **record** the output rather than assert an exact shape.
16. **Could not verify — request-body size limits.** ENV-132 has no concrete expected value: no
    body-size cap was found on the admin-settings path in `agents/web.py` (the chat path is bounded by
    `ChatRequest.message` `max_length=4096` plus a non-blank validator). A tester must measure and report
    whether 10 MB is rejected, buffered, or fatal.
17. **Closed — "port already in use" ergonomics (H042).** `serve.py` now runs `probe_bind(host, port)`
    in `main()`, after the posture guards and before the bind. A taken port names the cause and the next
    command on stderr and exits **12** (`EXIT_PORT_IN_USE`); `EACCES` on a privileged port exits **13**
    (`EXIT_PORT_DENIED`). Both are distinct from uvicorn's `STARTUP_FAILURE` (3), which it uses for
    *every* startup failure — that collision was the actual defect. ENV-122 now **asserts** the string
    and the exit code instead of recording them (`tests/test_h2311_operability.py`, the
    `test_probe_bind_*` block). Both exit codes are asserted **by execution**, not by reading the branch:
    the 13 path runs in a child dropped to an unprivileged uid with `setpriv`, because the test box is
    root and a sub-1024 bind simply succeeds there. Three things the probe deliberately does **not** do.
    (a) It does not reserve the port — a diagnostic, not a lock, so losing the probe-to-bind race falls
    back to the old raw error. (b) It does not bind more strictly than uvicorn does: on POSIX it sets
    `SO_REUSEADDR` because `uvicorn.Server.startup` binds via `loop.create_server`, where asyncio sets it
    too; omitting it would make the probe refuse a port merely holding a TIME_WAIT connection from the
    instance the owner just stopped — a boot uvicorn would have completed. (The Windows half of that flag
    choice is read off asyncio's `reuse_address = os.name == "posix"` line and has never been run here;
    the test skips off POSIX and the docstring says so.) (c) It never turns an unexpected failure into a
    refusal: the whole probe — **the socket constructor included** — sits inside the guarded region, so
    any `OSError` outside the two named arms is swallowed and uvicorn stays the authority. That arm is
    load-bearing rather than theoretical: `JARVIS_HOST=::1` on a box with no IPv6 stack raises
    `EAFNOSUPPORT` from `socket.socket()` itself, and a first cut that built the socket *above* the `try`
    turned uvicorn's one-line `could not bind on any address out of [('::1', 8080, 0, 0)]` + exit 3 into
    an 8-frame traceback + exit 1 — the diagnostic making the boot worse than no diagnostic.
    **Known limit, in the safe direction:** the probe picks one address family from the host string,
    while uvicorn binds every address `getaddrinfo` returns, so a dual-stack name like `localhost` is
    probed on v4 only and can miss a conflict held on the v6 address. It misses *silently* — uvicorn then
    reports it exactly as it does today. Starting in the background, "is it running" and "stop it" are
    `nerva hub start|status|stop` (ENV-186).
18. **Could not verify on this machine (all deferred to the owner's box):** anything requiring
    Windows (`INSTALL.bat`, `START.bat`, `UPDATE.bat`, `install.ps1`, `smoke.ps1`,
    `deploy/windows/install-service.ps1`), an NVIDIA GPU (`_sys_info`'s `nvidia-smi` branch), real LM
    Studio/Ollama probes, `docker compose` behaviour, the PyInstaller build in `packaging/nerva.spec`
    + `scripts/build_exe.py`, and the actual test counts (the counts were read from
    `project-status.json`, not re-collected here — the authoring environment is below the project's own
    Python floor, which is itself why ENV-086 insists on a persistent 3.12 shell).
19. **Line numbers move.** Every `file:line` pointer in this section was read at the working-tree
    revision it was written against. Re-grep the quoted symbol, JSON key or label text before relying
    on a number — the identifiers and literal strings are the stable part, the line numbers are not.
