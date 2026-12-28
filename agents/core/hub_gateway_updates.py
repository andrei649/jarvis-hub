"""Update the hubs behind the owner's gateways, one or all of them, and see each one through (H176).

The far hub updates itself. It decides which commits it trusts, shows its own approval card,
takes its backup, restarts, checks itself and rolls back (``hub_update_apply``, H624). This module
never approves anything there and sends no command over SSH: it asks through the gateway's link,
like a window that is open on that hub, and follows what the far hub reports.

What it adds is the transaction around that, as seen from here:

1. the exact commit the owner saw is asked for, never "the newest";
2. the request is written to ``<data>/gateways/updates.json`` *before* it is sent, and sent at
   most once. When this hub stops in between, the next start asks the far hub whether a card for
   that commit appeared, and never sends a second one;
3. the far hub going away while it restarts is not a failure. Its receipt says how it ended;
4. other saved gateways that run from the same folder of the same machine (the profiles of one
   installation) are restarted after a verified update, because their code changed under them.
   Each one gets its own line: running the new code, not running, or why not.

Following stops by itself: when the update ends, when only the owner can go on (a refused key),
or after ``FOLLOW_SECONDS``. While this hub's emergency stop is on, nothing is contacted.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import threading
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from agents.core import hub_gateway_link as links
from agents.core.app_state import get_orch
from agents.core.hub_gateways import GatewayError, address, checkout, passed, registry
from agents.core.paths import data_path
from agents.core.persistence.json_store import atomic_write_json
from agents.core.security.store_seal import open_text

logger = logging.getLogger("jarvis.gateways")

OPS, TASKS = "/api/admin/ops", "/autonomy/tasks"
READ_LIMIT = 16 * 1024 * 1024
FETCH_SECONDS, REPLY_SECONDS = 150.0, 60.0
FOLLOW_SECONDS = 2 * 3600.0
#: How often a followed update is looked at: soon after a change, then less often.
SOON, LATER = 2.0, 15.0
#: A request that was cut off may still be worked on there; only after this long without a card
#: is it called undelivered.
UNDELIVERED_SECONDS = 90.0
RESTART_SECONDS = 180.0

#: Trouble that looking again does not cure; the owner has to change something first.
NEEDS_OWNER = frozenset({
    "access_refused", "access_off", "access_unreadable", "host_refused", "test_required",
    "ssh_refused", "ssh_host_key", "ssh_host_key_changed", "ssh_key_missing", "ssh_missing",
    "ssh_no_forward", "certificate_refused", "gateway_blocked", "gateway_redirects", "not_a_hub"})

#: How a finished receipt of the far hub is told here.
_RESULTS = {"refused": "refused", "rolled_back": "rolled_back", "rollback_incomplete": "incomplete"}

_file_lock = threading.RLock()
_starting: dict[tuple, asyncio.Lock] = {}
_followers: dict[str, asyncio.Task] = {}


# ── the journal ──────────────────────────────────────────────────────

def _path() -> Path:
    return data_path("gateways") / "updates.json"


def _read() -> dict[str, dict]:
    path = _path()
    try:
        raw = json.loads(open_text(path.read_text(encoding="utf-8")))
        rows = raw["updates"]
        if not isinstance(rows, dict) or not all(
                isinstance(r, dict) and isinstance(r.get("phase"), str) and isinstance(r.get("to"), str)
                and isinstance(r.get("started_at"), (int, float)) and r.get("gateway") == gid
                for gid, r in rows.items()):
            raise ValueError("not an update journal")
        return rows
    except FileNotFoundError:
        return {}
    except (ValueError, KeyError, TypeError, RecursionError):
        # Kept, not used: the far hubs hold the real receipts.
        with contextlib.suppress(OSError):
            path.replace(path.with_suffix(".json.corrupt"))
        logger.warning("the gateway update journal could not be read; a copy was kept beside it")
        return {}


def _save(record: dict, *, new: bool = False) -> None:
    with _file_lock:
        rows = _read()
        held = rows.get(record["gateway"])
        if new:
            if held is not None and held["phase"] != "done":
                raise GatewayError("update_running", "An update of that gateway is already under way.", 409)
        elif held is None or held["id"] != record["id"]:
            return          # the gateway was removed meanwhile
        elif held == record:
            return
        atomic_write_json(_path(), {"version": 1, "updates": {**rows, record["gateway"]: record}}, sealed=True)


def record_of(gid: str) -> dict | None:
    with _file_lock:
        return _read().get(gid)


def listing() -> dict[str, Any]:
    with _file_lock:
        return {"updates": sorted(_read().values(), key=lambda r: -r["started_at"])}


def forget(gid: str) -> None:
    """The gateway was removed; its hub finishes on its own what it was asked to do."""
    task = _followers.pop(gid, None)
    if task is not None:
        with contextlib.suppress(RuntimeError):     # the loop of a hub that is gone
            task.get_loop().call_soon_threadsafe(task.cancel)
    with _file_lock:
        rows = _read()
        if rows.pop(gid, None) is not None:
            atomic_write_json(_path(), {"version": 1, "updates": rows}, sealed=True)


# ── asking the far hub ───────────────────────────────────────────────

def _said(value: Any, limit: int = 300) -> str:
    """Words of another machine, made fit to show as plain text."""
    return "".join(c if c.isprintable() else " " for c in str(value or "")).strip()[:limit]


async def _ask(gid: str, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    link = await links.link_for(registry(), gid)
    data = None if body is None else json.dumps(body).encode()

    async def content():
        yield data

    reply = await link.open(
        method, path, reply_seconds=REPLY_SECONDS,
        headers={} if data is None else {"content-type": "application/json",
                                         "content-length": str(len(data))},
        content=None if data is None else content())
    try:
        text = await reply.read(READ_LIMIT)
        if link.closed.is_set():
            raise link.why
    except (httpx.HTTPError, OSError):
        raise GatewayError("gateway_unreachable", "The hub stopped answering.", 502) from None
    finally:
        await reply.close()
    if reply.status == 401:
        raise GatewayError("access_refused", "That hub no longer accepts the saved access key.", 502)
    try:
        answer = json.loads(text)
    except ValueError:
        answer = None
    if reply.status >= 500 and (method == "GET" or not isinstance(answer, dict)):
        raise GatewayError("gateway_unreachable", "The hub is not ready.", 502)
    if not isinstance(answer, dict) or 300 <= reply.status < 400:
        raise GatewayError("not_a_hub", "That hub cannot be updated from here. It may need an "
                                        "update by hand first.", 502)
    return reply.status, answer


Ask = Callable[..., Awaitable[tuple[int, dict]]]


async def _plan(ask: Ask, *, fetch: bool, ref: str | None = None) -> dict:
    """The far hub's own plan, after it looked for new commits when *fetch* is set."""
    looked = "not_asked"
    if fetch:
        status, action = await ask("POST", f"{OPS}/update/fetch", {})
        looked = str(action.get("error") or "failed") if status != 202 else "running"
        until = time.monotonic() + FETCH_SECONDS
        while looked == "running" and time.monotonic() < until:
            await asyncio.sleep(0.3)
            _status, action = await ask("GET", f"{OPS}/actions/{quote(str(action.get('id')), safe='')}")
            looked = str(action.get("status") or "failed")
    status, plan = await ask("GET", f"{OPS}/update/plan" + (f"?ref={quote(ref, safe='')}" if ref else ""))
    if status != 200:
        raise GatewayError("update_refused", _said(plan.get("detail") or plan.get("error"))
                           or "That hub cannot plan an update.", 409)
    commits, refused = (plan.get(key) if isinstance(plan.get(key), list) else [] for key in ("commits", "refused"))
    refused = [_said(r, 60) for r in refused if isinstance(r, str)][:10]
    packages = plan.get("dependencies")
    return {
        "from": _said(plan.get("from"), 64), "to": _said(plan.get("to"), 64),
        "from_version": _said(plan.get("from_version"), 40), "to_version": _said(plan.get("to_version"), 40),
        # A signed tag has to be asked for by name; anything else by its exact commit.
        "ref": _said(plan.get("tag"), 200) or _said(plan.get("to"), 64),
        "commit_count": plan.get("commit_count") if isinstance(plan.get("commit_count"), int) else 0,
        "commits": [{"sha": _said(c.get("sha"), 12), "subject": _said(c.get("subject"), 200)}
                    for c in commits[:10] if isinstance(c, dict)],
        "migrations": bool(plan.get("migrations") or plan.get("migrations_uncertain")),
        "dependencies": isinstance(packages, dict) and bool(packages.get("changed")),
        "can_apply": plan.get("can_apply") is True, "refused": refused, "fetch": _said(looked, 60)}


