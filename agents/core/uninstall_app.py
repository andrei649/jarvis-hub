"""Uninstall from inside the app (H174): show exactly what goes, then remove exactly that.

The page asks :func:`summary` first. It reads the disk and answers, for each mode, the paths that
exist and would go, what stays and why a mode is not possible here. The list has a digest.

:func:`request` takes the mode, the digest of the list the owner saw and a typed name, and queues a
``system.uninstall`` card at the irreversible tier. Nothing is removed before a person accepts it,
and :func:`apply_approved` refuses when the list is no longer the one on the card.

The hub runs from the ``.venv`` that goes, so it cannot remove it itself. Once it has drained and
its stores are closed, ``serve.run_server`` runs :func:`hand_over`: on POSIX this process becomes
the interpreter that ``.venv`` was made with (same pid, so there is nothing to wait for); on
Windows that interpreter is started beside it and waits until this process is gone. It runs
:func:`main` below, which compares the digest once more and then removes the list.

A receipt beside the data folder says what was approved before the hub stops, and gets its result
at the end. A receipt without a result is a removal that did not finish.

The interpreter of :func:`main` has none of Nerva's packages: the module imports the standard
library, ``paths``, ``env_config`` and ``uninstall`` only, and everything else where it is used.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import logging
import os
import secrets
import sys
import threading
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agents.core import paths, uninstall
from agents.core.env_config import env_int

logger = logging.getLogger("jarvis.uninstall_app")

KIND = "system.uninstall"
DESKTOP, SOFTWARE, EVERYTHING = "desktop_app", "software", "software_and_data"
MODES = (DESKTOP, SOFTWARE, EVERYTHING)
#: The payload keys a card must still hold as they were queued.
_CARD_KEYS = ("operation", "mode", "target", "data_folder", "removes", "keeps", "list_id", "receipt")
#: The answer to the owner's request leaves before the hub stops.
STOP_DELAY_S = 0.5
#: Windows: how long the helper waits for the hub to be gone, and then for its files to be let go.
HUB_WAIT_S, FILE_WAIT_S = 180.0, 30.0
#: systemd gives a stopping unit ``TimeoutStopSec``; a backup of much data takes longer.
SYSTEMD_ROOM_S = 3600

TITLES = {
    DESKTOP: "Remove Nerva's desktop app",
    SOFTWARE: "Uninstall Nerva and keep your data",
    EVERYTHING: "Uninstall Nerva and erase your data",
}
#: What a path is, in the words of the card and the receipt. The page has its own, in two languages.
WORDS = {
    "program": "the installed program: Python and its packages",
    "service": "the background service that starts Nerva",
    "desktop_app": "the desktop app",
    "desktop_files": "what the desktop app stored: window state, cache, logs",
    "desktop_shortcut": "a shortcut or an icon of the desktop app",
    "desktop_build": "the desktop app built from source",
    "data": "your data; the safety copy named below is made first",
    "data_no_copy": "your data; no safety copy is left, because NERVA_FORGET_ARCHIVE_KEEP is 0",
    "code": "the folder with Nerva's source code; delete it yourself to remove the last of it",
    "your_data": "your data",
    "settings_file": "settings and keys you wrote into this file",
    "data_kept": "kept when data is erased: settings with stored keys, the audit log, locks",
    "profile_data": "the data of another profile",
    "safety_copy": "the encrypted safety copy of your data; delete it when you are sure",
    "keys": "the keys that open your backups and the safety copy",
    "package_manager": "belongs to the system's package manager",
    "other_service": "a service that was not made by `nerva service install`",
}
_ROLE = {"app": "desktop_app", "userdata": "desktop_files", "integration": "desktop_shortcut",
         "source_build": "desktop_build"}


def _windows() -> bool:
    return os.name == "nt"


# ── what goes ──────────────────────────────────────────────────────────────────

def _row(path: Path | str, what: str, action: str = "remove") -> dict:
    p = Path(path)
    row = {"path": str(p), "what": what, "kind": "link" if p.is_symlink() else uninstall._kind(p), "action": action}
    if row["kind"] == "link":
        row["to"] = os.readlink(p)
    return row


def service_files(root: Path) -> list[Path]:
    """The per-user service files that ``nerva service install`` wrote for this checkout."""
    from agents.cli import service_install

    found = []
    for kind, folder, pattern in (("systemd", service_install.USER_UNIT_DIR, "*.service"),
                                  ("launchd", service_install.LAUNCH_AGENTS_DIR, "*.plist")):
        with contextlib.suppress(OSError):
            for path in sorted(Path(os.path.expanduser(folder)).glob(pattern)):
                with contextlib.suppress(service_install.ServiceError, OSError):
                    if service_install._ours(service_install._read_existing(path) or b"", root, kind):
                        found.append(path)
    return found


def _copy_stays() -> bool:
    """Whether the safety copy made before an erase is still there after it: 0 keeps none, so that
    one is deleted again too."""
    return env_int("JARVIS_FORGET_ARCHIVE_KEEP", 1) > 0


def removals(mode: str, root: Path, data: Path) -> list[dict]:
    """The paths *mode* removes that exist right now. The hub shows this list, and the helper
    makes it again and removes nothing else."""
    rows = []
    if mode != DESKTOP:
        for path in service_files(root):        # the file, and the link that starts it at sign-in
            rows += [_row(link, "service") for link in sorted(path.parent.glob(f"*.wants/{path.name}"))]
            rows.append(_row(path, "service"))
        rows += [_row(root / name, "program") for name in uninstall.program_targets(root)
                 if uninstall._kind(root / name) != "absent"]
    rows += [_row(row["path"], _ROLE[row["role"]], row["action"])
             for row in uninstall.desktop_app_targets(app_root=root) if row["exists"] and row["action"] != "manual"]
    if mode == EVERYTHING:
        rows.append({"path": str(data), "what": "data", "kind": "contents", "action": "erase",
                     **({} if _copy_stays() else {"copy": "none"})})
    return rows


def list_id(mode: str, root: Path, data: Path, rows: list[dict]) -> str:
    """A short digest of exactly this list for this mode; sizes are not part of it."""
    text = json.dumps([mode, str(root), str(data), rows], sort_keys=True, ensure_ascii=True)
    return hashlib.sha256(text.encode("ascii")).hexdigest()[:16]


def _measure(path: Path) -> tuple[int, int]:
    """Files and bytes under *path*, following no link."""
    if path.is_symlink() or path.is_file():
        with contextlib.suppress(OSError):
            return 1, path.lstat().st_size
        return 1, 0
    files = size = 0
    for folder, _dirs, names in os.walk(path):
        for name in names:
            files += 1
            with contextlib.suppress(OSError):
                size += os.lstat(os.path.join(folder, name)).st_size
    return files, size


# ── what stays ─────────────────────────────────────────────────────────────────

def _stay(path: Path | str, what: str, hint: str = "") -> dict:
    return {"path": str(path), "what": what, **({"hint": hint} if hint else {})}


def _other_profiles(data: Path) -> list[Path]:
    from agents.core.local_profiles import FORGET_ARCHIVES

    root = paths.install_root()
    folder = paths.profiles_root(root)
    homes = [root, *(sorted(p for p in folder.iterdir() if p.is_dir() and not p.name.endswith(FORGET_ARCHIVES))
                     if folder.is_dir() else ())]
    return [home for home in homes if home.is_dir() and home.resolve() != data.resolve()]


def _copies_of_other_profiles(data: Path) -> list[Path]:
    """The folders of the copies that a forget kept for them; they lie beside the profiles."""
    from agents.core.local_profiles import FORGET_ARCHIVES

    homes = paths.profiles_root(paths.install_root())
    return [p for p in sorted(homes.glob(f"*{FORGET_ARCHIVES}")) if p.is_dir()
            and p.resolve() != data.resolve().with_name(data.name + FORGET_ARCHIVES)]


def _other_services(root: Path) -> list[dict]:
    from agents.cli import service_install
    from agents.core import service_status

    if _windows():
        with contextlib.suppress(service_install.ServiceError):     # the registry cannot be read
            return [_stay(name, "other_service", service_install._windows_steps("uninstall", None))
                    for name in service_install.windows_names()]
        return []
    if not sys.platform.startswith("linux"):
        return []
    mine = {str(path) for path in service_files(root)}
    found, _unread = service_status.installed_units()
    return [_stay(unit.path, "other_service", service_install._removal_step(unit, root))
            for unit in found if str(unit.path) not in mine]


def keeps(mode: str, root: Path, data: Path, erased: dict | None) -> list[dict]:
    """What is still on the disk afterwards, so that nobody takes the mode for more than it is."""
    from agents.core import backup
    from agents.core.ingestion.lifecycle import legacy_import_status

    rows = [_stay(row["path"], "package_manager", row.get("hint", ""))
            for row in uninstall.desktop_app_targets(app_root=root) if row["exists"] and row["action"] == "manual"]
    if mode == DESKTOP:
        return [_stay(root / name, "program") for name in uninstall.program_targets(root)
                if uninstall._kind(root / name) != "absent"] + [_stay(data, "your_data")] + rows
    rows = [_stay(root, "code"), *rows, *_other_services(root)]
    env = root / ".env"
    if env.is_file():
        rows.append(_stay(env, "settings_file"))
    rows += [_stay(path, "settings_file") for path in uninstall.kept_after_purge()]
    if mode == SOFTWARE:
        rows.append(_stay(data, "your_data"))
    else:
        rows += [_stay(data / row["name"], "data_kept") for row in (erased or {}).get("kept", ())]
        if _copy_stays():
            rows.append(_stay(backup.pre_forget_dir(data), "safety_copy"))
        imports = legacy_import_status()
        if imports["detected"]:
            rows.append(_stay(imports["path"], "your_data", "imports of an older version; delete them yourself"))
    if backup._key_dir().is_dir():
        rows.append(_stay(backup._key_dir(), "keys"))
    return rows + [_stay(path, "profile_data") for path in (*_other_profiles(data), *_copies_of_other_profiles(data))]


def _tasks_that_start_it(root: Path, data: Path) -> list[str]:
    """For each task of the Windows Task Scheduler that starts this checkout's hub, the command that removes it."""
    from agents.cli import service_install, service_task

    base, steps = paths.install_root().resolve(), []
    for home in (data, *_other_profiles(data)):
        profile = "" if home.resolve() == base else home.name
        with contextlib.suppress(service_install.ServiceError):     # no Task Scheduler here
            if service_task.owner(service_install.names_for(profile).task, root, service_install._run):
                steps.append(service_install.typed(profile, "service uninstall"))
    return steps


