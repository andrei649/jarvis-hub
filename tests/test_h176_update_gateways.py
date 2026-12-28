"""H176 — update the hubs behind the saved gateways, one or all, and see each one through.

The far hubs are real HTTP servers on loopback that answer like a hub's own update pages; this
hub is driven through its routes, as the desktop does. The same path against a real SSH server
and a real second hub is in ``test_h176_real_hub_over_ssh.py``.
"""
from __future__ import annotations

import json
import time
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from starlette.responses import JSONResponse

from tests.platform_marks import ssh_forward_posix
from tests.test_h175_gateways import (  # noqa: F401 - fixtures
    FAR_KEY,
    GW,
    OWNER,
    FarHub,
    add,
    controls,
    home,
    hub,
    passing,
    serving,
    ssh,
)

OLD, NEW, NEWER = "a" * 40, "b" * 40, "c" * 40


class UpdatableHub(FarHub):
    """A hub's update pages: plan, fetch, the approval card, receipts, restart."""

    def __init__(self) -> None:
        super().__init__()
        self.head, self.target, self.refused = OLD, NEW, []
        self.tasks: list[dict] = [{"id": 4, "kind": "note", "status": "done", "payload": {}}]
        self.receipts: list[dict] = []
        self.current: dict | None = None
        self.born, self.lose_apply, self.apply_to, self.down = time.monotonic() - 500, False, None, False
        self.asks_first = False             # its approval mode: a restart is a card there
        self.on_apply = lambda: None

    def paths(self, method="POST"):
        return [path.split("?")[0] for verb, path, _h, _b in self.seen if verb == method]

    def applied(self) -> int:
        return self.paths().count("/api/admin/ops/update/apply")

    async def answer(self, request):
        path, said = request.url.path, await super().answer(request)
        if said.status_code == 401 or path == "/api/nodes":
            return said
        if self.down:
            return JSONResponse({"detail": "starting"}, 503)
        body = json.loads(await request.body() or b"{}")
        if path.endswith("/ops/update/fetch"):
            return JSONResponse({"id": "f1", "status": "running"}, 202)
        if path.endswith("/ops/actions/f1"):
            return JSONResponse({"id": "f1", "status": "ok"})
        if path.endswith("/ops/update/plan"):
            refused = self.refused or (["up_to_date"] if self.head == self.target else [])
            return JSONResponse({"from": self.head, "to": self.target, "from_version": "1", "to_version": "2",
                                 "commits": [{"sha": self.target, "subject": "Newer\x1b[31m things"}],
                                 "commit_count": 1, "tag": None, "migrations": [], "dependencies": {"changed": False},
                                 "can_apply": not refused, "refused": refused})
        if path.endswith("/ops/update/apply"):
            self.on_apply()
            to = self.apply_to or body["ref"]
            self.tasks.append({"id": self.tasks[-1]["id"] + 1, "kind": "hub.update", "status": "proposed",
                               "payload": {"to": to}, "result": None})
            if self.lose_apply:
                return JSONResponse("lost on the way", 502)
            return JSONResponse({"pending": True, "task_id": self.tasks[-1]["id"], "from": self.head, "to": to}, 202)
        if path.endswith("/ops/update/receipts"):
            return JSONResponse({"in_progress": self.current, "receipts": self.receipts})
        if path.endswith("/ops/restart"):
            if self.asks_first:
                return JSONResponse({"status": "pending_approval", "task_id": 4}, 202)
            self.born = time.monotonic()
            return JSONResponse({"accepted": True}, 202)
        if path == "/autonomy/tasks":
            return JSONResponse({"tasks": self.tasks})
        if path.endswith("/decision"):
            next(t for t in self.tasks if str(t["id"]) in path)["status"] = "rejected"
            return JSONResponse({"ok": True})
        if path == "/readyz":
            return JSONResponse({"ready": True})
        return said

    def serve(self):
        @contextmanager
        def up():
            from starlette.routing import Route

            self.app.router.routes[0] = Route("/healthz", lambda r: JSONResponse(
                {"status": "ok", "uptime_seconds": time.monotonic() - self.born}))
            with serving(self.app) as port:
                self.port, self.url = port, f"http://127.0.0.1:{port}"
                yield self
        return up()

    def finish(self, result="verified", **more):
        self.receipts.append({"id": "r1", "kind": "update", "task_id": self.tasks[-1]["id"], "to": self.target,
                              "phase": "done", "result": result, **more})
        if result == "verified":
            self.head = self.target


