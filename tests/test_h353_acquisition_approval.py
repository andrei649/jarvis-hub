"""H353 — a capability Nerva generated for itself reaches the owner, and an approval installs it signed.

Driven through the hub's own HTTP routes over its own acquisition runtime, approval queue,
worker, kernel and executor. Two things are replaced: the research and the model that writes
the package (they need a network and a model), and the container. The container's stand-in runs
the commands the verifier and the acquired runner really build, with this interpreter and
against the real sealed files, so the generated tests, the contract, its mutation and the
installed capability do execute. Docker's own isolation is not proven here.
"""

from __future__ import annotations

import asyncio
import json
import shutil
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from agents.core import settings_db
from agents.core.acquisition import acquired_runner
from agents.core.autonomy import approval_contract, irreversible
from agents.core.autonomy.queue import TaskStatus
from agents.core.autonomy_coordinator import AutonomyCoordinator
from agents.core.routers import acquisition as routes
from agents.core.skills.marketplace import SkillMarketplace
from tests.test_h32_synthesis_pipeline import GOAL, PINNED_IMAGE, _FakeResearch, _generate_ok
from tests.test_h566_h571_extension_install import LocalRunner
from tests.test_research_task_mediation import _Rig, make_queue  # noqa: F401 — fixture

ADMIN = {"X-Admin-Token": "adm-h353"}
NAME = "acme_item_parser"
CASES = [{"input": {"items": [{"id": 1}]}, "expected": [1]}]


class Hub(_Rig):
    """The rig of the mediation tests, with acquisition switched on."""

    def boot(self):
        """What a hub start does: the coordinator composes a new acquisition runtime and a new
        tool registry over the same data folder."""
        self.enabled = True
        self.orch.get_setting = lambda key, default=None: (
            self.enabled if key == "acquisition.enabled" else default)
        self.orch.marketplace = SkillMarketplace(skills_dir=str(self.home / "skills"),
                                                 db_path=str(self.home / "market.db"))
        self.worker.executor = AutonomyCoordinator(self.orch).build_executor().execute
        return self

    @property
    def runtime(self):
        return self.orch.acquisition

    def get(self, path, status=200):
        answer = self.client.get(path, headers=ADMIN)
        assert answer.status_code == status, answer.text
        return answer.json()

    def post(self, path, body=None, status=200):
        answer = self.client.post(path, headers=ADMIN, json=body or {})
        assert answer.status_code == status, answer.text
        return answer.json()

    def propose(self, goal=GOAL):
        """A captured gap, driven over HTTP to a proposal: the answer of the drive."""
        self.runtime.capture_gap({"goal": goal, "agent_id": "jarvis", "reason": "tool_not_allowed"})
        gap = self.get("/api/acquisition/requests")["requests"][0]["request_id"]
        return {**self.post(f"/api/acquisition/{gap}/drive", {"entrypoint": "run", "cases": CASES}),
                "request_id": gap}

    def decide(self, proposal_id, approve=True, status=200, **body):
        shown = self.row(proposal_id)
        return self.post(f"/api/acquisition/proposals/{proposal_id}/decision",
                         {"approve": approve, "package_hash": shown["package_hash"], **body}, status)

    def row(self, proposal_id):
        rows = self.get("/api/acquisition/proposals")["proposals"]
        return next(row for row in rows if row["proposal_id"] == proposal_id)

    def call(self, args=None):
        request = {"tool": NAME, "args": args or {"items": [{"id": 7}, {"id": 9}]}}
        return asyncio.run(self.orch.tool_rpc.handle(request))

    def gap_status(self, request_id):
        return self.runtime.request_store.get(request_id).status.value


@pytest.fixture
def hub(request, make_queue, monkeypatch, tmp_path):  # noqa: F811
    from fastapi.testclient import TestClient

    from agents import web

    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("JARVIS_ACQUISITION_SANDBOX_IMAGE", PINNED_IMAGE)
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    settings_db.init_db(force=True)
    monkeypatch.setattr(web, "ADMIN_TOKEN", ADMIN["X-Admin-Token"])
    monkeypatch.setattr(web.app, "dependency_overrides", {})
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    runner = LocalRunner(scratch)
    monkeypatch.setattr(routes, "_sandbox_runner", lambda: runner)
    monkeypatch.setattr(acquired_runner, "DockerSandboxRunner", lambda **_limits: runner)
    source = {"generate": _generate_ok}
    monkeypatch.setattr(routes, "_drive_seams", lambda: (_FakeResearch(), source["generate"], None))
    rig = Hub(*make_queue(getattr(request, "param", "enforce")))
    monkeypatch.setattr(web, "orch", rig.orch)
    rig.client = TestClient(web.app, client=("127.0.0.1", 50000))
    rig.source, rig.runner, rig.home = source, runner, tmp_path / "home"
    return rig.boot()