# ── why not ────────────────────────────────────────────────────────────────────

def base_python(root: Path) -> str | None:
    """The interpreter that is still there when ``.venv`` is gone: the one it was made with."""
    path = sys.executable if sys.prefix == sys.base_prefix else getattr(sys, "_base_executable", None)
    if not path or not os.path.isfile(path) or not os.access(path, os.X_OK):
        return None
    venv = root / ".venv"
    for seen in (Path(path), Path(path).resolve()):
        if seen.is_relative_to(venv) or seen.is_relative_to(venv.resolve()):
            return None
    return str(path)


def _in_the_way(mode: str, root: Path, data: Path, rows: list[dict]) -> list[tuple[str, str]]:
    from agents.core import backup, hub_restart, hub_update, hub_update_apply, install_identity
    from agents.core.autonomy import jobs_wake
    from agents.core.env_config import env_str

    script = "UNINSTALL.bat" if _windows() else "./uninstall.sh --confirm"
    by_hand = f"stop Nerva and run {script} in {root}"
    if paths.is_frozen():
        return [("packaged", f"this is the packaged app: quit Nerva and delete its folder, {Path(sys.executable).parent}")]
    if hub_update._install_kind() == "container":
        return [("container", "Nerva runs in a container: remove the container and its image where you started it")]
    why = []
    if not rows:
        why.append(("nothing_installed", "none of this is installed here"))
    shell = env_int("NERVA_DESKTOP_SHELL_PID", 0)
    if shell > 0 and install_identity._pid_alive(shell):
        why.append(("desktop_app_open", "Nerva's desktop app is open and runs this hub: quit it, start Nerva with "
                    + ("START.bat" if _windows() else "./start.sh") + " and open this page in a browser"))
    locked = sorted({str(Path(row["path"]).parent) for row in rows if row["action"] == "remove"
                     and not os.access(Path(row["path"]).parent, os.W_OK | os.X_OK)})
    if locked:
        why.append(("not_writable", f"the user that runs Nerva may not delete in {', '.join(locked)}: {by_hand} "
                                    "as a user who may"))
    if mode == DESKTOP:
        return why
    if not hub_restart.available():
        why.append(("manual", f"this hub was not started by serve.py, so it cannot stop itself: {by_hand}"))
    tasks = _tasks_that_start_it(root, data) if _windows() else []
    if tasks:
        why.append(("starts_as_task", f"a task of Windows starts Nerva at each sign-in and would be left with nothing to start: run "
                    f"{' and '.join(tasks)} in {root}, start Nerva with START.bat and come back here"))
    elif _windows() and env_str("NERVA_SERVICE_WRAPPER"):
        why.append(("runs_as_service", "Windows ends everything a service started when the service stops. Remove the "
                    "service first (deploy/windows/README.md), start Nerva with START.bat and come back here"))
    if base_python(root) is None:
        why.append(("no_system_python", f"no Python was found outside .venv to do the removal: {by_hand}"))
    if any(install_identity.hub_lock_taken(home) for home in _other_profiles(data)):
        why.append(("other_profile_runs", "Nerva also runs for another profile from this folder: stop that one first"))
    shut = [str(lock) for home in (data, *_other_profiles(data))      # the removal holds the lock of each
            if (lock := home / install_identity.HUB_LOCK_FILE).exists() and not os.access(lock, os.R_OK | os.W_OK)]
    if shut:
        why.append(("lock_not_writable", f"the user that runs Nerva may not write to {', '.join(shut)}, so nothing could keep that "
                                    f"Nerva from starting during the removal: give the file to that user, or {by_hand}"))
    timers = [str(home) for home in (data, *_other_profiles(data)) if jobs_wake.recorded(home) not in ("", "file")]
    if timers:       # it would start a hub on the data being erased, and stay behind with nothing to start
        why.append(("starts_for_jobs", f"a timer of this computer starts Nerva for its scheduled jobs (data folder "
                    f"{', '.join(timers)}): choose off for jobs.wake in the settings of that Nerva, and look again after a minute"))
    if hub_update_apply.current() or hub_update_apply._kept_from():
        why.append(("update_in_progress", "an update of Nerva has not ended: let it finish first"))
    if backup.boot_restore_due() or backup.restore_in_progress():
        why.append(("restore_pending", "a restored backup waits for a restart: restart Nerva first"))
    if mode == EVERYTHING and root.resolve().is_relative_to(data.resolve()):
        why.append(("data_holds_program", f"your data folder {data} holds the program itself: uninstall and keep the "
                                          "data, then delete the folder yourself"))
    if mode == EVERYTHING and backup.pre_forget_dir(data).resolve().is_relative_to(data.resolve()):
        why.append(("copy_goes_too", f"the safety copy would be made in {backup.pre_forget_dir(data)}, inside the data "
                    "that is erased: set NERVA_FORGET_ARCHIVE_DIR to a folder outside it and restart Nerva"))
    return why