@pytest.fixture
def far():
    with UpdatableHub().serve() as there:
        yield there


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    from agents.core import hub_gateway_updates as updates

    monkeypatch.setattr(updates, "SOON", 0.02)
    monkeypatch.setattr(updates, "LATER", 0.05)


def ask(hub, row, to=NEW):  # noqa: F811
    return hub.post(f"{GW}/{row['id']}/update", json={"to": to})


def state(hub, row):  # noqa: F811
    return next(u for u in hub.get(f"{GW}/updates").json()["updates"] if u["gateway"] == row["id"])


def when(hub, row, seen, seconds=8):  # noqa: F811
    end = time.monotonic() + seconds
    while not seen(now := state(hub, row)):
        assert time.monotonic() < end, now
        time.sleep(0.02)
    return now


def ended(hub, row):  # noqa: F811
    return when(hub, row, lambda u: u["phase"] == "done")


# ── one ──────────────────────────────────────────────────────────────

def test_an_update_is_asked_for_once_approved_there_and_followed_to_its_receipt(hub, far):  # noqa: F811
    row = passing(hub, url=far.url)
    plan = hub.post(f"{GW}/{row['id']}/update/check").json()["plan"]
    assert (plan["to"], plan["can_apply"], plan["fetch"]) == (NEW, True, "ok")
    assert plan["commits"][0]["subject"] == "Newer [31m things", "words of another machine are plain text"
    assert ask(hub, row).json()["update"]["phase"] == "waiting"
    assert ask(hub, row).json()["update"]["phase"] == "waiting", "a second press joins the first"
    assert far.applied() == 1
    far.current = {"kind": "update", "task_id": far.tasks[-1]["id"], "phase": "restarting", "result": None}
    assert when(hub, row, lambda u: u["phase"] == "updating" and u["step"])["step"] == "restarting"
    far.down = True                     # it restarts: that is no failure
    assert when(hub, row, lambda u: u["trouble"])["phase"] == "updating"
    far.down, far.current = False, None
    far.finish(approved_by="owner")
    done = ended(hub, row)
    assert (done["result"], done["receipt"]["approved_by"], done["trouble"]) == ("updated", "owner", None)
    assert not any(p.endswith("/decision") for p in far.paths()), "nothing here ever approves over there"
    time.sleep(0.4)
    quiet = len(far.seen)
    time.sleep(0.4)
    assert len(far.seen) == quiet, "a finished update is not looked at again"


@pytest.mark.parametrize(("there", "result", "code"), [
    ("rejected", "declined", "declined"), ("expired", "declined", "expired"), ("failed", "refused", "refused")])
def test_a_card_that_is_declined_or_expires_there_ends_the_update(hub, far, there, result, code):  # noqa: F811
    row = passing(hub, url=far.url)
    ask(hub, row)
    far.tasks[-1]["status"] = there
    done = ended(hub, row)
    assert (done["result"], done["code"]) == (result, code)


@pytest.mark.parametrize(("there", "here"), [
    ("rolled_back", "rolled_back"), ("rollback_incomplete", "incomplete"), ("refused", "refused"), ("failed", "failed")])
def test_an_update_that_did_not_hold_is_never_called_done(hub, far, there, here):  # noqa: F811
    row = passing(hub, url=far.url)
    ask(hub, row)
    far.finish(there, reason="the readiness check failed")
    done = ended(hub, row)
    assert (done["result"], done["message"]) == (here, "the readiness check failed")
    assert done["restored"] == [], "no other hub is restarted onto code that did not hold"


def test_only_the_commit_the_owner_saw_is_asked_for(hub, far):  # noqa: F811
    row = passing(hub, url=far.url)
    far.target = NEWER
    refused = ask(hub, row)
    assert (refused.status_code, refused.json()["error"]) == (409, "plan_changed")
    assert ask(hub, row, "main").status_code in (400, 422)
    assert far.applied() == 0
    # ... and when that hub makes a card for another one after all, the card is declined there
    far.target, far.apply_to = NEW, NEWER
    said = ask(hub, row).json()["update"]
    assert (said["result"], said["code"]) == ("refused", "plan_changed")
    assert far.tasks[-1]["status"] == "rejected"


def test_a_request_whose_answer_was_lost_is_found_and_never_sent_twice(hub, far):  # noqa: F811
    row = passing(hub, url=far.url)
    far.lose_apply = True
    assert ask(hub, row).json()["update"]["phase"] == "asking"
    found = when(hub, row, lambda u: u["phase"] == "waiting")
    assert found["task_id"] == far.tasks[-1]["id"] and far.applied() == 1