def _writes(comment):
    async def generate(prompt):
        package = await _generate_ok(prompt)
        return {**package, "code": f"# {comment}\n{package['code']}"}

    return generate


# ── the whole way ─────────────────────────────────────────────────────────────────────────

def test_a_generated_capability_is_shown_approved_signed_run_in_the_sandbox_and_revoked(hub):
    driven = hub.propose()
    pid = driven["proposal_id"]
    card = hub.queue.get(driven["task_id"])
    assert (card.kind, card.status, card.risk_tier) == ("skill.install", "blocked", 3)
    assert hub.queue.verified_mediation_stats()["authorized_enqueue"] == 1

    row = hub.row(pid)
    assert (row["name"], row["status"], row["can_decide"]) == (NAME, "pending", True)
    assert row["card"]["task_id"] == card.id and row["request"]["request_id"] == driven["request_id"]
    assert row["replaces"] is None
    # Proposed is not installed.
    assert hub.get("/api/acquisition/status")["packages"] == []
    assert hub.call()["reason"] == "tool_not_allowed"

    # The owner reads the source and tests that would be installed, whole.
    shown = hub.get(f"/api/acquisition/proposals/{pid}")
    written = asyncio.run(_generate_ok({}))
    assert (shown["source"], shown["tests"]) == (written["code"], written["test"])
    assert shown["scan"]["verdict"] == "safe"

    # A hub without a signing key says so before it takes the answer; the owner creates one.
    assert shown["signing_key"] is False
    refused = hub.decide(pid, status=409)
    assert refused["reason"] == "managed_signing_key_required" and refused["needs"]
    assert hub.queue.get(card.id).status == "blocked" and hub.row(pid)["status"] == "pending"
    assert hub.post("/api/acquisition/signing-key") == {"status": "created"}
    assert hub.post("/api/acquisition/signing-key") == {"status": "exists"}

    answer = hub.decide(pid)
    assert (answer["status"], answer["task_id"]) == ("installed", card.id)
    assert hub.queue.get(card.id).status == "done"
    package = hub.runtime.package_store.get(NAME)
    assert hub.runtime.package_store.verify(NAME) and package.signature.key_id == "owner"
    assert package.package_hash == shown["package_hash"]
    assert (package.path / "main.py").read_text(encoding="utf-8") == shown["source"]
    assert hub.gap_status(driven["request_id"]) == "installed"
    assert hub.row(pid)["status"] == "installed" and not hub.row(pid)["can_decide"]

    before = len(hub.runner.runs)
    ran = hub.call()
    assert ran["ok"] is True and ran["result"] == [7, 9]
    assert len(hub.runner.runs) == before + 1          # through the container, never in this process

    # A restart offers it again before anyone opens a page; the answer cannot be given twice.
    hub.boot()
    assert hub.call()["result"] == [7, 9]
    assert [p["name"] for p in hub.get("/api/acquisition/status")["packages"]] == [NAME]
    assert hub.row(pid)["replaces"] is None
    assert hub.decide(pid, status=409)["reason"] == "already_installed"

    assert hub.post(f"/api/acquisition/{NAME}/revoke")["status"] == "revoked"
    assert hub.call()["reason"] == "tool_not_allowed"
    hub.boot()
    assert hub.call()["reason"] == "tool_not_allowed"
    kinds = [event["event_type"] for event in hub.runtime.list_audit_events(limit=200)]
    for kind in ("approval.proposed", "approval.approved", "signature.created", "install.committed",
                 "registry.registered", "execution.completed", "revocation.completed"):
        assert kind in kinds


# ── the same card, answered elsewhere ─────────────────────────────────────────────────────