# ── the summary ────────────────────────────────────────────────────────────────

def _phrase(mode: str, root: Path, data: Path) -> str:
    """What the owner types: the name of the folder it is about, never a word that fits any machine."""
    return {DESKTOP: uninstall.DESKTOP_PRODUCT_NAME, SOFTWARE: root.name or str(root),
            EVERYTHING: data.name or str(data)}[mode]


def plan(mode: str, *, sizes: bool = False) -> dict:
    """One mode: ``removes``, ``keeps``, ``list_id``, ``phrase``, ``can_run`` and ``refused``. Reads only."""
    root, data = paths.app_root(), Path(os.path.abspath(paths.data_root()))
    rows = removals(mode, root, data)
    erased = None
    if mode == EVERYTHING:
        from agents.core import data_purge

        erased = data_purge.preview(str(data))
    why = _in_the_way(mode, root, data, rows)
    out = {"mode": mode, "root": str(root), "data_root": str(data), "removes": rows,
           "keeps": keeps(mode, root, data, erased), "list_id": list_id(mode, root, data, rows),
           "phrase": _phrase(mode, root, data), "can_run": not why,
           "refused": [{"code": code, "detail": detail} for code, detail in why]}
    if erased is not None:
        out["data"] = {**erased, "copy_stays": _copy_stays()}
    if sizes:
        out["removes"] = [{**row, **dict(zip(("files", "bytes"), _measure(Path(row["path"])), strict=True))}
                          if row["what"] != "data" else
                          {**row, "files": sum(r["files"] for r in erased["erased"]),
                           "bytes": sum(r["bytes"] for r in erased["erased"])} for row in rows]
    return out


