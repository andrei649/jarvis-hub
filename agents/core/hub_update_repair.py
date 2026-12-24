"""Repair an install, and update it, at the computer it runs on with no hub running (H695, H624).

``nerva update repair`` and ``UPDATE.bat`` end here; ``scripts/update_repair.py`` comes first when even
this module may not load. The hub's own updater (:mod:`hub_update_apply`) keeps the record, the
backup, the rollback and every rule; this module adds what a person needs when the hub is down:

* :func:`diagnose` names each part an update depends on and what is wrong with it: git, pip, the
  update that was cut off (and at which step), the packages against the pinned lock, the code files;
* :func:`repair` puts them right in that order. It installs only what the lock pins, moves files
  back only where nothing of the owner is in them, and never writes the data. The backup from
  before an update is staged for the next start only when the new version had run on the data;
* :func:`apply_offline` updates to the newest commit of the branch the checkout follows, through the
  same steps as an approved card, checks the new version on a temporary data folder, and leaves the
  last word to the next start: it verifies itself or goes back.

Not reachable from an agent: a running hub refuses all of it (``hub_running``), and so does the hub
of any other profile that runs this code.
"""
from __future__ import annotations

import logging
import subprocess  # nosec B404 - fixed argv, no shell
import sys
import tempfile
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from agents.core import hub_update, hub_update_apply, install_identity, paths
from scripts import bootstrap, update_repair

logger = logging.getLogger("jarvis.hub_update_repair")

Say = Callable[[str], None]
UpdateRefused = hub_update_apply.UpdateRefused


def _part(name: str, problem: str | None = None, fix: str | None = None, detail: str = "") -> dict:
    return {"part": name, "ok": problem is None, "problem": problem, "fix": fix, "detail": detail}


def _lock_text() -> str | None:
    try:
        return (hub_update.repo_root() / hub_update_apply.DEPENDENCY_LOCK).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


def _git_part(git_install: bool) -> dict:
    if not git_install:
        return _part("git", detail="this install is not a git checkout")
    code, out, _ = hub_update._git("--version")
    if code != 0:
        return _part("git", "git is not installed, or the installed one does not start",
                     update_repair.GIT_MISSING)
    used = hub_update._GIT_PROGRAM["path"]
    return _part("git", detail=out + ("" if used == "git" else f" ({used}; the one on the PATH does not run)"))


def _pip_part() -> dict:
    if sys.prefix == sys.base_prefix:
        return _part("pip", "this Python is not the environment of the install",
                     "python scripts/update_repair.py finds the right one, or makes it")
    if not update_repair._starts([sys.executable, "-m", "pip", "--version"]):
        return _part("pip", "pip is missing or damaged", "repair puts it back")
    return _part("pip", detail=sys.prefix)


def _update_part() -> dict:
    record = hub_update_apply.current()
    if record is None:
        return _part("update", detail="none in progress")
    where = f"{str(record.get('from'))[:12]} -> {str(record.get('to'))[:12]}"
    if hub_update_apply.cut_off(record):
        if worker := hub_update_apply._worker(record):
            return _part("update", f"process {worker} is working on it", "wait until it has finished", where)
        step = record.get("interrupted_at") or update_repair.step_of(record)
        return _part("update", f"cut off while {step}",
                     "repair goes back to the version before it, with your changes to the code",
                     f"{where}, {record.get('kind')} {record.get('id')}")
    if record.get("phase") == "rolled_back_restarting" and record.get("dependencies_restored") is False:
        return _part("update", "went back, but the previous packages are not in place", "repair installs them", where)
    return _part("update", detail=f"{where}: waits for the next start of Nerva, which checks it")


def _packages_part() -> dict:
    text = _lock_text()
    if text is None:
        return _part("packages", f"{hub_update_apply.DEPENDENCY_LOCK} cannot be read",
                     f"git checkout HEAD -- {hub_update_apply.DEPENDENCY_LOCK}")
    bad = update_repair.package_problems(text)
    if not bad:
        return _part("packages", detail="as the lock pins them")
    shown = ", ".join(f"{name} ({why})" for name, why in sorted(bad.items())[:8])
    return _part("packages", f"{len(bad)} not as the lock pins them: {shown}" + (", ..." if len(bad) > 8 else ""),
                 "repair installs the pinned ones")


def _files_part(git_install: bool) -> dict:
    if not git_install:
        return _part("files", detail="this install is not a git checkout")
    short, missing = update_repair.damaged_code(hub_update.repo_root(), hub_update_apply._raw_git)
    if short:
        return _part("files", f"{len(short)} code file(s) cut short: {', '.join(short[:5])}",
                     "repair puts them back as this version has them")
    note = f"missing, if you did not delete them: {', '.join(missing[:5])} (repair --files)" if missing else "whole"
    return _part("files", detail=note)


