# Maintenance Runbook — "if the owner disappears for a month"

> The bus-factor-1 mitigation from [REVIEW_YEAR_ONE](REVIEW_YEAR_ONE.md) §9.7, drafted by
> Fable 5 (2026-07-07, see [handoff](handoff-fable-2026-07-07.md) §4.6). Everything here is
> derived from the repo and its docs; items the drafter could not verify on the real
> Windows/RTX box are marked **[owner: verify]**. Correct those, then delete this note.

**Audience:** future-you after a long gap, a family member keeping the box alive, or a new
maintainer. **Goal:** keep the system *running and safe* with zero feature work.

---

## 1. What this is, in three lines

A local-first multi-agent AI assistant ("Nerva"): Python 3.12 + FastAPI on port
**8080**, talking to a local LLM via **LM Studio** (port 1234) or Ollama, with 16 agents,
a web HUD at `http://127.0.0.1:8080/`, and all personal state in local files. Cloud calls
are opt-in per agent; `frigga`/`ultron`/`howard` never leave the machine. A separate Node
stack (WorldView, ports 3000/4000) is optional and independent.

## 2. Start / stop / health

```bash
pip install -r requirements-beta.txt   # or: pip install --require-hashes -r requirements-beta.lock
python serve.py                        # canonical entry; HUD on http://127.0.0.1:8080/
python scripts/install_smoke.py --json # ~30s self-test: boot + /readyz + one fake turn
```

- Health probes: `GET /healthz` (liveness) · `GET /readyz` (readiness).
- Run as a service: `deploy/systemd/` (Linux) or `deploy/windows/install-service.ps1`
  (NSSM) — both documented in [`deploy/README.md`](../deploy/README.md). Start, stop, restore and
  remove for each of them and for Docker: [`SERVICE_LIFECYCLE.md`](SERVICE_LIFECYCLE.md).
- The production box is Windows + RTX 5090, LM Studio serving the local model
  **[owner: verify current model + LM Studio autostart setup]**.
- Stop: Ctrl+C / service stop — shutdown is bounded and drains in-flight requests
  (`JARVIS_SHUTDOWN_TIMEOUT`).

## 3. Where the state lives (the only things that can't be re-downloaded)