def summary() -> dict:
    """What an uninstall from the app would remove and keep, for each mode. Reads only."""
    return {"modes": {mode: plan(mode, sizes=True) for mode in MODES}}


# ── the request and its card ───────────────────────────────────────────────────

def _receipt_path(root: Path, data: Path) -> Path | None:
    """A new file name beside the data folder, else in the home folder; never in what goes."""
    name = f"nerva-uninstall-{datetime.now(UTC):%Y%m%d-%H%M%S}-{secrets.token_hex(2)}.txt"
    venv = root / ".venv"
    for folder in (data.parent, Path.home()):
        if folder.is_dir() and os.access(folder, os.W_OK | os.X_OK) and not folder.resolve().is_relative_to(venv):
            return folder / name
    return None


def _said(rows: list[dict]) -> list[str]:
    return [f"{row['path']}{' -> ' + row['to'] if row.get('to') else ''} "
            f"({WORDS['data_no_copy' if row.get('copy') == 'none' else row['what']]}"
            f"{'; ' + row['hint'] if row.get('hint') else ''})" for row in rows]


def request(orch: Any, mode: str, typed: str, shown: str) -> dict:
    """Queue the card: ``{"pending": id, "receipt": path}`` or ``{"refused": code, "detail": words}``."""
    from agents.core import hub_update, hub_update_apply
    from agents.core.autonomy import irreversible

    stop = hub_update.restart_halt(getattr(orch, "kill_switch", None))
    if stop:
        return {"refused": stop, "detail": hub_update_apply.STOP_WORDS.get(stop, stop)}
    p = plan(mode)
    if p["refused"]:
        return {"refused": p["refused"][0]["code"], "detail": "; ".join(row["detail"] for row in p["refused"])}
    if shown != p["list_id"]:
        return {"refused": "changed", "detail": "what would be removed is not what the page showed: look at it again"}
    if typed != p["phrase"]:
        return {"refused": "confirm_required", "detail": f"type {p['phrase']} to confirm"}
    receipt = _receipt_path(Path(p["root"]), Path(p["data_root"]))
    if receipt is None:
        return {"refused": "no_receipt", "detail": "no folder was found to write the receipt to"}
    rows = p["removes"]
    beside = [f"{words}: {p['data'][name]}" for name, words in (("chat_copies", "copies of deleted chats"),
              ("old_copies", "older safety copies")) if p.get("data", {}).get(name)]
    if beside:
        rows = [{**row, "hint": f"goes too, beside it: {', '.join(beside)}"} if row["what"] == "data" else row for row in rows]
    payload = {"operation": KIND, "mode": mode, "target": p["root"], "data_folder": p["data_root"],
               "removes": _said(rows), "keeps": _said(p["keeps"]), "list_id": shown, "receipt": str(receipt)}
    effect = ("removes the desktop app; Nerva goes on running" if mode == DESKTOP else
              "Nerva stops for good once requests in progress finish, then exactly these paths are removed")
    with hub_update_apply._STATE_LOCK:      # two clicks are one card
        for task in irreversible.pending(orch, KIND):
            held = getattr(task, "payload", None) or {}
            if (held.get("mode"), held.get("list_id")) == (mode, shown):
                return {"pending": int(task.id), "receipt": held.get("receipt")}
        queued = irreversible.enqueue(orch, KIND, title=TITLES[mode], payload=payload, preview={
            "action": TITLES[mode], "effect": effect, "undo": "none; install Nerva again"
            + (". The encrypted safety copy brings the data back" if mode == EVERYTHING and _copy_stays() else
               ". Nothing brings the data back" if mode == EVERYTHING else "")})
        if "pending" not in queued:
            return {"refused": str(queued.get("refused") or "approval_queue_unavailable"), "detail": queued.get("detail") or ""}
        hub_update_apply._remember_card(KIND, queued["pending"], payload)
    return {"pending": queued["pending"], "receipt": str(receipt)}