def diagnose() -> dict:
    """Every part an update depends on, in the order it is repaired. Changes nothing."""
    git_install = hub_update._install_kind() == "git"
    parts = [_git_part(git_install), _pip_part(), _update_part(), _files_part(git_install), _packages_part()]
    return {"ok": all(part["ok"] for part in parts), "parts": parts}


@contextmanager
def _alone(say: Say):
    """No hub runs this code, and none starts on this data while the work goes on."""
    root = paths.install_root()
    profiles = paths.profiles_root(root)
    homes = [root, *(sorted(profiles.iterdir()) if profiles.is_dir() else ())]
    mine = paths.data_root()
    for home in homes:
        if home != mine and install_identity.hub_lock_taken(home):
            raise UpdateRefused("hub_running", f"Nerva runs on {home}: stop it first")
    try:
        install_identity.acquire_hub_lock()
    except install_identity.HubAlreadyRunning as exc:
        raise UpdateRefused("hub_running", f"Nerva runs on this data ({exc}): stop it first") from None
    hub_update_apply._SAY["to"] = say
    try:
        yield
    finally:
        hub_update_apply._SAY["to"] = None
        install_identity.release_hub_lock()


def repair(say: Say, *, files: bool = False) -> dict:
    """Put right what :func:`diagnose` names, and return a new diagnosis with ``receipt`` when an
    update was cut off. Raises :class:`UpdateRefused` while a hub runs."""
    from agents.core import backup

    before = {part["part"]: part for part in diagnose()["parts"]}
    receipt = None
    with _alone(say):
        for part in before.values():
            if not part["ok"]:
                say(f"{part['part']}: {part['problem']}")
        if not before["git"]["ok"]:
            return diagnose()
        if not before["pip"]["ok"] and sys.prefix != sys.base_prefix:
            _put_pip_back()
        record = hub_update_apply.current()
        if hub_update_apply.cut_off(record):
            if not before["update"]["ok"] and "is working on it" in before["update"]["problem"]:
                raise UpdateRefused("update_in_progress", before["update"]["problem"])
            for problem in backup.load_hub_keys():       # a data restore may need the hub's key
                logger.warning("%s", problem)
            receipt = hub_update_apply.settle_offline(hub_update_apply.recover_cut_off(record))
        if hub_update._install_kind() == "git":
            short, missing = update_repair.damaged_code(hub_update.repo_root(), hub_update_apply._raw_git)
            if back := short + (missing if files else []):
                update_repair.restore_code(hub_update.repo_root(), back, hub_update_apply._raw_git)
                say(f"files: put back {', '.join(back[:10])}")
        _put_packages_right(say)
        receipt = _packages_are_back(receipt) or receipt
    after = diagnose()
    if receipt is not None:
        after["receipt"] = hub_update_apply._public(receipt)
    return after


def _put_pip_back() -> None:
    subprocess.run([sys.executable, "-m", "ensurepip", "--upgrade", "--default-pip"],  # nosec B603
                   stdin=subprocess.DEVNULL, capture_output=True, timeout=300, check=False)


def _put_packages_right(say: Say) -> bool:
    text = _lock_text()
    if text is None or not update_repair.package_problems(text):
        return text is not None
    log = hub_update_apply._Logger(None, {}, say)
    return hub_update_apply.install_dependencies(log) and hub_update_apply.reinstall_damaged(log)


def _packages_are_back(receipt: dict | None) -> dict | None:
    """An update that went back without its packages is whole again once they are here."""
    record = hub_update_apply.current()
    if record is None or record.get("phase") != "rolled_back_restarting" \
            or record.get("dependencies_restored") is not False or not _packages_part()["ok"]:
        return None
    record["dependencies_restored"] = True
    hub_update_apply._drop_needed(record, hub_update_apply._DEPS_WORDS)
    hub_update_apply._save_current(record)
    return hub_update_apply.settle_offline(record)


# ── the update ─────────────────────────────────────────────────────────────────