@pytest.mark.parametrize("hub", ["enforce", "off"], indirect=True)
def test_a_card_accepted_in_the_decision_inbox_installs_the_same_way(hub):
    driven = hub.propose()
    hub.post("/api/acquisition/signing-key")
    hub.post(f"/autonomy/tasks/{driven['task_id']}/decision", {"action": "accept"})
    assert hub.row(driven["proposal_id"])["status"] == "approved"      # the worker has not run yet
    assert hub.decide(driven["proposal_id"], approve=False, status=409)["reason"] == "install_in_progress"
    asyncio.run(hub.worker.tick(limit=5))
    assert hub.row(driven["proposal_id"])["status"] == "installed"
    assert hub.call()["result"] == [7, 9]


@pytest.mark.parametrize("where", ["inbox", "page"])
def test_a_rejected_capability_can_never_be_installed_and_its_gap_can_be_driven_again(hub, where):
    driven = hub.propose()
    pid = driven["proposal_id"]
    hub.post("/api/acquisition/signing-key")
    if where == "inbox":
        hub.post(f"/autonomy/tasks/{driven['task_id']}/decision", {"action": "reject", "reason": "not needed"})
    else:
        assert hub.decide(pid, approve=False, reason="not needed")["status"] == "rejected"
    assert hub.queue.get(driven["task_id"]).status == "rejected"
    # The gap is open again on the next look at either list.
    assert [gap["status"] for gap in hub.get("/api/acquisition/requests")["requests"]] == ["blocked"]
    assert hub.row(pid)["status"] == "rejected"
    assert hub.decide(pid, status=409)["reason"] == "already_rejected"
    artifact = hub.runtime.promotion_broker.proposals.get(pid).artifact_id
    assert hub.runtime.promotion_broker.quarantine.get_record(artifact).status == "rejected"

    again = hub.propose()                      # the same gap, open again
    assert again["request_id"] == driven["request_id"] and again["proposal_id"] != pid
    assert hub.decide(again["proposal_id"])["status"] == "installed"


def test_a_chat_can_refuse_the_card_but_is_sent_to_the_page_to_approve_and_never_sees_the_goal(hub):
    driven = hub.propose()
    ref = str(driven["task_id"])
    view = approval_contract.view(hub.orch, ref)
    assert "Acquisition page" in approval_contract.review_elsewhere(view)
    with pytest.raises(approval_contract.ContractError, match="Acquisition page"):
        asyncio.run(approval_contract.respond(hub.orch, ref, True, by="telegram",
                                              responder=approval_contract.Responder.telegram(1, 1), code="x"))
    # Neither what was asked for nor the source is on the card or in the list.
    card = json.dumps(hub.queue.get(driven["task_id"]).to_dict())
    listed = json.dumps(hub.get("/api/acquisition/proposals"))
    detail = json.dumps(hub.get(f"/api/acquisition/proposals/{driven['proposal_id']}"))
    for text in (card, listed, detail):
        assert GOAL not in text
    assert "def run(" not in card and "def run(" not in listed
    asyncio.run(approval_contract.respond(hub.orch, ref, False, by="telegram",
                                          responder=approval_contract.Responder.telegram(1, 1)))
    assert hub.row(driven["proposal_id"])["status"] == "rejected"


# ── what installs nothing ─────────────────────────────────────────────────────────────────

def _nothing_installed(hub):
    return hub.runtime.package_store.list_records() == [] and not hub.orch.tool_rpc.allows(NAME)


def test_only_a_person_who_accepts_the_exact_card_installs_it(hub):
    driven = hub.propose()
    hub.post("/api/acquisition/signing-key")
    card = hub.queue.get(driven["task_id"])

    def run(**changed):
        fields = {"id": card.id, "kind": card.kind, "payload": dict(card.payload),
                  "decided_by": "admin", "decision": "accept", **changed}
        return asyncio.run(irreversible.execute(SimpleNamespace(**fields), orch=hub.orch))

    assert run(decided_by="policy")["reason"] == "human_decision_required"
    assert run(decision="edit")["reason"] == "edit_not_supported"
    for key, value in (("package_hash", "0" * 64), ("source_sha256", "0" * 64), ("name", "other"),
                       ("version", "9.9.9"), ("receipt_hash", "")):
        assert run(payload={**card.payload, key: value})["reason"] == "payload_changed"
    assert run(payload={**card.payload, "proposal_id": "f" * 32})["reason"] == "proposal_not_found"
    assert run(payload={**card.payload, "replaces_package_hash": "a" * 64})["reason"] == "installed_package_moved"
    stale = hub.post(f"/api/acquisition/proposals/{driven['proposal_id']}/decision",
                     {"approve": True, "package_hash": "0" * 64}, 409)
    assert stale["reason"] == "proposal_changed"
    assert _nothing_installed(hub) and hub.row(driven["proposal_id"])["status"] == "pending"