| Path | Contents |
|------|----------|
| `memory_logs/` | ALL runtime state: settings.db, checkpoints, audit log (Merkle), autonomy queue, embeddings cache, cognition stores |
| `agents/data/` | personal memory + ingested corpus |
| `agents/<id>/SOUL.local.md`, `HEARTBEAT.local.md` | personalized agent souls (gitignored; templates in git are generic) |
| `.env` | API keys/tokens (never in git) **[owner: verify where the box's copy is backed up]** |

Everything else is reproducible from git + `pip install`.

## 4. Backup & restore (do this before ANY upgrade or experiment)

```bash
python scripts/nerva.py backup create # the data folder in use, encrypted; the hub may be running
scripts/backup-data.sh                # the data folders of this checkout, encrypted → ./backups/ (backup-data.ps1 on Windows)
scripts/backup-data.sh restore <file> # restore (overwrites; stop the hub first)
python -m agents.core.data_export     # portable data export CLI (H23.9; also POST /api/admin/export)
```

The two backup commands encrypt, and name the key to keep: without it their archives cannot be
opened. `backup-data.sh backup --plain` (`-Plain` on Windows) writes a readable copy that
holds the stored credentials. An older release cannot open an encrypted `backup-data` copy, so
restore it before you check that release out. The restore drill is part of
[MANUAL_TESTING.md](MANUAL_TESTING.md). Forget/erase: `POST /api/admin/forget` or the CLI
(AUD-2) — clears memory at rest *and* live.

### The skill library (curator)

With the learning loop on, a nightly pass marks skills the agent made as stale after 30
idle days and archives them after 90. Nothing is deleted, and your own, imported, shipped
and pinned skills are left alone. In the console this is Trust → Skill curator; on the
command line:

| To | Run |
|----|-----|
| see what a pass would retire, and why | `nerva curator run --dry-run` |
| run it now (asks for your approval) | `nerva curator run` |
| read what past passes did | `nerva curator reports`, then `nerva curator reports ID` |
| undo a whole pass | `nerva curator rollback --ledger-id ID` (the report names it) |
| see what an undo would change | `nerva curator rollback --ledger-id ID --dry-run` |
| get one skill back | `nerva curator list-archived`, then `nerva curator restore ID` |
| clear an archive listed as `damaged` | `nerva curator purge --archive-id ID --days 1` |
| protect a skill | `nerva curator pin NAME` |
| stop the nightly pass | `nerva curator pause` (and `resume`) |
| delete old archives for good | `nerva curator purge --days 180` (never automatic; the bytes are saved first) |

An undo is whole or refused: when a skill's name is in use again it says so, and works once
you retire the newer skill. What you did to a skill since the pass (a pin, an edit, a restore)
stands. Undoing a retirement is final; to retire the skill again, run `nerva curator archive
NAME`. If the hub stopped in the middle of a pass, `nerva curator status` names it under
`cut_short`; undo it by that ID. That gives back only what the pass had retired. A skill whose
folder cannot be moved (open in another program, or a read-only parent folder) stays installed
and the pass names it. An archive in such a folder can still be restored; its old copy is
deleted by a later curator change. When a restore says `folder_in_the_way`, move away the folder
of that name in your skills folder: it is not a skill and holds files of its own. Restoring a whole snapshot (`rollback --backup-id`) also puts
back the pins and the pause of that moment; the preview lists each change. If the hub stops in the
middle of that, the next start puts the library back as it was and the history says so; a skill whose
place was taken meanwhile goes to the archive. An archive listed as `damaged` does not stop the
others: a backup leaves it out and names it, and only a purge that names its ID deletes it.

## 5. Upgrading

1. Backup first (§4). 2. `git pull` on `main` (CI is green-gated; every merge passed the
full offline suite). 3. Reinstall deps (`pip install -r requirements-beta.txt`).
4. Restart; DB schemas migrate automatically (`PRAGMA user_version`, H23.7 — never edit
shipped migrations). 5. `python scripts/install_smoke.py --json` must pass.
Contract & supported versions: [COMPATIBILITY.md](COMPATIBILITY.md) · [UPGRADE.md](UPGRADE.md).

## 6. When something is wrong (triage order)

The full symptom → cause → fix guide, with the ordered recovery sequence, the "feels
dumber" checklist, the Ollama / LM Studio failure modes and the scheduled-jobs tree, is
[TROUBLESHOOTING.md](TROUBLESHOOTING.md); `nerva doctor` links its section on every red
row. The short version:

1. **HUD dead / 503** → is the server up? `GET /readyz`. Restart via §2. Logs rotate under
   `memory_logs/` (`JARVIS_LOG_MAX_MB`/`JARVIS_LOG_BACKUPS`).
2. **Replies degraded / "LLM unavailable"** → LM Studio isn't serving. Open LM Studio, start
   the server, load the model (or chat "start LM Studio" — governed, H23.12 degrades
   gracefully meanwhile). Troubleshooting table: [ARCHITECTURE.md](ARCHITECTURE.md) §5.
3. **Autonomy doing something you don't like** → kill-switch: HUD Trust panel or
   `POST /api/security/kill-switch` — tasks hold, nothing is lost; disengage releases them.
4. **Weird behavior after an upgrade** → restore the pre-upgrade backup (§4), pin the
   previous tag, file the diff.
5. **Security worry** → `GET /api/security/posture` + audit log verify; docs:
   [THREAT_MODEL.md](THREAT_MODEL.md), [SECURITY.md](../SECURITY.md), [PRIVACY.md](PRIVACY.md).

## 7. Monthly minimum (≈30 min, keeps it alive indefinitely)

- [ ] `git pull` + restart + smoke (§5) — or consciously decide to stay pinned.
- [ ] Run a backup (§4); spot-check one restore per quarter.
- [ ] Glance at GitHub Dependabot/CodeQL alerts; merge the green dependency PRs. (If a merge is refused with
      *"a lock file already exists in the repository"*, it's transient — see §9.)
- [ ] `GET /api/metrics/north-star` still responds; interrupt budget ≤4/day holds.
- [ ] Nothing new listening on the network that you didn't configure (`GET /api/admin/network/calls`).

## 8. If handing to a NEW maintainer

Read in this order: [MOONSHOT.md](../MOONSHOT.md) (why) → [STATUS.md](../STATUS.md) (where)
→ [BACKLOG.md](../BACKLOG.md) (what's next) → [ARCHITECTURE.md](ARCHITECTURE.md) (how) →
[AGENTS.md](../AGENTS.md) (rules). AI assistants: start with `.claude/skills/jarvis-load-context`.
The non-negotiables are MOONSHOT §5 — local-first, opt-in cloud, strict-local agents stay
strict-local. CI enforces the rest (route parity, auth matrix, lockfiles, eval gate).

## 9. Git / GitHub: "a lock file already exists" & other merge/push errors

Hitting **`A lock file already exists in the repository, which blocks this operation from completing.`** when
merging a PR, pushing, or committing a file via the GitHub API/UI? It is a **transient HTTP 409**, not corruption
and not a file in the repo. GitHub serializes writes to a repo's git backend; when a previous write (a merge, a
push, a branch update, or a draft→ready flip fired in the same instant) is still in flight — or left a stale
`.lock` on a ref such as `refs/heads/main.lock` — the next write is rejected until the lock is released. GitHub
reaps stale ref locks automatically within seconds. (The tracked lock files in the tree — `*.lock`,
`package-lock.json`, `requirements*.lock` — are unrelated *dependency* locks; deleting them fixes nothing here.)

**Resolution ladder:**

1. **Retry after ~10–30s.** This clears it almost every time (it did for the H34.2/#726 merge — refused once,
   then clean on the second try).
2. **Don't fire two writes at the same ref at once:** e.g. converting a PR draft→ready and merging it in the same
   second, an auto-merge racing a manual merge, or two sessions/agents pushing the same branch. Serialize them.
3. **If it persists over several minutes:** re-fetch the PR *fresh* (not a cached view) and confirm it is not still
   a draft and `mergeable_state` is `clean`; check no branch-protection / merge-queue job is holding the ref. Then
   try a different merge method (`squash` / `merge` / `rebase` touch the ref slightly differently), or merge locally
   and push: `git fetch origin main && git checkout main && git merge --no-ff <branch> && git push`.

**Local look-alike (different cause, same words):** if a *local* git command says
`Unable to create '.git/…/index.lock': File exists`, a previous git process crashed or is still running. Confirm
none is running, then remove that one stale lock: `rm -f .git/index.lock`. This is a local filesystem lock, distinct
from the server-side ref lock above — the tree in this repo carries no stale `.git/*.lock` files by default.

## 10. Merge deadlock: a required check that will never report ("Expected — Waiting for status to be reported")

Distinct from §9. §9 is a *transient* 409 that clears on retry; this one is a **configuration
deadlock** that never clears on its own.

**Symptom.** A PR sits at `mergeStateStatus: BLOCKED` with one or more checks shown as
**"Expected — Waiting for status to be reported"**. Nothing is queued, nothing is running, and the
hourly `pr-auto-merge.yml` sweep never picks the PR up — that sweep merges only PRs GitHub reports
as CLEAN, so a permanently-BLOCKED PR is simply skipped forever.

**Cause.** Branch protection (or a ruleset) on `main` still lists **check names whose workflows no
longer produce them**. The 2026-08-29 de-gate (#981) removed the `pull_request:` trigger from — or
deleted outright — every PR-blocking workflow. A required name with no workflow behind it can never
post a status, so the PR can never go CLEAN. The repo half of the de-gate is done and verifiable in
the tree (`codeql.yml`, `e2e.yml` and the other heavy workflows have no `pull_request` trigger;
`security.yml` and `lockfile.yml` were deleted by #981 and **restored on 2026-09-02** by CTO
decision D1b — they post `Secret scan (gitleaks)`, `SAST (semgrep)`, `Dependency audit (pip-audit)`,
`SAST (bandit — blocking gate)` and `in-sync` on every PR again, and `ci.yml` posts `hud-v2-build`
on PRs — but none of them is *required* until the owner says so). The **settings** half is owner-side and is not
in the tree — `docs/OWNER_TASKS.md` itself notes that if #981 was merged via admin bypass rather
than by clearing the settings, the stale names are still there. This deadlock is what that looks
like.

**See what GitHub enforces.** One command reads it and changes nothing:

```
python scripts/check_repo_controls.py
```

It needs the `gh` program, signed in as an administrator of the repository. It reads both places where GitHub
keeps rules for `main` (rulesets, and the older branch protection) and says which one each rule comes from:
how many approvals are required, whether an old approval is dropped after a push, whether the last push needs
someone else's approval, and which checks are required. Next to each required check it says whether a workflow
of this checkout reports it on a pull request; a line with `no workflow in this checkout posts it` is the
deadlock of this section. The last part lists the differences from `selfdev-policy.json`. A part that it
could not read is marked `UNKNOWN`, and the exit code is then 1: that is not the same as "no rule".

**Resolution ladder:**

1. **Clear the stale names (the real fix, owner-only).** Settings → Rules / Branch protection for
   `main` → *Require status checks to pass* → remove the required status checks that no workflow
   emits. The exact
   list to drop is in [`OWNER_TASKS.md`](OWNER_TASKS.md) → "De-gate merges"; the per-group mapping
   of check name → workflow is the table in [`docs/restore/README.md`](restore/README.md). Also
   check *Require review from Code Owners* (CODEOWNERS was deleted — restore group I) and the
   CodeQL merge-protection ruleset (group K).
2. **Interim: admin-bypass merge.** Unblocks the one PR in front of you and leaves the deadlock in
   place for the next one. Use it to land the fix, not as the fix.
3. **If the gate is actually wanted back, restore BOTH halves.** Apply the workflow patch —
   the per-group patches live *inside* `docs/restore/dev-gates-restore-2026-08-30.zip` as
   `groups/<group>.patch` (unzip it outside the tree first; `docs/restore/README.md` has the exact
   commands and the current restored/archived status per group) — **and** re-add that group's
   check names in branch protection. Restoring one half reproduces the deadlock from the other direction: a required name
   with no workflow blocks everything, and a workflow with no required name blocks nothing while
   looking like a gate.

**Telling the two apart:** *"A lock file already exists"* → §9, transient, retry.
*"Expected — Waiting for status to be reported"* → this section, configuration, retrying forever
will not help.
