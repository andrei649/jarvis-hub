# Compatibility & Versioning Contract

> What "a version" promises, which versions are supported, how things are
> deprecated, and which platforms are supported. (H23.14)
>
> The canonical version is **`agents.__version__`** (single-sourced; surfaced in
> `GET /status` and the OpenAPI metadata — CDX-4). The current release line is
> tracked in [`STATUS.md`](../STATUS.md); the forward plan is the version roadmap
> in the [version roadmap](../BACKLOG.md#version-roadmap).

## Versioning scheme — Semantic Versioning

Nerva follows [Semantic Versioning 2.0.0](https://semver.org): `MAJOR.MINOR.PATCH`.

- **MAJOR** — incompatible API/behavior changes.
- **MINOR** — backward-compatible features.
- **PATCH** — backward-compatible fixes.

**Before 1.0.** Per SemVer §4, while the version is `0.y.z`
*anything may change*: a `0.MINOR` bump (e.g. `0.11 → 0.12`) may include breaking
changes. We still aim to call them out in the release notes / UPGRADE notes, but
do not treat a `0.x` minor as a stability guarantee. The strong compatibility
promises below take full effect at **1.0.0**.

### What the public surface is

The compatibility contract covers:

- the **HTTP API** (the route + OpenAPI surface, frozen by the parity guards in
  `tests/test_route_parity_guard.py` / `tests/test_openapi_parity_guard.py`),
- documented **environment variables** and **`/admin` settings**,
- on-disk **data formats** (covered forward by the migration framework, H23.7).

Internal modules, private helpers (leading `_`), and anything marked experimental
are **not** part of the contract and may change at any time.

**Trust boundary — one user per install (1.x).** The contract assumes a single user per
install (H23.23, ratified 2026-09-01 — [decision](decisions/2026-07-11-single-user-1.0.md)):
there is no per-user identity, isolation or multi-tenant surface in the 1.x API, settings or
data formats, and none is promised. A second person gets a second install; per-user isolation
is a post-1.0 horizon that opens only when a design partner needs several distinct people on
one shared install.

## Supported versions

From 1.0.0 the support window is **rolling**: the current `MAJOR.MINOR` line plus the
**one prior minor**, which keeps receiving security fixes for **90 days** after its
successor ships. Anything older is not back-patched — upgrade to the current line.

| Version line | Status |
|--------------|--------|
| `1.0.x` (current) | ✅ Supported |
| `0.x` (pre-1.0 beta) | ❌ Not supported — upgrade to `1.0.x` |

1.0.0 is the first release under this policy, so there is no prior minor in the window
yet. The `0.x` beta lines are end-of-life at 1.0.0 and are not back-patched.

## Deprecation policy

When a public surface (an endpoint, env var, setting, or documented behavior) is
going away:

1. It is **marked deprecated** in the release notes / [UPGRADE notes](#upgrade-notes)
   and keeps working for **at least one full minor release**.
2. While deprecated it emits a **runtime warning** (log line / response header /
   `/admin` note) so operators see it before it's removed.
3. It is **removed no earlier than the next minor** after deprecation, and the
   removal is called out in that version's UPGRADE notes.

Security-critical changes may move faster; those are documented in
[`SECURITY.md`](../SECURITY.md).

### Upgrade notes

Per-version migration notes (breaking changes, required actions) live in the
release notes and [`UPGRADE.md`](UPGRADE.md#version-notes) (H23.18). On-disk schema
changes are applied forward automatically on startup by the migration framework
(H23.7); the pre-upgrade backup (H23.8) is your rollback. For example, company-mode
runs in flight when you upgrade to the version that pins each run's approved plan
stop once with a plain reason, and older code rolled back over that database reads
those runs as tampered — see [`UPGRADE.md`](UPGRADE.md#company-mode-runs-in-flight-when-you-upgrade-h464ch464d).

## Platform matrix

| Component | Supported | Notes |
|-----------|-----------|-------|
| **Python** | **3.12+** | Official floor (decided 2026-09-01: keep 3.12); the CI matrix runs 3.12 only. `requirements-beta.txt` carries a `numpy` version marker (`numpy>=2.0,<2.5` when `python_version < "3.12"`, because `numpy >= 2.5` requires 3.12) as a **courtesy** so an install does not break on a 3.11 box — but 3.11 is **unsupported and untested in CI**, and 3.10 and older are not supported. |
| **OS (hub)** | Linux · macOS (incl. **Apple Silicon**) · Windows 11 | Pure-Python + FastAPI. `install.sh` covers macOS/Linux; Windows has a one-click launcher. Apple Silicon (M-series) is supported. On macOS, CI runs only the parts that touch the system itself; the rest is checked by the community, and a report from a real run on an M-series Mac is still wanted. Run local models there via LM Studio/Ollama on unified memory. The CI matrix runs Ubuntu + Windows. Windows 10 is untested (Win 11 is the supported baseline). Service templates: [`deploy/`](../deploy/). What works on Windows itself and in WSL 2: [`WINDOWS.md`](WINDOWS.md). |
| **Local LLM** | LM Studio or Ollama | Local-first; cloud is opt-in, per-agent. |
| **Model providers** | LM Studio · Ollama · Anthropic · OpenAI · Gemini · **OpenRouter** · any **OpenAI-compatible** endpoint | Keys stay local (`.env`), called directly — no owner relay (see [`SECURITY.md`](../SECURITY.md)). Switch with `/model`; OpenRouter via `agents/core/llm/openrouter.py`. A **subscription (ChatGPT Plus / Claude Pro) is not an API key** and cannot be used. |
| **Usage profile** | `balanced` (default) · `gaming` · `ai` · `multimedia` · `admin` · **`headless`** | `JARVIS_SYSTEM_PROFILE=…`. `headless` = lean server/TUI/low-VRAM (8GB) posture: heavy media features off, autonomy on, local-light models. |
| **Node.js** | 20+ | Only for the optional WorldView (4D OSINT) sub-app. The hub runs without it. |
| **Docker** | optional | Required only for the containerized code **sandbox** and the WorldView infra, or to run Nerva itself in a [container](CONTAINER.md) (Compose 2.24+). |
| **GPU** | optional | CPU/quantized models work; GPU-gated features (fine-tune, speculative decoding) are a separate track (0.18). Per-tier throughput: the measurement protocol and the table are in [`HARDWARE_BENCHMARKS.md`](HARDWARE_BENCHMARKS.md). The 24 GB and CPU-only rows are measured; the 8, 12 and 16 GB rows are not. |

## Support tiers

What each tier promises, and what checks it. A system is "supported" in the sense of this page when
it is in Tier 1 or Tier 2.

| Tier | Systems | What it means | What checks it |
|------|---------|---------------|----------------|
| **Tier 1** | Ubuntu (current LTS, x86-64) · Windows 11 (x86-64) | A fault in the install, the start or an upgrade is a release fault: it is fixed before the next release. | The test suite on every pull request (`ci.yml`), a real start on Windows on every merge (`smoke.yml`), and the install run below. |
| **Tier 2** | macOS (Apple Silicon; Intel by reports only) · other Linux distributions with glibc and Python 3.12+ · WSL2 · the container image (Linux host) | Expected to work, and repaired when it does not. A release does not wait for it. | Apple Silicon: the install run and the Apple run below, and the other jobs named `native`. WSL 2: the job behind [WINDOWS.md](WINDOWS.md#how-this-page-is-kept-true). The rest: reports. |
| **Unsupported** | Windows 10 and older · Alpine and other musl systems · 32-bit systems · Python 3.11 and older · Android and Termux as a hub | May work; nothing checks it and a fault there is not a release fault. The installer refuses an old Python by name (`python_too_old`). | Nothing. |

**The install run** (`.github/workflows/h623-install-native.yml`, `scripts/install_acceptance.py`) uses
the real installers in empty folders on Ubuntu, macOS and Windows, each time twice from nothing:
install, start, change a setting, upgrade from the last release and to the next version, take packages
and the Python of the environment away, repair with the commands the doctor prints, uninstall, and
check after each step that the data is there. It runs when an installer changes, on Mondays, and on
request. GitHub's Windows machine is Windows Server, which shares its system with Windows 11.

**The Apple run** (`.github/workflows/macos-install-native.yml`, `tests/test_macos_install_native.py`) is on
GitHub's Apple machine. `./install.sh --no-start` has to pass its own check, the installed copy has to name the
graphics chip `apple` with a memory figure, and the hub it starts has to answer one chat message with
`qwen2.5:0.5b` on Ollama. It runs when the installer, the start script, the chip probe or the
model router changes, and on request, not for every change to Nerva; a skipped part fails it.
That machine is a virtual one with 7 GB of memory, and when the model does not run on its graphics chip, the run
uses the processor and says so. It shows that these three work, not how fast, and it does not replace a person's
own Mac.

## Where Nerva is installed

`python scripts/doctor.py` finds out how a copy was installed (the `install_method` row) and prints the
commands that update and repair that copy. **Settings → Restart and update** shows the same.

| Method | How it is recognised | Program | Data (default) | Update | Repair |
|--------|----------------------|---------|----------------|--------|--------|
| `git` | a `.git` in the program folder | the checkout, `~/nerva` from the one-line installer | `memory_logs/` in it | `UPDATE.bat`, `python3 scripts/update_repair.py --update`, or from inside Nerva | `UPDATE.bat repair`, `python3 scripts/update_repair.py --files` |
| `archive` | the program's files and no `.git` | the folder you unpacked | `memory_logs/` in it | unpack the next release over it, then run the installer again ([how](UPGRADE.md#from-a-release-archive)) | as for `git`; missing program files come from the archive |
| `container` | the container's own marks, or `NERVA_CONTAINER` | the image | the volume at `/data` | build or pull the new image and start it again with the same volume | the same, with `--force-recreate` |
| `packaged` | Nerva runs as an executable | `%LOCALAPPDATA%\Programs\Nerva` | `Documents\Nerva` | build it again and run its installer ([PACKAGING.md](PACKAGING.md)) | the same |
| `homebrew`, `winget` | the folder is in Homebrew's `Caskroom` or winget's `Packages` | that folder; neither offers Nerva [yet](OFFICIAL_SOURCES.md) | `memory_logs/` in it, **which an upgrade deletes**: the doctor warns and prints the steps that move it out first | the package manager | as for `git` |
| `unknown` | none of these | - | - | nothing is guessed: [INSTALL.md](INSTALL.md) lists the ways to install it | - |

An LXC or `systemd-nspawn` container is run like a computer of its own, so the folder decides there.

Two ways to lay out an install from source:

| | For you alone | For a system, with a service user |
|---|---|---|
| Program | `~/nerva` (or any folder of yours), owned by you | `/opt/jarvis-hub`, owned by the account that installs updates |
| Data | `memory_logs/` in the program folder, or `NERVA_HOME` | `/var/lib/jarvis-hub` (`JARVIS_HOME`), owned by the service user |
| Settings from the environment | `.env` in the program folder | `/etc/jarvis-hub/jarvis.env`, and pins in `/etc/nerva` |
| Started by | `./start.sh`, `START.bat`, or `nerva service install` (no root: a systemd user unit, a launchd agent or a Windows task) | the unit in [`deploy/systemd/`](../deploy/systemd/README.md) or the Windows service in [`deploy/windows/`](../deploy/windows/README.md) |
| Needs root | never | to install the unit, and to stop and start it |

In a folder that belongs to another account the doctor prints its commands with `sudo -u <that account>`,
and when a systemd unit or launch agent starts the folder, the commands that stop it before and start it
after.

## See also

- [`STATUS.md`](../STATUS.md) — current version + counts (snapshot source of truth).
- The [version roadmap](../BACKLOG.md#version-roadmap) — what is planned.
- [`SECURITY.md`](../SECURITY.md) — supported versions for security fixes + reporting.
- [`deploy/`](../deploy/) — service templates (systemd / Windows).