def test_the_decision_routes_need_the_owner_and_answer_plainly_when_there_is_nothing_to_decide(hub):
    driven = hub.propose()
    pid = driven["proposal_id"]
    body = {"approve": True, "package_hash": hub.row(pid)["package_hash"]}
    for method, path in (("GET", "/api/acquisition/proposals"), ("GET", f"/api/acquisition/proposals/{pid}"),
                         ("POST", f"/api/acquisition/proposals/{pid}/decision"),
                         ("POST", "/api/acquisition/signing-key")):
        assert hub.client.request(method, path, json=body).status_code in (401, 403), path
    assert _nothing_installed(hub) and not hub.runtime.signing_key_ready()
    assert hub.get(f"/api/acquisition/proposals/{'e' * 32}", 404)["reason"] == "proposal_not_found"

    hub.enabled = False                         # switched off: nothing listed, nothing decided
    assert hub.get("/api/acquisition/proposals")["enabled"] is False
    refused = hub.post(f"/api/acquisition/proposals/{pid}/decision", body, 409)
    assert refused["reason"] == "acquisition_unavailable"


def test_under_the_emergency_stop_an_approval_is_kept_and_installs_after_it(hub):
    pid = hub.propose()["proposal_id"]
    hub.post("/api/acquisition/signing-key")
    hub.worker._kill_switch = hub.orch.kill_switch
    hub.halted = True
    assert hub.decide(pid)["status"] == "approved"
    assert _nothing_installed(hub) and hub.row(pid)["status"] == "approved"
    hub.halted = False
    asyncio.run(hub.worker.tick(limit=5))
    assert hub.row(pid)["status"] == "installed"


# ── interruptions ─────────────────────────────────────────────────────────────────────────

def test_an_install_cut_off_by_a_restart_is_finished_or_can_be_answered_again(hub):
    pid = hub.propose()["proposal_id"]
    hub.post("/api/acquisition/signing-key")

    class Killed(BaseException):
        pass

    broker = hub.runtime.ensure_promotion()
    broker.decide(pid, approved=True, actor="owner", permanent=True)       # decided, then the hub died
    hub.boot()
    assert hub.row(pid)["status"] == "interrupted" and hub.row(pid)["can_decide"]

    # Declining it now closes it as well: nothing was installed.
    other = hub.propose("order warehouse shipments by weight")
    broker = hub.runtime.ensure_promotion()
    broker.decide(other["proposal_id"], approved=True, actor="owner", permanent=True)
    assert hub.decide(other["proposal_id"], approve=False)["status"] == "rejected"
    assert not hub.row(other["proposal_id"])["can_decide"]
    assert hub.gap_status(other["request_id"]) == "blocked"

    def die(stage):
        if stage == "installed":
            raise Killed

    broker = hub.runtime.ensure_promotion()
    broker.failpoint = die
    with pytest.raises(Killed):                                            # stored, not yet registered
        asyncio.run(broker.promote(pid))
    hub.boot()
    assert hub.row(pid)["status"] == "installed"
    assert hub.call()["result"] == [7, 9]


def test_a_newer_version_that_fails_to_install_leaves_the_earlier_one_running(hub):
    hub.post("/api/acquisition/signing-key")
    first = hub.propose()
    assert hub.decide(first["proposal_id"])["status"] == "installed"

    hub.source["generate"] = _writes("second")
    second = hub.propose("order warehouse shipments by weight")
    assert hub.row(second["proposal_id"])["replaces"] == hub.row(first["proposal_id"])["package_hash"][:12]
    broker = hub.runtime.ensure_promotion()
    for stage in ("verified", "installed"):
        def broken(reached, at=stage):
            if reached == at:
                raise OSError("disk")

        broker.failpoint = broken
        answer = hub.decide(second["proposal_id"], status=409 if stage == "verified" else 200)
        broker.failpoint = None
        current = hub.runtime.package_store.get(NAME)
        if stage == "verified":                 # nothing stored: taken back, the first one runs
            assert answer["reason"] == "install_failed"
            assert hub.row(second["proposal_id"])["status"] == "failed"
            assert current.package_hash == hub.row(first["proposal_id"])["package_hash"]
            assert hub.gap_status(second["request_id"]) == "blocked"
            second = hub.propose("order warehouse shipments by weight")     # its gap can be driven again
        else:                                   # stored and signed: finished instead
            assert answer["status"] == "installed"
            assert current.package_hash == hub.row(second["proposal_id"])["package_hash"]
        assert hub.call()["result"] == [7, 9]