def test_a_request_that_never_arrived_is_said_so_and_can_be_made_again(hub, far, monkeypatch):  # noqa: F811
    from agents.core import hub_gateway_updates as updates

    monkeypatch.setattr(updates, "UNDELIVERED_SECONDS", 0.2)
    row = passing(hub, url=far.url)
    far.lose_apply, far.on_apply = True, lambda: far.tasks.append(
        {"id": 5, "kind": "hub.update", "status": "proposed", "payload": {"to": NEWER}})
    far.apply_to = NEWER                       # somebody else's card is not taken for ours
    assert ask(hub, row).json()["update"]["phase"] == "asking"
    assert ended(hub, row)["code"] == "not_delivered"
    far.lose_apply, far.on_apply, far.apply_to = False, lambda: None, None
    assert ask(hub, row).json()["update"]["phase"] == "waiting"


def test_an_update_is_taken_up_again_after_this_hub_restarts(hub, far):  # noqa: F811
    from agents import web

    row = passing(hub, url=far.url)
    # The other hub has the request, but this one stops before it can note the answer.
    from agents.core import hub_gateway_updates as updates

    noted = {}
    far.on_apply = lambda: noted.update(json.loads(updates._path().read_text(encoding="utf-8"))["updates"][row["id"]])
    far.lose_apply = True
    ask(hub, row)
    assert noted["phase"] == "asking" and noted["to"] == NEW, "it is written down before it is sent"
    hub.__exit__(None, None, None)
    asked = len(far.seen)
    time.sleep(0.15)
    assert len(far.seen) == asked, "a stopped hub follows nothing"
    far.finish()
    with TestClient(web.app, headers=OWNER, base_url="http://127.0.0.1:8080") as again:
        assert ended(again, row)["result"] == "updated"
    assert far.applied() == 1
    hub.__enter__()


def test_the_emergency_stop_holds_updates_and_following(hub, far, controls):  # noqa: F811
    row = passing(hub, url=far.url)
    ask(hub, row)
    controls.kill_switch.engage(reason="test")
    time.sleep(1)                       # what was already on its way may still arrive
    quiet = len(far.seen)
    time.sleep(0.6)
    assert len(far.seen) == quiet, "nothing is contacted while this hub is stopped"
    for path in (f"{row['id']}/update/follow", "updates"):
        refused = hub.post(f"{GW}/{path}", json={})
        assert (refused.status_code, refused.json()["error"]) == (409, "gateway_stopped"), path
    assert ask(hub, row).json()["error"] == "gateway_stopped"
    controls.kill_switch.disengage()
    far.finish()
    assert ended(hub, row)["result"] == "updated"


def test_the_action_kernel_decides_about_the_machine_that_would_change(hub, far, monkeypatch):  # noqa: F811
    from agents.core.routers import security

    asked = []
    row = passing(hub, url=far.url)
    monkeypatch.setattr(security, "_admin_kernel_denial",
                        lambda orch, action, scope, payload, token: asked.append((action, payload)) or {"no": 1})
    for path, body in ((f"{row['id']}/update", {"to": NEW}), ("updates", {})):
        refused = hub.post(f"{GW}/{path}", json=body)
        assert (refused.status_code, refused.json()["error"]) == (403, "kernel_denied")
    assert asked[0] == ("host.control", {"provider": "gateway", "action": "update", "target": row["address"]})
    assert far.applied() == 0


def test_update_all_asks_the_action_kernel_about_each_machine(hub, far, monkeypatch):  # noqa: F811
    from agents.core.routers import security

    with UpdatableHub().serve() as other:
        refused, allowed = passing(hub, url=far.url), passing(hub, url=other.url, label="other")
        asked = []

        def decide(orch, action, scope, payload, token):
            asked.append((action, payload["action"], payload["target"], token))
            return "not that machine" if payload["target"] == refused["address"] else None

        monkeypatch.setattr(security, "_admin_kernel_denial", decide)
        rows = hub.post(f"{GW}/updates", headers={"x-capability-token": "mine"}).json()["results"]
        found = {row["gateway"]: (row["state"], row["code"]) for row in rows}
        assert found[refused["id"]] == ("refused", "kernel_denied") and found[allowed["id"]] == ("asked", "")
        assert (far.applied(), other.applied()) == (0, 1)
        assert far.paths() == [], "a machine that was refused is not even asked for its plan"
        for row in (refused, allowed):
            assert ("host.control", "update", row["address"], "mine") in asked