def held_here(task: Any = None) -> str | None:
    """Only the hub can stop itself; another process leaves the card for it."""
    from agents.core import hub_restart

    mode = (getattr(task, "payload", None) or {}).get("mode")
    return None if mode == DESKTOP or hub_restart.available() else "hub_applies_uninstall"


# ── the receipt ────────────────────────────────────────────────────────────────

def _open_receipt(path: Path, flags: int) -> int:
    return os.open(path, os.O_WRONLY | flags | getattr(os, "O_NOFOLLOW", 0), 0o600)


def _begin_receipt(payload: Mapping, task_id: Any) -> None:
    script = "UNINSTALL.bat" if _windows() else "./uninstall.sh --confirm"
    lines = [TITLES[payload["mode"]], f"Approved {datetime.now(UTC):%Y-%m-%d %H:%M:%S} UTC, approval card #{task_id}.",
             "", "To remove:", *(f"  {line}" for line in payload["removes"]),
             "", "Stays:", *(f"  {line}" for line in payload["keeps"]), "",
             f"If no result follows, the removal did not finish: run {script} in {payload['target']}.", ""]
    with os.fdopen(_open_receipt(Path(payload["receipt"]), os.O_CREAT | os.O_EXCL), "w", encoding="utf-8",
                   errors="backslashreplace") as out:
        out.write("\n".join(lines))