def test_a_revoked_version_is_never_what_a_rollback_brings_back(hub):
    hub.post("/api/acquisition/signing-key")
    assert hub.decide(hub.propose()["proposal_id"])["status"] == "installed"
    hub.post(f"/api/acquisition/{NAME}/revoke")
    hub.source["generate"] = _writes("second")
    assert hub.decide(hub.propose("order warehouse shipments by weight")["proposal_id"])["status"] == "installed"
    assert hub.post(f"/api/acquisition/{NAME}/rollback")["status"] == "uninstalled"
    assert hub.call()["reason"] == "tool_not_allowed"


def _broken_install(hub, goal):
    """Approve what *goal* generated; the install breaks with its stored files damaged."""
    pid = hub.propose(goal)["proposal_id"]
    broker = hub.runtime.ensure_promotion()

    def broken(stage):
        if stage == "installed":
            code = broker.packages.get(NAME).path / "main.py"
            code.chmod(0o600)
            code.write_text("damaged", encoding="utf-8")
            raise OSError("disk")

    broker.failpoint = broken
    assert hub.decide(pid, status=409)["reason"] == "install_failed"
    broker.failpoint = None


def test_a_broken_install_brings_back_what_ran_before_it_and_nothing_else(hub):
    hub.post("/api/acquisition/signing-key")
    first = hub.propose()["proposal_id"]
    assert hub.decide(first)["status"] == "installed"
    hub.source["generate"] = _writes("second")
    assert hub.decide(hub.propose("order warehouse shipments by weight")["proposal_id"])["status"] == "installed"
    hub.post(f"/api/acquisition/{NAME}/rollback")                  # the owner went back to the first

    hub.source["generate"] = _writes("third")
    _broken_install(hub, "sort the depot parcels by colour")
    assert hub.runtime.package_store.get(NAME).package_hash == hub.row(first)["package_hash"]
    assert hub.call()["result"] == [7, 9]

    hub.post(f"/api/acquisition/{NAME}/revoke")                    # and then wanted none of them
    _broken_install(hub, "count the pallets in the yard")
    assert hub.runtime.package_store.get(NAME) is None
    assert hub.call()["reason"] == "tool_not_allowed"


def test_another_process_over_the_same_data_leaves_the_installed_packages_to_the_hub(hub, monkeypatch):
    hub.post("/api/acquisition/signing-key")
    assert hub.decide(hub.propose()["proposal_id"])["status"] == "installed"
    monkeypatch.setattr("agents.core.install_identity.hub_lock_held_elsewhere", lambda: True)
    hub.boot()
    # It opens none of the hub's acquisition files, whose audit log each process keeps whole.
    assert hub.runtime.promotion_broker is None and hub.runtime.ledger is None


def test_a_started_hub_offers_what_was_installed_before_the_restart(hub, monkeypatch):
    from agents.core.config import JarvisConfig
    from agents.core.llm.hybrid_router import HybridRouter
    from agents.core.orchestrator import Orchestrator

    async def no_backend(self):
        self._backend = None
        self._local_available = self._cloud_available = self._claude_available = self._ollama_available = False

    monkeypatch.setattr(HybridRouter, "detect", no_backend)
    monkeypatch.setenv("JARVIS_LLM_WARMUP", "0")
    settings_db.put_category("acquisition", {"enabled": True})
    hub.post("/api/acquisition/signing-key")
    assert hub.decide(hub.propose()["proposal_id"])["status"] == "installed"
    started = Orchestrator(JarvisConfig())
    asyncio.run(started.load_agents())
    assert started.tool_rpc.allows(NAME)


