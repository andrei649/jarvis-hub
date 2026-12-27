"""H173 — preview, update and recover the hub and its pages from a branch the owner chose.

Real git checkouts and the hub's own routes, cards and boot step. What is pinned: the choice drives
the check, the plan and the update, survives the update, the rollback and a restore, and is changed
only by a card a person accepts; the pages of the HUD move with the code and back; a count that is
not known is said to be unknown; and how it ended is in the audit log.
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.cli.client import HubClient
from agents.cli.nerva import Context, main
from agents.core import app_state, hub_update, hub_update_apply, hub_update_repair
from agents.core.autonomy import irreversible
from tests.test_h624_update_apply import (  # noqa: F401 — the fixture and its helpers
    ADMIN,
    USER,
    _accept,
    _head,
    _pin,
    _request_apply,
    _run,
    upd,
)

REPO = Path(__file__).resolve().parents[1]
OPS = "/api/admin/ops/update"
PAGE = "agents/web/v2/assets/index-one.js"


def _publish_on(u, branch, version, files=None):
    """A new version on *branch* of the remote; the checkout has not fetched it."""
    env = u.env
    known = _run(u.upstream, "branch", "--list", branch, env=env)
    _run(u.upstream, "checkout", "-q", *([] if known else ["-b"]), branch, env=env)
    for path, text in {"agents/__init__.py": f'__version__ = "{version}"\n', **(files or {})}.items():
        (u.upstream / path).parent.mkdir(parents=True, exist_ok=True)
        (u.upstream / path).write_text(text, encoding="utf-8")
    _run(u.upstream, "add", ".", env=env)
    _run(u.upstream, "commit", "-q", "-m", f"release {version}", env=env)
    _run(u.upstream, "push", "-q", "origin", f"HEAD:{branch}", env=env)
    return _run(u.upstream, "rev-parse", "HEAD", env=env)


def _check(u):
    return u.client.get(OPS, headers=ADMIN).json()


def _follow(u, branch, remote="origin"):
    asked = u.client.post(f"{OPS}/channel", headers=ADMIN, json={"branch": branch, "remote": remote})
    assert asked.status_code == 202, asked.text
    return asked.json()["task_id"]


def _boots(u, version, *, ready=True):
    """The start after a restart: ``web.py``'s boot step, and the check it leaves to a thread,
    which runs here instead."""
    hub_update.reset_for_tests()
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(hub_update_apply, "verify_after_restart", lambda: None)
        left = hub_update_apply.on_boot()
    if left is not None and left.get("result") is None:
        hub_update_apply.verify_after_restart(
            lambda: {"ready": ready, "version": version, "commit": _head(u)}, deadline=0, poll=0)


@pytest.fixture
def booted(monkeypatch):
    """What a start writes about itself goes with the test."""
    monkeypatch.setitem(hub_update_apply._BOOT, "commit", None)
    monkeypatch.setitem(hub_update_apply._BOOT, "started_at", None)


def _nerva(u, *argv):
    def through(request, **_kw):
        answer = u.client.request(request.get_method(), request.full_url.split("8765", 1)[1],
                                  headers={**ADMIN, "Content-Type": "application/json"}, content=request.data)
        assert answer.status_code < 400, answer.text
        return io.BytesIO(answer.content)

    out = io.StringIO()
    code = main(list(argv), context=Context(
        environ={"NERVA_HUB_URL": "http://127.0.0.1:8765", "JARVIS_ADMIN_TOKEN": "adm-h624"},
        client_factory=lambda env: HubClient.from_env(env, opener=through), out=out, err=out, inp=io.StringIO()))
    return code, out.getvalue()


def test_an_owner_channel_drives_preview_update_and_recovery_and_outlives_them(upd, booted, monkeypatch):  # noqa: F811
    monkeypatch.setattr(app_state, "get_orch", lambda: upd.orch)
    base = _publish_on(upd, "main", "1.0.1", {PAGE: "old page\n", "agents/core/store.py": "import sqlite3\n"})
    _run(upd.work, "pull", "-q", "--ff-only", env=upd.env)
    beta = _publish_on(upd, "beta", "1.1.0", {PAGE: "new page\n", "agents/core/store.py": "import sqlite3  # v2\n"})

    waiting = _follow(upd, "beta")                       # the checkout had never seen that branch
    card = upd.orch.autonomy.tasks[waiting]
    assert (card.kind, card.risk_tier) == ("hub.update_channel", irreversible.RISK_TIER)
    assert card.payload["preview"]["from"] == "origin/main" and card.payload["preview"]["to"] == "origin/beta"
    assert card.payload["preview"]["newest_commit"] == beta and card.payload["preview"]["its_version"] == "1.1.0"
    assert _check(upd)["follows"]["source"] == "checkout" and _check(upd)["behind"] == 0    # a card changes nothing
    assert _accept(upd, waiting, who="policy")["status"] == "refused"
    assert _check(upd)["follows"]["label"] == "origin/main"
    assert _accept(upd, waiting)["status"] == "ok"

    _pin(beta)
    seen = _check(upd)
    assert seen["follows"]["source"] == "owner" and seen["upstream"] == "origin/beta" and seen["behind"] == 1
    assert seen["branch"] == "main" and seen["can_apply"] is True, seen["apply_refused"]
    plan = upd.client.get(f"{OPS}/plan", headers=ADMIN).json()
    assert (plan["from"], plan["to"], plan["hud_bundle_changed"]) == (base, beta, True)
    queued = _request_apply(upd)
    assert "reload open pages" in upd.orch.autonomy.tasks[queued["task_id"]].payload["preview"]["frontend"]
    assert _accept(upd, queued["task_id"])["status"] == "ok"
    assert (upd.work / PAGE).read_text(encoding="utf-8") == "new page\n"
    _boots(upd, "1.1.0")
    assert _check(upd)["last_receipt"]["result"] == "verified"
    assert _check(upd)["follows"]["label"] == "origin/beta" and "nothing to apply" in " ".join(_check(upd)["apply_refused"])

    back = upd.client.post(f"{OPS}/rollback", headers=ADMIN, json={"restore_data": True}).json()
    assert _accept(upd, back["task_id"])["status"] == "ok"
    done = subprocess.run(                                # older data comes back at that start, in a process of its own
        [sys.executable, "-c", "from agents.core import backup; "
         "print(backup.apply_pending_restore(runtime_wait=0)['status'])"], cwd=REPO, capture_output=True, text=True,
        env={**os.environ, "JARVIS_HOME": str(upd.data)}, timeout=120, check=False)
    assert done.stdout.startswith("restored"), (done.stdout, done.stderr[-2000:])
    _boots(upd, "1.0.1")
    assert _head(upd) == base and (upd.work / PAGE).read_text(encoding="utf-8") == "old page\n"
    rows = upd.client.get(f"{OPS}/receipts", headers=ADMIN).json()["receipts"]
    assert [(r["kind"], r["result"], r["from"], r["to"]) for r in rows if r.get("result")] == [
        ("update", "verified", base, beta), ("rollback", "rolled_back", beta, base)]
    assert _check(upd)["follows"]["label"] == "origin/beta"           # the choice is not undone by any of it
    logged = {r["action"]: r["metadata"] for r in upd.orch.intent_log.records if r["action"].startswith("hub.")}
    assert logged["hub.update.outcome"]["result"] == "verified" and logged["hub.update.outcome"]["to"] == beta
    assert logged["hub.rollback.outcome"]["result"] == "rolled_back" and logged["hub.rollback.outcome"]["to"] == base


def test_a_failed_version_from_the_channel_goes_back_by_itself_and_the_log_says_so(upd, booted, monkeypatch):  # noqa: F811
    monkeypatch.setattr(app_state, "get_orch", lambda: upd.orch)
    base = _head(upd)
    beta = _publish_on(upd, "beta", "1.1.0", {PAGE: "broken page\n"})
    assert _accept(upd, _follow(upd, "beta"))["status"] == "ok"
    _pin(beta)
    assert _accept(upd, _request_apply(upd)["task_id"])["status"] == "ok"
    _boots(upd, "1.1.0", ready=False)
    assert _head(upd) == base and not (upd.work / PAGE).exists()
    _boots(upd, "1.0.0")
    said = [(r["action"], r["metadata"]["result"]) for r in upd.orch.intent_log.records if "outcome" in r["action"]]
    assert said == [("hub.update.outcome", None), ("hub.update.outcome", "rolled_back")]
    action = hub_update.snapshot()                       # what the page that followed it is told
    assert action["kind"] == "update" and action["result"] == {"result": "rolled_back"}


def test_check_now_and_an_update_at_the_computer_ask_the_channel(upd):  # noqa: F811
    _run(upd.work, "config", "remote.origin.fetch", "+refs/heads/main:refs/remotes/origin/main", env=upd.env)  # one branch cloned
    _publish_on(upd, "beta", "1.1.0")
    assert _accept(upd, _follow(upd, "beta"))["status"] == "ok"
    newest = _publish_on(upd, "beta", "1.2.0")
    assert _check(upd)["behind"] == 1
    started = upd.client.post(f"{OPS}/fetch", headers=ADMIN, json={})
    assert started.status_code == 202, started.text
    action = started.json()["id"]
    for _ in range(2000):
        if hub_update.action(action)["status"] != "running":
            break
        hub_update.time.sleep(0.01)
    assert hub_update.action(action)["lines"][0] == "$ git fetch --prune origin beta"
    assert _check(upd)["behind"] == 2 and _check(upd)["target"]["commit"] == newest
    lines = []
    with pytest.MonkeyPatch.context() as patched:        # what UPDATE.bat ends in
        patched.setattr(hub_update_repair, "diagnose", lambda: {"ok": True, "parts": []})
        done = hub_update_repair.apply_offline(lines.append, check=lambda root: None)
    assert done["status"] == "updated" and _head(upd) == newest
    assert any("of beta, the update channel you chose" in line for line in lines), lines


def test_the_channel_is_the_owners_and_a_name_that_leads_nowhere_is_refused(upd):  # noqa: F811
    for headers in ({}, USER):
        assert upd.client.post(f"{OPS}/channel", headers=headers, json={"branch": "beta"}).status_code in (401, 403)
    for body, status, error in (
        ({"branch": "beta"}, 409, "unknown_branch"), ({"branch": "x", "remote": "elsewhere"}, 409, "unknown_remote"),
        ({"branch": "--upload-pack=touch x"}, 400, "invalid_branch"), ({"branch": "a..b"}, 400, "invalid_branch"),
        ({"branch": "x.lock"}, 400, "invalid_branch"), ({"branch": "HEAD"}, 400, "invalid_branch"),
        ({"branch": "x", "remote": "--all"}, 409, "unknown_remote"), ({"branch": None}, 409, "channel_unchanged")):
        answer = upd.client.post(f"{OPS}/channel", headers=ADMIN, json=body)
        assert (answer.status_code, answer.json()["error"]) == (status, error), body
    assert upd.client.post(f"{OPS}/channel", headers=ADMIN, json={}).status_code == 422
    assert upd.orch.autonomy.tasks == {}
    task_id = _follow(upd, "main")                       # a branch it knows; the card says main, nothing else
    changed = {**upd.orch.autonomy.tasks[task_id].payload, "branch": "other"}
    assert _accept(upd, task_id, payload=changed)["reason"] == "payload_changed"
    assert not hub_update_apply._channel_path().exists()


def test_a_choice_that_cannot_be_read_stops_updates_until_it_is_made_again(upd):  # noqa: F811
    hub_update_apply._channel_path().parent.mkdir(parents=True, exist_ok=True)
    for text in ("{ half", json.dumps({"remote": "origin", "branch": "--exec=x"}), "[]"):
        hub_update_apply._channel_path().write_text(text, encoding="utf-8")
        seen = _check(upd)
        assert seen["can_apply"] is False and any("cannot be read" in why for why in seen["apply_refused"]), text
        assert upd.client.get(f"{OPS}/plan", headers=ADMIN).json()["error"] == "channel_unreadable"
        assert upd.client.post(f"{OPS}/fetch", headers=ADMIN, json={}).json()["error"] == "channel_unreadable"
    assert _accept(upd, _follow(upd, None))["status"] == "ok"
    assert _check(upd)["follows"] == {"source": "checkout", "label": "origin/main", "set_at": None, "set_by": None}


def test_a_checkout_ahead_or_apart_is_never_called_behind_and_never_reset(upd):  # noqa: F811
    (upd.work / "README.md").write_text("mine\n", encoding="utf-8")
    _run(upd.work, "commit", "-qam", "mine", env=upd.env)
    mine = _head(upd)
    _pin("f" * 40)
    hub_update_apply._trust_path().unlink()
    seen = _check(upd)
    assert (seen["ahead"], seen["behind"], seen["newer"]) == (1, 0, False)
    assert "up_to_date" in hub_update_apply.plan()["refused"] and "not_fast_forward" not in hub_update_apply.plan()["refused"]
    _publish_on(upd, "beta", "1.1.0")
    assert _accept(upd, _follow(upd, "beta"))["status"] == "ok"
    seen = _check(upd)
    assert (seen["ahead"], seen["behind"], seen["newer"]) == (1, 1, None)
    assert any("nothing is ever reset" in why for why in seen["apply_refused"])
    assert "not_fast_forward" in hub_update_apply.plan()["refused"] and _head(upd) == mine


def test_a_checkout_on_no_branch_is_offered_no_update_the_plan_would_refuse(upd):  # noqa: F811
    beta = _publish_on(upd, "beta", "1.1.0")
    assert _accept(upd, _follow(upd, "beta"))["status"] == "ok"
    _pin(beta)
    assert _check(upd)["can_apply"] is True
    _run(upd.work, "checkout", "-q", "--detach", env=upd.env)
    seen = _check(upd)
    assert "detached_head" in hub_update_apply.plan()["refused"]
    assert seen["can_apply"] is False and any("on no branch" in why for why in seen["apply_refused"])


def test_a_shallow_clone_says_the_number_is_unknown_and_still_finds_the_update(upd, monkeypatch, tmp_path):  # noqa: F811
    _publish_on(upd, "main", "1.0.1")
    shallow = tmp_path / "shallow"
    _run(tmp_path, "clone", "-q", "--depth", "1", (upd.tmp / "origin.git").as_uri(), str(shallow), env=upd.env)
    monkeypatch.setattr(hub_update, "repo_root", lambda: shallow)
    seen = _check(upd)
    assert (seen["shallow"], seen["behind"], seen["ahead"], seen["newer"]) == (True, 0, 0, False)
    newest = _publish_on(upd, "main", "1.1.0")
    _run(shallow, "fetch", "-q", "origin", env=upd.env)
    seen = _check(upd)
    assert (seen["behind"], seen["ahead"], seen["newer"]) == (None, 0, True)
    _pin(newest)
    plan = upd.client.get(f"{OPS}/plan", headers=ADMIN).json()
    assert plan["can_apply"] is True and plan["commit_count_exact"] is False
    assert "an unknown number of commit(s) behind" in _nerva(upd, "update", "channel")[1]
    assert "· about 1 commit(s)" in _nerva(upd, "update", "plan")[1]


def test_the_terminal_shows_asks_for_and_clears_the_channel(upd):  # noqa: F811
    _publish_on(upd, "team/beta", "1.1.0")
    assert "updates come from origin/main (the branch this checkout follows)" in _nerva(upd, "update", "channel")[1]
    code, said = _nerva(upd, "update", "channel", "set", "origin/team/beta")
    assert code == 0 and "take updates from origin/team/beta" in said
    assert _accept(upd, max(upd.orch.autonomy.tasks))["status"] == "ok"
    said = _nerva(upd, "update", "channel")[1]
    assert "updates come from origin/team/beta (chosen by you 20" in said and "1 commit(s) behind" in said
    assert _nerva(upd, "update", "channel", "set", "main")[0] == 2
    assert _nerva(upd, "update", "channel", "clear", "main")[0] == 2
    assert _nerva(upd, "update", "channel", "clear")[0] == 0
    assert _accept(upd, max(upd.orch.autonomy.tasks))["status"] == "ok"
    assert _check(upd)["follows"]["source"] == "checkout"


def test_the_channel_card_takes_part_in_the_signed_queue():
    from agents.core.autonomy import mediation_preflight
    from agents.core.kernel.registry import Mediation, classify

    assert classify("hub.update_channel") is Mediation.KERNEL
    assert "hub.update_channel" in mediation_preflight.PRODUCER_KINDS and "hub.update_channel" in irreversible.kinds()
    assert asyncio.run(irreversible.execute(SimpleNamespace(
        id=1, kind="hub.update_channel", payload={}, decided_by="owner", decision="accept", risk_tier=3),
        orch=None))["reason"] == "not_requested"