def _end_receipt(path: Path, lines: list[str]) -> None:
    text = "\n".join([f"Result, {datetime.now(UTC):%Y-%m-%d %H:%M:%S} UTC:", *(f"  {line}" for line in lines), ""])
    try:
        with os.fdopen(_open_receipt(path, os.O_APPEND), "a", encoding="utf-8", errors="backslashreplace") as out:
            out.write("\n" + text)
    except OSError:
        logger.error("the uninstall receipt could not be written: %s", path, exc_info=True)
    with contextlib.suppress(OSError, ValueError):      # no console, or one that cannot show a path
        print(text.encode("ascii", "backslashreplace").decode("ascii"), flush=True)


# ── the accepted card ──────────────────────────────────────────────────────────

async def apply_approved(task: Any, orch: Any) -> dict:
    """A person accepted the card: remove the desktop app now, or stop the hub and remove the list."""
    import asyncio

    from agents.core import hub_update_apply

    refused = hub_update_apply._decision_ok(task) or held_here(task)
    if refused:
        return {"status": "refused", "reason": refused}
    payload, why = await asyncio.to_thread(hub_update_apply._take_card, KIND, task, _CARD_KEYS)
    if payload is None:
        return {"status": "refused", "reason": why}
    return await asyncio.to_thread(_start, payload, task, orch)


def _start(payload: dict, task: Any, orch: Any) -> dict:
    from agents.core import hub_update, hub_update_apply

    switch = getattr(orch, "kill_switch", None)
    stop = hub_update.restart_halt(switch)
    if stop:
        return {"status": "refused", "reason": stop}
    p = plan(payload["mode"])
    if p["refused"]:
        return {"status": "refused", "reason": p["refused"][0]["code"], "detail": p["refused"][0]["detail"]}
    if p["list_id"] != payload["list_id"]:
        return {"status": "refused", "reason": "changed", "detail": "what is on the disk changed after the card was made"}
    record = hub_update._new_action("uninstall")
    if record is None:
        return {"status": "refused", "reason": "action_running"}
    receipt = Path(payload["receipt"])
    with hub_update.ends_on_error(record):
        try:
            _begin_receipt(payload, getattr(task, "id", None))
        except OSError as exc:
            hub_update._log(record, f"nothing was removed: the receipt {receipt} could not be written")
            hub_update._finish(record, "failed", {"result": "no_receipt"})
            return {"status": "failed", "reason": "no_receipt", "detail": type(exc).__name__}
        hub_update._log(record, f"receipt: {receipt}")
        hub_update_apply._audit(orch, str(getattr(task, "decided_by", "") or "owner"), KIND, TITLES[payload["mode"]],
                                {"mode": payload["mode"], "task_id": getattr(task, "id", None), "receipt": str(receipt)})
        if payload["mode"] == DESKTOP:
            left = _remove(DESKTOP, Path(p["root"]), p["removes"])
            _end_receipt(receipt, _outcome(p["removes"], left))
            hub_update._log(record, "could not remove: " + ", ".join(left) if left else "the desktop app is removed")
            hub_update._finish(record, "failed" if left else "ok", {"receipt": str(receipt)})
            return {"status": "failed", "reason": "not_removed", "not_removed": left} if left else {
                "status": "ok", "kind": KIND, "mode": DESKTOP, "receipt": str(receipt)}
        hub_update._log(record, "stopping: requests in progress finish first, then the program is removed")
    timer = threading.Timer(STOP_DELAY_S, _stop_hub, (p, receipt, record, switch))
    timer.daemon = True
    timer.start()
    return {"status": "ok", "kind": KIND, "mode": payload["mode"], "receipt": str(receipt), "uninstall": "after_stop"}