def test_a_proposal_whose_package_left_quarantine_is_closed_and_its_gap_opens_again(hub):
    driven = hub.propose()
    broker = hub.runtime.ensure_promotion()
    broker.quarantine.purge(broker.proposals.get(driven["proposal_id"]).artifact_id)
    assert hub.row(driven["proposal_id"])["status"] == "failed"
    assert hub.gap_status(driven["request_id"]) == "blocked"
    body = {"approve": True, "package_hash": hub.row(driven["proposal_id"])["package_hash"]}
    refused = hub.post(f"/api/acquisition/proposals/{driven['proposal_id']}/decision", body, 409)
    assert refused["reason"] == "already_failed"


@pytest.mark.parametrize("card", ["expired", "never queued"])
def test_a_card_that_expired_or_was_never_queued_still_leaves_the_page_to_answer_it(hub, card):
    hub.post("/api/acquisition/signing-key")
    if card == "expired":
        hub.worker.approval_expiry = lambda: 3600
        driven = hub.propose()
        hub.queue.expire_pending_approvals(now=datetime.now(UTC) + timedelta(hours=2))
        assert hub.queue.get(driven["task_id"]).status == "expired"
        assert hub.row(driven["proposal_id"])["card"]["status"] == "expired"
        hub.worker.approval_expiry = None
    else:
        worker, hub.orch.autonomy = hub.orch.autonomy, None      # no queue when it was proposed
        driven = hub.propose()
        assert driven["task_id"] is None and driven["card_refused"] == "approval_queue_unavailable"
        hub.orch.autonomy = worker
        assert hub.row(driven["proposal_id"])["card"] is None
    assert hub.row(driven["proposal_id"])["status"] == "pending"
    answer = hub.decide(driven["proposal_id"])
    assert answer["status"] == "installed"
    assert hub.queue.get(answer["task_id"]).status == TaskStatus.DONE.value


def test_a_signing_store_that_cannot_be_read_is_never_written_over(hub):
    hub.get("/api/acquisition/status")
    store = hub.home / "acquisition" / "signing" / "keys.enc"
    store.write_bytes(b"not a key store")
    assert hub.post("/api/acquisition/signing-key", status=503)["reason"] == "signing_store_unavailable"
    assert store.read_bytes() == b"not a key store"


# ── a signing key that is lost ────────────────────────────────────────────────────────────

LOST = ["the key file is gone", "the keychain line is damaged", "another key took its place"]


def _lose_the_key(hub, how):
    """What a disk or a careless copy does to the key folder; returns the way back."""
    from agents.core.acquisition.managed_signing import ManagedSigningKeyStore

    signing = hub.home / "acquisition" / "signing"
    backup = hub.home.parent / "backup"
    shutil.copytree(signing, backup)
    if how == LOST[0]:
        (signing / "keys.enc").unlink()
    elif how == LOST[1]:
        (signing / "key-cipher.json.key").write_text("nerva-wrapped:v1:cut off", encoding="utf-8")
    else:
        shutil.rmtree(signing)
        ManagedSigningKeyStore(signing).provision(key_id="owner", version=1, key=b"n" * 32)

    def restore():
        shutil.rmtree(signing)
        shutil.copytree(backup, signing)

    return signing, restore


@pytest.mark.parametrize("how", LOST[:2])
def test_a_lost_signing_key_is_named_on_the_page_and_no_new_one_is_made_over_it(hub, how):
    hub.post("/api/acquisition/signing-key")
    assert hub.decide(hub.propose()["proposal_id"])["status"] == "installed"
    signing, restore = _lose_the_key(hub, how)
    hub.boot()
    hub.source["generate"] = _writes("second")
    waiting = hub.propose("order warehouse shipments by weight")["proposal_id"]

    listed = hub.get("/api/acquisition/proposals")
    assert listed["signing_key"] is False and str(signing) in listed["signing_key_lost"]
    for refused in (hub.post("/api/acquisition/signing-key", status=503), hub.decide(waiting, status=409)):
        assert refused["reason"] == "signing_store_unavailable"
        assert str(signing) in refused["needs"][0] and "restart the hub" in refused["needs"][0]
    # Any user of the hub may read the status: it has the reason and not the folder.
    status = hub.get("/api/acquisition/status")
    assert status["reason"] == "signing_store_unavailable" and str(signing) not in json.dumps(status)
    assert (signing / "keys.enc").exists() == (how != LOST[0])

    restore()
    hub.boot()
    assert hub.call()["result"] == [7, 9]
    assert hub.get("/api/acquisition/proposals")["signing_key_lost"] is None
    assert hub.decide(waiting)["status"] == "installed"