@ssh_forward_posix
@pytest.mark.enable_socket
def test_a_profile_beside_the_updated_hub_is_restarted_only_when_the_kernel_allows_it(hub, far, ssh, monkeypatch):  # noqa: F811
    from agents.core.routers import security

    with UpdatableHub().serve() as second:
        first, beside = over_ssh(hub, far, "Main"), over_ssh(hub, second, "Work", profile="work")
        asked = []

        def decide(orch, action, scope, payload, token):
            asked.append((payload["action"], payload["target"]))
            return "not that one" if payload["action"] == "restart" else None

        monkeypatch.setattr(security, "_admin_kernel_denial", decide)
        assert ask(hub, first).status_code == 202
        far.finish()
        done = ended(hub, first)
        assert (done["result"], done["code"]) == ("partial", "not_restored")
        (line,) = [line for line in done["restored"] if line["label"] == "Work"]
        assert line["state"] == "failed" and "safety controls" in line["message"]
        assert ("restart", beside["address"]) in asked and "/api/admin/ops/restart" not in second.paths()


def test_with_the_action_kernel_on_the_owner_can_still_update(hub, far, controls, monkeypatch):  # noqa: F811
    from agents.core.autonomy.policy import AutonomyPolicy
    from agents.core.security.capability import CapabilityBroker

    row = passing(hub, url=far.url)
    controls.capabilities, controls.autonomy_policy = CapabilityBroker(), AutonomyPolicy()
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    monkeypatch.setenv("NERVA_ACTION_KERNEL", "1")
    bogus = hub.post(f"{GW}/{row['id']}/update", json={"to": NEW}, headers={"x-capability-token": "bogus"})
    assert (bogus.status_code, bogus.json()["error"], far.applied()) == (403, "kernel_denied", 0)
    assert ask(hub, row).status_code == 202


def test_the_audit_log_names_the_machine_that_was_asked(hub, far, controls):  # noqa: F811
    rows = []
    controls.intent_log = type("Log", (), {"record": staticmethod(lambda **row: rows.append(row))})
    row = passing(hub, url=far.url)
    ask(hub, row)
    far.finish()
    ended(hub, row)
    assert [r["action"] for r in rows] == ["gateway.update.requested", "gateway.update.ended"]
    for said in rows:
        assert said["metadata"]["address"] == row["address"] and row["address"] in said["why"]
        assert (said["metadata"]["from"], said["metadata"]["to"]) == (OLD, NEW)
    assert FAR_KEY not in json.dumps(rows)


def test_a_refused_key_stops_the_following_until_the_owner_repairs_it(hub, far):  # noqa: F811
    row = passing(hub, url=far.url)
    ask(hub, row)
    far.key = "another"
    held = when(hub, row, lambda u: u["paused"])
    assert held["trouble"]["code"] == "access_refused"
    time.sleep(0.4)
    quiet = len(far.seen)
    time.sleep(0.4)
    assert len(far.seen) == quiet
    far.key = FAR_KEY
    far.finish()
    assert hub.post(f"{GW}/{row['id']}/update/follow").status_code == 200
    assert ended(hub, row)["result"] == "updated"


def test_a_gateway_that_moves_or_goes_is_no_longer_followed(hub, far):  # noqa: F811
    row = passing(hub, url=far.url)
    ask(hub, row)
    with UpdatableHub().serve() as other:
        moved = hub.put(f"{GW}/{row['id']}", json={"expected_revision": row["revision"], "label": row["label"],
                                                  "url": other.url, "token": FAR_KEY, "headers": []})
        assert moved.status_code == 200, moved.text
        assert (ended(hub, row)["result"], other.seen) == ("unfollowed", [])
        hub.delete(f"{GW}/{row['id']}")
        assert hub.get(f"{GW}/updates").json() == {"updates": []}


def test_a_damaged_journal_is_kept_aside_and_does_not_block_anything(hub, far):  # noqa: F811
    from agents.core import hub_gateway_updates as updates

    row = passing(hub, url=far.url)
    updates._path().write_text('{"updates": {"x": {"phase": 7}}}', encoding="utf-8")
    assert hub.get(f"{GW}/updates").json() == {"updates": []}
    assert updates._path().with_suffix(".json.corrupt").exists()
    assert ask(hub, row).json()["update"]["phase"] == "waiting"


def test_answers_of_an_unknown_shape_stop_the_following_and_nothing_else(hub, far):  # noqa: F811
    row = passing(hub, url=far.url)
    ask(hub, row)
    far.receipts = 7
    held = when(hub, row, lambda u: u["paused"])
    assert held["trouble"]["code"] == "not_a_hub"
    far.receipts = []
    far.finish()
    hub.post(f"{GW}/{row['id']}/update/follow")
    assert ended(hub, row)["result"] == "updated"