def _stop_hub(p: dict, receipt: Path, record: dict, switch: Any) -> None:
    from agents.core import hub_restart, hub_update

    stop = hub_update.restart_halt(switch)      # a stop engaged since the answer left still holds
    if stop is None and hub_restart.request_exit(KIND, lambda: hand_over(p, receipt)):
        return      # the action stays "running": how it ended is on the receipt, not here
    why = f"nothing was removed: {stop or 'this hub cannot stop itself'}"
    _end_receipt(receipt, [why])
    hub_update._log(record, why)
    hub_update._finish(record, "failed", {"refused": stop or "manual"})


# ── after the hub has stopped ──────────────────────────────────────────────────

def helper_argv(p: dict, receipt: Path, python: str) -> list[str]:
    """``-E -s``: no variable of the hub steers the interpreter; ``-B``: it writes no cache into the
    folder that stays."""
    return [python, "-E", "-s", "-B", "-m", "agents.core.uninstall_app", "--mode", p["mode"], "--root", p["root"],
            "--data", p["data_root"], "--list-id", p["list_id"], "--receipt", str(receipt), "--hub-python", sys.executable]


def hand_over(p: dict, receipt: Path) -> int:
    """The last act of a hub that has drained: leave the removal to the interpreter that stays."""
    root = Path(p["root"])
    python = base_python(root)
    if python is None:
        _end_receipt(receipt, ["nothing was removed: no Python was found outside .venv"])
        return 1
    argv = helper_argv(p, receipt, python)
    env = {name: value for name, value in os.environ.items()
           if name not in ("__PYVENV_LAUNCHER__", "VIRTUAL_ENV", "PYTHONHOME")}
    try:
        if _windows():
            import subprocess  # nosec B404 - fixed argv: this Python's own base interpreter and this module

            subprocess.Popen([*argv, "--wait-pid", str(os.getpid())], env=env, cwd=root, close_fds=True,  # nosec B603
                             creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0x10)
                             | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200))
            return 0
        from agents.core.sd_notify import notify

        notify(f"EXTEND_TIMEOUT_USEC={SYSTEMD_ROOM_S * 1_000_000}\nSTATUS=uninstalling")
        os.chdir(root)
        os.execve(python, argv, env)  # nosec B606 - as above
    except OSError as exc:
        _end_receipt(receipt, [f"nothing was removed: {python} could not be started ({type(exc).__name__})"])
    return 1


def _gone(path: str) -> bool:
    return uninstall._kind(Path(path)) == "absent"


def _drop_service(path: Path) -> None:
    """Take the service off without stopping it: this process is what it runs."""
    from agents.cli import service_install
    from agents.core.service_status import systemctl_path

    systemctl = systemctl_path() if path.suffix == ".service" and not path.is_symlink() else None
    if systemctl:
        service_install._run([systemctl, "--user", "disable", path.name])
    path.unlink(missing_ok=True)
    if systemctl:
        service_install._run([systemctl, "--user", "daemon-reload"])