def _fetch(say: Say) -> None:
    code, upstream, _ = hub_update._git("rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    remote = hub_update._remote_of(upstream) if code == 0 else None
    if remote is None:
        raise UpdateRefused("no_upstream", "the branch of this checkout follows no other one")
    say(f"asking {remote} for new commits")
    code, _, err = hub_update._git("fetch", "--prune", "--no-recurse-submodules", remote,
                                   timeout=hub_update.FETCH_TIMEOUT_S)
    if code != 0:
        raise UpdateRefused("fetch_failed", hub_update.clean_line(err.splitlines()[-1] if err else "no answer"))


def smoke(root: Path) -> str | None:
    """Start the new version on a temporary data folder and ask it one thing: the problem, or None.
    A process of its own, because this one has loaded the version before it."""
    with tempfile.TemporaryDirectory(prefix="nerva-update-check-", ignore_cleanup_errors=True) as home:
        env = {**hub_update._git_env(), "JARVIS_HOME": home, "PYTHONUTF8": "1"}
        try:
            bootstrap.run_install_smoke(Path(sys.executable), root, env=env)
        except bootstrap.BootstrapError as exc:
            return exc.detail or exc.reason
        except OSError as exc:
            return type(exc).__name__
    return None


def apply_offline(say: Say, *, stash: bool = False, check: Callable[[Path], str | None] | None = None) -> dict:
    """Update to the newest commit of the followed branch: ``{"status": "updated"|"up_to_date"|
    "failed", "plan", "receipt"}``. Raises :class:`UpdateRefused` before anything changed."""
    from agents.core import backup

    if hub_update._install_kind() != "git":
        raise UpdateRefused("not_a_git_checkout", "this install is updated the way it was installed")
    with _alone(say):
        damaged = [part for part in diagnose()["parts"] if not part["ok"]]
        if damaged:
            raise UpdateRefused("damaged", "; ".join(f"{part['part']}: {part['problem']}" for part in damaged)
                                + ". Run `nerva update repair` first")
        if hub_update_apply.current():
            raise UpdateRefused("update_in_progress", "the last update waits for a start of Nerva that checks it: "
                                                      "start Nerva once")
        for problem in backup.load_hub_keys():
            logger.warning("%s", problem)
        if hub_update_apply.trust_unreadable():
            raise UpdateRefused("trust_unreadable", "the pinned signing keys cannot be read: pin them again "
                                                    "(`nerva update trust`, with Nerva running)")
        _fetch(say)
        plan = hub_update_apply.plan(None, "stash" if stash else "refuse")
        refused = [why for why in plan["refused"] if why not in ("restart_manual", "no_trust_configured")]
        if refused == ["up_to_date"] or (plan["to"] and plan["from"] == plan["to"]):
            return {"status": "up_to_date", "plan": plan, "receipt": None}
        if refused:
            raise UpdateRefused(refused[0], _why(refused, plan))
        say(f"{str(plan['from'])[:12]} ({plan['from_version']}) -> {str(plan['to'])[:12]} ({plan['to_version']}): "
            f"{plan['commit_count']} commit(s), {plan['file_count']} file(s)")
        if not plan["trust"]["configured"]:
            say("no signing key is pinned (`nerva update trust`), so the signature of this version is not checked")
        say(f"data: {hub_update_apply._migration_line(plan)}")

        def last_step(receipt: dict, log: Any) -> dict:
            log("checking the new version on a temporary data folder")
            problem = (check or smoke)(hub_update.repo_root())
            if problem is None:
                log("the new version starts; the next start of Nerva checks it on your data and goes back if it fails")
                hub_update_apply._save_current(receipt)
                return receipt
            log(f"the new version does not start: {problem}")
            receipt["never_served"] = True
            back = hub_update_apply._auto_rollback(receipt, f"the new version does not start: {problem}",
                                                   restart=False, was_cut_off=True)
            return hub_update_apply.settle_offline(back)

        receipt = hub_update_apply._run_pipeline(hub_update_apply._plan_payload(plan), "owner (command line)",
                                                 None, None, offline=last_step)
    ended = receipt.get("result")
    return {"status": "updated" if ended is None and receipt.get("phase") == "restarting" else "failed",
            "plan": plan, "receipt": hub_update_apply._public(receipt)}


_WHY = {
    "dirty_tree": "you have changes to the code that are not committed ({files}). They are left as they are: commit "
                  "them, or update with --stash, which sets them aside in git and says how to get them back",
    "not_fast_forward": "your branch has commits of its own, so the newest version cannot simply follow it: "
                        "merge or rebase it yourself, then run this again",
    "detached_head": "the checkout is on no branch: `git switch main` first",
    "untrusted_target": "the newest commit is not signed by a key you pinned (`nerva update status`)",
}


def _why(refused: list[str], plan: dict) -> str:
    changed = ""
    if "dirty_tree" in refused:
        _code, out, _ = hub_update_apply._git("diff", "--name-only", "HEAD")
        names = out.splitlines()
        changed = ", ".join(names[:5]) + (", ..." if len(names) > 5 else "")
    return "; ".join(_WHY.get(why, why.replace("_", " ")).format(files=changed) for why in refused)


__all__ = ["apply_offline", "diagnose", "repair", "smoke"]