@pytest.mark.parametrize("how", LOST)
def test_an_interrupted_install_waits_for_the_key_that_signed_it(hub, how):
    pid = hub.propose()["proposal_id"]
    hub.post("/api/acquisition/signing-key")

    class Killed(BaseException):
        pass

    def die(stage):
        if stage == "installed":
            raise Killed

    broker = hub.runtime.ensure_promotion()
    broker.decide(pid, approved=True, actor="owner", permanent=True)
    broker.failpoint = die
    with pytest.raises(Killed):
        asyncio.run(broker.promote(pid))
    _signing, restore = _lose_the_key(hub, how)
    hub.boot()
    assert hub.row(pid)["status"] == "interrupted"
    assert hub.runtime.package_store.get(NAME) is not None and hub.call()["reason"] == "tool_not_allowed"
    if how == LOST[2]:                  # a key is there: the owner may also have the same bytes signed again
        assert hub.decide(pid, status=409)["reason"] == "installed_package_moved"      # its card is from before
        assert hub.decide(pid)["status"] == "installed" and hub.call()["result"] == [7, 9]
        return

    restore()
    hub.boot()
    assert hub.row(pid)["status"] == "installed" and hub.call()["result"] == [7, 9]


@pytest.mark.parametrize("how", LOST)
def test_a_rollback_without_the_key_deletes_neither_version(hub, how):
    hub.post("/api/acquisition/signing-key")
    for number, goal in enumerate((GOAL, "order warehouse shipments by weight")):
        hub.source["generate"] = _writes(f"version {number}")
        assert hub.decide(hub.propose(goal)["proposal_id"])["status"] == "installed"
    newer = hub.runtime.package_store.get(NAME).package_hash
    _signing, restore = _lose_the_key(hub, how)
    hub.boot()
    assert hub.post(f"/api/acquisition/{NAME}/rollback", status=409)["reason"] == "signing_store_unavailable"

    restore()
    hub.boot()
    assert hub.runtime.package_store.get(NAME).package_hash == newer
    assert hub.post(f"/api/acquisition/{NAME}/rollback")["status"] == "restored"
    assert hub.call()["result"] == [7, 9]


def test_a_rollback_to_a_version_another_key_signed_does_not_remove_the_running_one(hub):
    hub.post("/api/acquisition/signing-key")
    assert hub.decide(hub.propose()["proposal_id"])["status"] == "installed"
    _lose_the_key(hub, LOST[2])
    hub.boot()
    hub.source["generate"] = _writes("second")
    assert hub.decide(hub.propose("order warehouse shipments by weight")["proposal_id"])["status"] == "installed"
    newer = hub.runtime.package_store.get(NAME).package_hash
    refused = hub.post(f"/api/acquisition/{NAME}/rollback", status=409)
    assert refused["reason"] == "signing_store_unavailable" and "signed with another key" in refused["needs"][0]
    assert hub.runtime.package_store.get(NAME).package_hash == newer and hub.call()["result"] == [7, 9]
    assert hub.post(f"/api/acquisition/{NAME}/revoke")["status"] == "revoked"


def test_a_first_key_that_cannot_be_written_names_the_reason_and_the_folder(hub):
    hub.post("/api/acquisition/signing-key")
    signing = hub.home / "acquisition" / "signing"
    (signing / "keys.enc").unlink()
    (signing / "key-cipher.json.key").write_text("nerva-wrapped:v1:cut off", encoding="utf-8")
    hub.boot()
    refused = hub.post("/api/acquisition/signing-key", status=503)
    assert "is damaged" in refused["needs"][0] and str(signing) in refused["needs"][0]
    shutil.rmtree(signing)
    hub.boot()
    assert hub.post("/api/acquisition/signing-key") == {"status": "created"}


def test_an_answer_the_action_kernel_denies_names_the_reason_on_the_page(hub):
    hub.post("/api/acquisition/signing-key")
    hub.worker.approval_expiry = lambda: 3600
    driven = hub.propose()
    hub.queue.expire_pending_approvals(now=datetime.now(UTC) + timedelta(hours=2))
    hub.halted = True
    refused = hub.decide(driven["proposal_id"], status=409)
    assert refused["reason"] == "approval_queue_refused" and "kill-switch engaged" in refused["detail"]
    assert hub.row(driven["proposal_id"])["status"] == "pending"