def _remove(mode: str, root: Path, rows: list[dict]) -> list[str]:
    """Remove *rows* (all but the data); the paths that are still there."""
    for row in rows:
        if row["what"] == "service":
            with contextlib.suppress(OSError):  # still there: it is named as left
                _drop_service(Path(row["path"]))
    deadline = time.monotonic() + (FILE_WAIT_S if _windows() else 0)
    while True:
        uninstall.run_uninstall(root, gui=mode != DESKTOP, gui_only=mode == DESKTOP)
        left = [row["path"] for row in rows if row["what"] != "data" and not _gone(row["path"])]
        # Windows lets go of a program's files a moment after it has ended.
        if not left or time.monotonic() >= deadline:
            return left
        time.sleep(1.0)


def _outcome(rows: list[dict], left: list[str], purge: dict | None = None) -> list[str]:
    lines = [f"{'STILL THERE, whole or in part' if row['path'] in left else 'removed'}: {row['path']}" for row in rows if row["what"] != "data"]
    if purge is not None:
        kept = purge.get("not_erased") or []
        data = next(row["path"] for row in rows if row["what"] == "data")
        lines.append(f"{'erased only in part' if purge.get('ok') is False else 'erased'}: {data}")
        lines += [f"NOT ERASED: {name}" for name in kept]
        archive = (purge.get("backup") or {}).get("archive")
        lines.append(f"safety copy: {archive if archive and Path(archive).is_file() else 'none is left'}")
    return lines


def _wait_for(pid: int) -> bool:
    from agents.core.install_identity import _pid_alive

    deadline = time.monotonic() + HUB_WAIT_S
    while _pid_alive(pid):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.2)
    return True


def main(argv: list[str] | None = None) -> int:
    """The helper: 0 when something was removed (a service manager must not start the hub again),
    1 when nothing was."""
    ap = argparse.ArgumentParser(prog="python -m agents.core.uninstall_app",
                                 description="Started by Nerva itself after an approved uninstall. "
                                             "By hand, use uninstall.sh or UNINSTALL.bat.")
    ap.add_argument("--mode", required=True, choices=(SOFTWARE, EVERYTHING))
    for name in ("--root", "--data", "--receipt", "--hub-python"):
        ap.add_argument(name, required=True, type=Path)
    ap.add_argument("--list-id", required=True)
    ap.add_argument("--wait-pid", type=int, default=0)
    args = ap.parse_args(argv)

    def nothing(why: str) -> int:
        _end_receipt(args.receipt, [f"nothing was removed: {why}"])
        return 1

    if args.wait_pid and not _wait_for(args.wait_pid):
        return nothing(f"Nerva (process {args.wait_pid}) did not end")
    from agents.core import install_identity

    with contextlib.ExitStack() as held:      # nobody starts Nerva while it goes, for no profile
        try:
            held.enter_context(install_identity.exclusive_root(args.data))
            for home in _other_profiles(args.data):
                held.enter_context(install_identity.exclusive_root(home))
        except (OSError, RuntimeError) as exc:
            return nothing(str(exc))
        return _carry_out(args, nothing)


def _carry_out(args: argparse.Namespace, nothing: Callable[[str], int]) -> int:
    rows = removals(args.mode, args.root, args.data)
    if list_id(args.mode, args.root, args.data, rows) != args.list_id:
        return nothing("what is on the disk is not what was approved")
    purge = None
    if args.mode == EVERYTHING:          # first: it needs the packages in .venv, and it can fail
        code, said, report = uninstall._run_purge_handoff(args.hub_python, args.data, False)
        if code != 0 or report is None:
            why = " ".join(said.split())[-500:] or f"exit {code}"
            if code == uninstall._NOT_FOUND or "purge aborted" in said or "refusing to purge" in said:
                return nothing(f"your data was not erased ({why})")
            _end_receipt(args.receipt, ["the program was not removed. Erasing your data ended early, so part of it "
                                        "may be gone; "
                                        + ("a safety copy, when it was finished, is in the folder named above "
                                           if _copy_stays() else "no safety copy is kept ") + f"({why})"])
            return 1
        purge = report["data_purge"]
    left = _remove(args.mode, args.root, rows)
    _end_receipt(args.receipt, _outcome(rows, left, purge))
    return 0


if __name__ == "__main__":  # pragma: no cover - a process of its own
    raise SystemExit(main())