def test_a_journal_that_cannot_be_read_does_not_keep_this_hub_from_starting(controls):  # noqa: F811
    import asyncio

    from agents import web
    from agents.core import hub_gateway_updates as updates
    from agents.core.routers import gateways

    updates._path().mkdir(parents=True)          # where the file should be
    async def start():
        async with gateways._lifespan(web.app):
            return "up"
    assert asyncio.run(start()) == "up"


# ── the other hubs of one installation, and all of them ──────────────

def over_ssh(hub, far, label, **more):  # noqa: F811
    return passing(hub, kind="ssh", label=label, ssh={
        "host": "box.example", "user": "nerva", "hub_port": far.port, "hub_dir": "~/nerva", **more})


@ssh_forward_posix
@pytest.mark.enable_socket
def test_every_profile_of_that_installation_is_brought_onto_the_new_code(hub, far, ssh, monkeypatch):  # noqa: F811
    with UpdatableHub().serve() as work, UpdatableHub().serve() as lab, UpdatableHub().serve() as elsewhere, \
            UpdatableHub().serve() as asking:
        main = over_ssh(hub, far, "Main")
        second = over_ssh(hub, work, "Work", profile="work")
        third = over_ssh(hub, lab, "Lab", profile="lab")
        over_ssh(hub, elsewhere, "Elsewhere", hub_dir="~/another")
        over_ssh(hub, asking, "Asking", profile="asking")
        asking.asks_first = True
        ask(hub, main)
        assert ask(hub, second).json()["error"] == "update_running", "one installation, one update"
        lab.key = "changed there"                                  # this one cannot be asked
        far.finish()
        done = ended(hub, main)
    assert done["result"] == "partial"
    lines = {line["label"]: (line["state"], line["message"]) for line in done["restored"]}
    assert lines["Main"] == lines["Work"] == ("restored", "")
    assert lines["Lab"] == ("failed", "That hub no longer accepts the saved access key.") and len(lines) == 4
    assert lines["Asking"][0] == "failed" and "Accept the restart card on that hub" in lines["Asking"][1]
    assert work.paths().count("/api/admin/ops/restart") == 1
    assert "/api/admin/ops/restart" not in elsewhere.paths() + far.paths()
    assert third["id"] != second["id"]


@ssh_forward_posix
@pytest.mark.enable_socket
def test_update_all_asks_every_hub_once_and_one_that_is_away_holds_up_nobody(hub, far, ssh, monkeypatch):  # noqa: F811
    from agents.core import hub_update, hub_update_apply

    monkeypatch.setattr(hub_update, "start_fetch", lambda: (None, "not_a_git_checkout"))
    monkeypatch.setattr(hub_update_apply, "request_apply", lambda orch: {"pending": 31, "plan": {}})
    with UpdatableHub().serve() as work, UpdatableHub().serve() as current, UpdatableHub().serve() as away:
        over_ssh(hub, work, "Work", profile="work")
        over_ssh(hub, far, "Main")
        passing(hub, label="Current", url=current.url)
        current.target = OLD
        passing(hub, label="Away", url=away.url)
        away.down = True
        add(hub, label="Untested", url="http://127.0.0.1:9")
        answer = hub.post(f"{GW}/updates", json={})
    assert answer.status_code == 202, answer.text
    assert {row["label"]: (row["state"], row["code"]) for row in answer.json()["results"]} == {
        "Main": ("asked", ""), "Work": ("together", "together"), "Current": ("up_to_date", ""),
        "Away": ("failed", "gateway_unreachable"), "Untested": ("failed", "test_required"),
        "This hub": ("asked", "")}
    assert (far.applied(), work.applied(), current.applied()) == (1, 0, 0)


def test_the_update_pages_are_the_owners_only(hub, far):  # noqa: F811
    row = passing(hub, url=far.url)
    for method, path in (("GET", "updates"), ("POST", "updates"), ("GET", "ssh-hosts"), ("POST", f"{row['id']}/start"),
                         ("POST", f"{row['id']}/update"), ("POST", f"{row['id']}/update/check"),
                         ("POST", f"{row['id']}/update/follow")):
        said = hub.request(method, f"{GW}/{path}", headers={"X-Admin-Token": "wrong"}, json={"to": NEW})
        assert said.status_code in (401, 403), (path, said.status_code)
    assert far.applied() == 0