def _asker(gid: str) -> Ask:
    async def ask(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        return await _ask(gid, method, path, body)
    return ask


async def check(gid: str) -> dict:
    """Let a gateway's hub look for new commits, and return what an update would change there."""
    return await _plan(_asker(gid), fetch=True)


# ── starting one ─────────────────────────────────────────────────────

def _audit(action: str, why: str, metadata: dict) -> None:
    """Which machine was asked to do what, in this hub's own tamper-evident log."""
    logger.warning("%s: %s", action, why)
    log = getattr(get_orch(), "intent_log", None)
    if callable(getattr(log, "record", None)):
        try:
            log.record(actor="owner", action=action, why=why, cause="gateway", metadata=metadata)
        except Exception:  # noqa: BLE001 — the log is a projection; the journal is the record
            logger.warning("a gateway audit row was not written", exc_info=True)


def audit(action: str, entry: dict, why: str, **more: Any) -> None:
    _audit(action, f"{why} at {address(entry)}",
           {"gateway": entry["id"], "label": entry["label"], "address": address(entry), **more})


def _siblings(entry: dict) -> list[dict]:
    here = checkout(entry)
    return [row for row in registry().all()
            if here is not None and row["id"] != entry["id"] and checkout(row) == here]


def alone(entry: dict) -> asyncio.Lock:
    """One start or update request at a time for each installation."""
    return _starting.setdefault((asyncio.get_running_loop(), checkout(entry) or entry["id"]), asyncio.Lock())


async def hold_start(entry: dict) -> None:
    """Refuse to start this hub while it is away because it restarts onto an update: a second one
    next to it would race it. A hub that stays away longer than a restart takes may be started.

    A card that waits there is looked at every ``LATER`` seconds only, so it can be accepted and
    the hub gone before that is noted. While one waits, the hub is asked here and now."""
    for row in [entry, *await asyncio.to_thread(_siblings, entry)]:
        record = await asyncio.to_thread(record_of, row["id"])
        if record is None or record["phase"] == "done":
            continue
        since = (record["trouble"] or {}).get("since")
        if record["phase"] in ("updating", "restoring"):
            if since is None or time.time() - since < RESTART_SECONDS:
                raise GatewayError("update_running", "That hub is restarting for an update. Wait for it.", 409)
        elif time.time() - await _away_since(record) < RESTART_SECONDS:
            raise GatewayError(
                "away_for_update", "An update waits on that hub, and it does not answer: it may be restarting for "
                f"that update. If it still does not answer in {round(RESTART_SECONDS / 60)} minutes, start it then.", 409)


async def _away_since(record: dict) -> float:
    """Since when no hub listens where an update still waits, 0 when one does or when that cannot
    be told from here (then the start itself meets the same trouble and names it)."""
    known = record["trouble"] or {}
    try:
        await _ask(record["gateway"], "GET", "/healthz")      # also when it was away: it may be back
    except GatewayError as exc:
        if known.get("code") == "hub_not_running":
            return known["since"]
        if exc.code != "hub_not_running":
            return 0.0
        await asyncio.to_thread(_note_away, record, _trouble(exc))
        return time.time()
    return 0.0


def _note_away(record: dict, trouble: dict) -> None:
    """Write down since when it is away, unless the follower wrote something newer meanwhile."""
    with _file_lock:
        if record_of(record["gateway"]) == record:
            _save({**record, "trouble": trouble})


async def start(gid: str, to: str) -> dict:
    """Ask a gateway's hub to update to commit *to*, the one the owner was shown. It queues its
    approval card there; a repeated press joins the update that is under way."""
    entry = await asyncio.to_thread(registry().get, gid)
    async with alone(entry):
        for row in [entry, *await asyncio.to_thread(_siblings, entry)]:
            held = await asyncio.to_thread(record_of, row["id"])
            if held is None or held["phase"] == "done":
                continue
            if row is entry and held["to"] == to:
                follow(gid)
                return held
            raise GatewayError("update_running", f"An update of “{row['label']}” is already under way.", 409)
        ask = _asker(gid)
        plan = await _plan(ask, fetch=False)
        if plan["to"] != to or not plan["can_apply"]:
            raise GatewayError(
                "update_refused" if plan["refused"] else "plan_changed",
                f"That hub refuses the update: {', '.join(plan['refused'])}." if plan["refused"] else
                "The update changed since you looked. Look at it again.", 409)
        _status, before = await ask("GET", f"{TASKS}?limit=1")
        last = max((t["id"] for t in before.get("tasks") or []
                    if isinstance(t, dict) and isinstance(t.get("id"), int)), default=0)
        now = time.time()
        record = {
            "id": uuid.uuid4().hex, "gateway": gid, "label": entry["label"], "address": address(entry),
            "from": plan["from"], "to": to, "from_version": plan["from_version"],
            "to_version": plan["to_version"], "last_task": last, "task_id": None, "phase": "asking",
            "step": "", "result": None, "code": "", "message": "", "trouble": None, "paused": False,
            "started_at": now, "followed_at": now, "ended_at": None, "receipt": None, "restored": []}
        await asyncio.to_thread(_save, record, new=True)          # before it is sent
        try:
            record = await _send(ask, entry, plan, record)
        finally:                # also when the owner closed the page while it was being sent
            follow(gid)
    return record


async def _send(ask: Ask, entry: dict, plan: dict, record: dict) -> dict:
    to = record["to"]
    await asyncio.to_thread(audit, "gateway.update.requested", entry, f"update to {to[:12]} asked for",
                            update=record["id"], **{"from": plan["from"], "to": to})
    try:
        status, answer = await ask("POST", f"{OPS}/update/apply", {"ref": plan["ref"]})
    except GatewayError as exc:
        record = {**record, "trouble": _trouble(exc)}   # it may have arrived: never sent again
    else:
        task = answer.get("task_id")
        if status != 202 or not isinstance(task, int):
            record = _done(record, "refused", _said(answer.get("error"), 60) or "refused",
                           _said(answer.get("detail")))
        elif answer.get("to") != to:
            await _decline(ask, task)
            record = _done(record, "refused", "plan_changed",
                           "That hub made a card for another commit, so it was declined.")
        else:
            record = {**record, "phase": "waiting", "task_id": task}
    await asyncio.to_thread(_save, record)
    return record


async def _decline(ask: Ask, task: int) -> None:
    with contextlib.suppress(GatewayError):
        await ask("POST", f"{TASKS}/{task}/decision", {"action": "reject", "reason": "made for another commit"})


def _trouble(exc: GatewayError) -> dict:
    return {"code": exc.code, "message": exc.message, "since": time.time()}


def _done(record: dict, result: str, code: str = "", message: str = "") -> dict:
    return {**record, "phase": "done", "step": "", "result": result, "code": code, "message": message,
            "trouble": None, "paused": False, "ended_at": time.time()}


# ── seeing it through ────────────────────────────────────────────────

async def _advance(record: dict) -> dict:
    """The record after one look at the far hub; unchanged when there is no news."""
    gid = record["gateway"]
    entry = await asyncio.to_thread(registry().get, gid)
    if address(entry) != record["address"]:
        return _done(record, "unfollowed", "address_changed",
                     "This gateway now points somewhere else. Look at the update on the hub that was asked.")
    ask = _asker(gid)
    if record["phase"] == "restoring":
        return await _restore(record, entry)
    _status, said = await ask("GET", f"{OPS}/update/receipts")
    record = {**record, "trouble": None}
    if record["task_id"] is None:
        return await _find_card(record, ask)
    rows = [said.get("in_progress"), *reversed(said.get("receipts") or [])]
    receipt = next((r for r in rows if isinstance(r, dict) and r.get("kind") == "update"
                    and r.get("task_id") == record["task_id"]), None)
    if receipt is None:
        return await _card(record, ask)
    kept = {key: _said(receipt.get(key)) for key in ("id", "result", "reason", "backup", "approved_by")
            if receipt.get(key)}
    record = {**record, "receipt": kept}
    result = receipt.get("result")
    if not result:
        return {**record, "phase": "updating", "step": _said(receipt.get("phase"), 40)}
    if result == "verified":
        return {**record, "phase": "restoring", "step": "",
                "restored": [{"gateway": gid, "label": entry["label"], "state": "restored", "message": ""}]}
    return _done(record, _RESULTS.get(result, "failed"), _said(result, 60),
                 _said(receipt.get("action_needed") or receipt.get("rollback_reason") or receipt.get("reason")))


async def _tasks(ask: Ask) -> list[dict]:
    status, said = await ask("GET", f"{TASKS}?origin=manual&limit=200")
    if status != 200 or not isinstance(said.get("tasks"), list):
        raise GatewayError("gateway_unreachable", "The hub is not ready.", 502)
    return [t for t in said["tasks"] if isinstance(t, dict)]


async def _find_card(record: dict, ask: Ask) -> dict:
    """The request was cut off. Its card, if one was made, is newer than the last task seen
    before it was sent; nothing is sent again."""
    for task in await _tasks(ask):
        payload = task.get("payload") if isinstance(task.get("payload"), dict) else {}
        if task.get("kind") == "hub.update" and isinstance(task.get("id"), int) \
                and task["id"] > record["last_task"] and payload.get("to") == record["to"]:
            return {**record, "task_id": task["id"], "phase": "waiting"}
    if time.time() - record["started_at"] < UNDELIVERED_SECONDS:
        return record
    return _done(record, "failed", "not_delivered", "The request did not reach that hub. Nothing "
                                                    "changed there. You can ask again.")


async def _card(record: dict, ask: Ask) -> dict:
    task = next((t for t in await _tasks(ask) if t.get("id") == record["task_id"]), None)
    if task is None:
        return _done(record, "unknown", "card_gone",
                     "That hub no longer knows this update. Look at its update page.")
    status = task.get("status")
    if status in ("rejected", "quarantined"):
        return _done(record, "declined", "declined", "The update was declined on that hub.")
    if status == "expired":
        return _done(record, "declined", "expired", "The approval card expired on that hub.")
    if status in ("done", "failed"):        # approved, but no receipt: it ended before it began
        result = task.get("result") if isinstance(task.get("result"), dict) else {}
        return _done(record, "refused", _said(result.get("reason"), 60) or "refused",
                     _said(result.get("reason") or task.get("error")))
    if status in ("approved", "running"):
        return {**record, "phase": "updating", "step": "accepted"}
    return {**record, "phase": "waiting"}


async def _restore(record: dict, entry: dict) -> dict:
    """Bring the other hubs of that installation onto the new code, one line for each."""
    lines = {line["gateway"]: line for line in record["restored"]}
    for row in await asyncio.to_thread(_siblings, entry):
        line = lines.get(row["id"])
        if line is not None and line["state"] != "restarting":
            continue
        if line is None:
            line = await _ask_restart(record, row, lines)
        if line["state"] == "restarting":
            line = await _restarted(line)
        lines[row["id"]] = line
        record = {**record, "restored": list(lines.values())}
        await asyncio.to_thread(_save, record)
    states = {line["state"] for line in lines.values()}
    if "restarting" in states:
        return record
    if "failed" in states:
        return _done(record, "partial", "not_restored", "The hub was updated, but not every other hub "
                                                        "of that installation runs the new code yet.")
    return _done(record, "updated")


def _restart_denied(row: dict) -> bool:
    """The Action Kernel's decision about the machine whose hub would be restarted. It is asked
    now, not when the update was: an update can take hours to be approved there."""
    from agents.core.routers.security import _admin_kernel_denial

    return _admin_kernel_denial(
        get_orch(), "host.control", "host:control",
        {"provider": "gateway", "action": "restart", "target": address(row)}, "") is not None


async def _ask_restart(record: dict, row: dict, lines: dict[str, dict]) -> dict:
    line = {"gateway": row["id"], "label": row["label"], "state": "restarting", "message": "",
            "asked_at": time.time()}
    try:
        if not passed(row):
            raise GatewayError("test_required", "Test this gateway, then restart its hub.")
        if await asyncio.to_thread(_restart_denied, row):
            raise GatewayError("kernel_denied", "This hub's safety controls refuse that restart now. "
                                                "Restart it there.", 403)
        await _ask(row["id"], "GET", "/healthz")
    except GatewayError as exc:
        if exc.code in links.CUT_SHORT:
            raise
        if exc.code == "hub_not_running":
            return {**line, "state": "not_running", "message": "Not running. It starts with the new code."}
        return {**line, "state": "failed", "message": exc.message}
    # Written before it is sent, like the update itself.
    await asyncio.to_thread(_save, {**record, "restored": [*lines.values(), line]})
    await asyncio.to_thread(audit, "gateway.restart.requested", row, "restart onto the updated code asked for",
                            update=record["id"])
    try:
        status, said = await _ask(row["id"], "POST", f"{OPS}/restart", {"confirm": "restart"})
    except GatewayError as exc:
        if exc.code in NEEDS_OWNER:
            return {**line, "state": "failed", "message": exc.message}
        return line                   # the answer was cut off: its uptime will tell
    if status != 202:
        return {**line, "state": "failed", "message": _said(said.get("detail") or said.get("error"))}
    if said.get("status") == "pending_approval":      # H160: its approval mode asks first
        return {**line, "state": "failed", "message": "Its approval mode asks first. Accept the restart card on "
                                                      "that hub, and it starts with the new code."}
    return line


async def _restarted(line: dict) -> dict:
    waited = time.time() - line["asked_at"]
    with contextlib.suppress(GatewayError):
        _status, health = await _ask(line["gateway"], "GET", "/healthz")
        uptime = health.get("uptime_seconds")
        if isinstance(uptime, (int, float)) and uptime < waited:
            status, _ready = await _ask(line["gateway"], "GET", "/readyz")
            if status == 200:
                return {**line, "state": "restored"}
    if waited < RESTART_SECONDS:
        return line
    return {**line, "state": "failed", "message": "It did not come back on the new code. Restart it there."}


def follow(gid: str) -> None:
    """See an unfinished update through in the background (one follower for each gateway)."""
    loop, running = asyncio.get_running_loop(), _followers.get(gid)
    if running is None or running.done() or running.get_loop() is not loop:
        _followers[gid] = loop.create_task(_follow(gid))


async def _follow(gid: str) -> None:
    wait = SOON
    while True:
        record = await asyncio.to_thread(record_of, gid)
        if record is None or record["phase"] == "done" or record["paused"]:
            return
        if await asyncio.to_thread(links.stopped):    # nothing is contacted, and nothing is lost
            await asyncio.sleep(SOON)
            continue
        try:
            after = await _advance(record)
        except GatewayError as exc:
            if exc.code == "gateway_not_found":
                return
            if exc.code in links.CUT_SHORT:
                await asyncio.sleep(SOON)
                continue
            # The restoring lines written during this look stay; only the trouble is added.
            record = await asyncio.to_thread(record_of, gid) or record
            known = record["trouble"] or {}
            after = {**record, "paused": exc.code in NEEDS_OWNER, "trouble":
                     known if known.get("code") == exc.code else _trouble(exc)}
        except OSError:                 # this hub could not write its journal
            logger.warning("the gateway update journal could not be written", exc_info=True)
            await asyncio.sleep(LATER)
            continue
        except Exception:  # noqa: BLE001 — another machine's answer, of a shape nobody expects
            logger.warning("a gateway update could not be followed", exc_info=True)
            after = {**record, "paused": True, "trouble": _trouble(GatewayError(
                "not_a_hub", "That hub answers in a way this version does not know."))}
        if after["phase"] != "done" and time.time() - after["followed_at"] > FOLLOW_SECONDS:
            after = {**after, "paused": True}
        if after != record:
            await asyncio.to_thread(_save, after)
            wait = SOON
            if after["phase"] == "done":
                await asyncio.to_thread(_audit, "gateway.update.ended",
                                        f"update to {after['to'][:12]} at {after['address']}: {after['result']}",
                                        {key: after[key] for key in ("gateway", "label", "address", "from", "to",
                                                                     "task_id", "result", "code")}
                                        | {"update": after["id"]})
                return
        else:
            quiet = record["phase"] == "waiting" or \
                record["trouble"] and time.time() - record["trouble"]["since"] > 120
            wait = min(wait * 1.5, LATER if quiet else SOON)
        await asyncio.sleep(wait)


async def look_again(gid: str) -> dict:
    """The owner wants to know now: follow it again, also after it was paused."""
    record = await asyncio.to_thread(record_of, gid)
    if record is None:
        raise GatewayError("no_update", "No update of that gateway was asked for here.", 404)
    if await asyncio.to_thread(links.stopped):
        raise links.stop_refusal()
    if record["phase"] != "done":
        record = {**record, "paused": False, "trouble": None, "followed_at": time.time()}
        await asyncio.to_thread(_save, record)
        task = _followers.pop(gid, None)
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        follow(gid)
    return record


async def passed_test(gid: str) -> None:
    """A gateway works again: an update that waited for the owner to repair it goes on."""
    record = await asyncio.to_thread(record_of, gid)
    if record is not None and record["phase"] != "done" and record["trouble"]:
        await look_again(gid)


async def resume() -> None:
    """After a restart of this hub: take up what was under way when it stopped."""
    try:
        under_way = (await asyncio.to_thread(listing))["updates"]
    except OSError:
        logger.warning("the gateway update journal could not be read", exc_info=True)
        return
    for record in under_way:
        if record["phase"] != "done" and not record["paused"]:
            follow(record["gateway"])


async def stop_following() -> None:
    tasks = [task for task in _followers.values() if task.get_loop() is asyncio.get_running_loop()]
    _followers.clear()
    _starting.clear()
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


# ── all of them ──────────────────────────────────────────────────────

def _row(gid: str, label: str, state: str, code: str = "", message: str = "", **more: Any) -> dict:
    return {"gateway": gid, "label": label, "state": state, "code": code, "message": message, **more}


async def _one(entry: dict, allowed: Callable[[dict], Awaitable[None]]) -> dict:
    gid, label = entry["id"], entry["label"]
    try:
        if not passed(entry):
            raise GatewayError("test_required", "Test this gateway first.")
        try:
            await allowed(entry)
        except GatewayError as exc:
            return _row(gid, label, "refused", exc.code, exc.message)
        plan = await check(gid)
        if "up_to_date" in plan["refused"]:
            return _row(gid, label, "up_to_date")
        if not plan["can_apply"]:
            return _row(gid, label, "refused", plan["refused"][0] if plan["refused"] else "refused",
                        ", ".join(plan["refused"]))
        record = await start(gid, plan["to"])
        return _row(gid, label, "refused" if record["phase"] == "done" else "asked",
                    record["code"], record["message"])
    except GatewayError as exc:
        return _row(gid, label, "failed" if exc.code != "update_running" else "under_way", exc.code, exc.message)
    except Exception:  # noqa: BLE001 — one odd hub never holds up the others
        logger.warning("a gateway could not be asked to update", exc_info=True)
        return _row(gid, label, "failed", "failed", "That hub could not be asked.")


async def _this_hub() -> dict:
    """This hub, last: its card is queued in its own approvals like any update of it."""
    from agents.core import hub_update, hub_update_apply
    from agents.core.hub_gateways import LOCAL_ID, LOCAL_LABEL

    action, _refused = await asyncio.to_thread(hub_update.start_fetch)
    until = time.monotonic() + FETCH_SECONDS
    while action and action["status"] == "running" and time.monotonic() < until:
        await asyncio.sleep(0.3)
        action = await asyncio.to_thread(hub_update.action, action["id"])
    try:
        queued = await asyncio.to_thread(hub_update_apply.request_apply, get_orch())
    except hub_update_apply.UpdateRefused as exc:
        if "up_to_date" in (exc.code, *exc.detail.split("; ")):
            return _row(LOCAL_ID, LOCAL_LABEL, "up_to_date")
        return _row(LOCAL_ID, LOCAL_LABEL, "refused", exc.code, _said(exc.detail or exc.code))
    return _row(LOCAL_ID, LOCAL_LABEL, "asked", task_id=queued["pending"])


async def start_all(allowed: Callable[[dict], Awaitable[None]]) -> list[dict]:
    """Ask every saved hub, and this one, to update to its own trusted target. One that cannot
    be reached holds up nobody. Hubs of one installation are asked once, through the first.
    *allowed* raises for a machine this hub's own controls refuse; it is not contacted."""
    entries = await asyncio.to_thread(registry().all)
    first: dict[Any, dict] = {}
    # The default profile updates an installation when it is saved and usable.
    for entry in sorted(entries, key=lambda e: (not passed(e), bool((e.get("ssh") or {}).get("profile")))):
        first.setdefault(checkout(entry) or entry["id"], entry)
    asked = await asyncio.gather(*(_one(entry, allowed) for entry in first.values()))
    rows = {row["gateway"]: row for row in asked}
    for entry in entries:
        if entry["id"] not in rows:
            with_ = first[checkout(entry) or entry["id"]]["label"]
            rows[entry["id"]] = _row(entry["id"], entry["label"], "together", "together",
                                     f"Same installation as “{with_}”.", together_with=with_)
    return [*(rows[entry["id"]] for entry in entries), await _this_hub()]
