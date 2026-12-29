"""Action-auth matrix gate (ORIZONT-24 Gate K seed; mirrors test_route_auth_matrix).

Routes have a runtime registry (app.routes) that the route-auth matrix introspects;
privileged *actions* don't, so this gates a curated registry against the kinds the source
names (tests/support/task_kind_producers.py). Three parts, same shape as the route-auth suite:

  1. registry matches its snapshot (a change must be conscious);
  2. every kind in an ``Action``, a queue intake, a gated tool, an executor handler or
     ``irreversible.kinds()`` anywhere under agents/ or scripts/ is classified, or justified by name
     (a new privileged module fails CI) — acceptance criterion 5;
  3. honest mediation: KERNEL kinds actually invoke the kernel; PENDING kinds don't.
"""

import inspect
import json
from contextlib import suppress
from pathlib import Path

import pytest

from agents.core.kernel import Decision, Verdict
from agents.core.kernel.registry import (
    ACTION_REGISTRY,
    UNREGISTERED_KINDS,
    Mediation,
    classify,
    known_broker_action_kinds,
)
from tests.platform_marks import checkpoint_history_posix
from tests.support import action_kind_accounts, task_kind_producers
from tests.support.task_kind_producers import action_kind_sites, handler_kind_sites, task_kind_sites

SNAP = Path(__file__).parent / "_snapshots" / "action_auth.json"

_KERNEL_KINDS = sorted(k for k, m in ACTION_REGISTRY.items() if m is Mediation.KERNEL)


def test_action_registry_matches_snapshot():
    snap = json.loads(SNAP.read_text())
    live = {k: v.value for k, v in ACTION_REGISTRY.items()}
    new = sorted(set(live) - set(snap))
    gone = sorted(set(snap) - set(live))
    drift = sorted(k for k in live if k in snap and live[k] != snap[k])
    problems = []
    if new:
        problems.append(f"NEW kinds (classify + add to snapshot): {new}")
    if gone:
        problems.append(f"REMOVED kinds (drop from snapshot): {gone}")
    if drift:
        problems.append("DRIFT: " + ", ".join(f"{k}: {snap[k]}->{live[k]}" for k in drift))
    assert not problems, (
        "Action-auth registry changed. If intended, regenerate "
        "tests/_snapshots/action_auth.json from agents/core/kernel/registry.py.\n"
        + "\n".join(problems)
    )


def test_every_broker_kind_classified():
    """A new broker action kind that isn't in ACTION_REGISTRY fails CI — route it
    through the kernel (KERNEL) or list it as PENDING_KERNEL with a reason."""
    unclassified = sorted(k for k in known_broker_action_kinds() if k not in ACTION_REGISTRY)
    assert not unclassified, (
        "Privileged broker action kind(s) with no classification:\n" + "\n".join(unclassified)
    )


def test_every_kind_the_source_names_is_classified_or_justified():
    """A new module anywhere under agents/ or scripts/ shows up here by itself."""
    found = action_kind_accounts.findings(task_kind_sites(), action_kind_sites(), handler_kind_sites())
    assert not found, (
        "Classify each kind in ACTION_REGISTRY (agents/core/kernel/registry.py), or say in "
        "UNREGISTERED_KINDS there why it is not. Say which kinds a run-time choice can name in "
        "tests/support/action_kind_accounts.py.\n" + "\n".join(found))


def test_the_source_scan_still_sees_every_kind_the_program_declares():
    """A scan that finds less would pass the test above for the wrong reason."""
    from agents.core.autonomy import irreversible

    seen = set(action_kind_accounts.kinds_of([*task_kind_sites(), *action_kind_sites()]))
    declared = {kind for kind in known_broker_action_kinds() if not kind.endswith(".*")}
    missed = (declared | set(irreversible.kinds())) - seen
    assert missed == set()
    assert {site.where.partition("/")[0] for site in action_kind_sites()} == {"agents", "scripts"}
    for family in known_broker_action_kinds() - declared:
        assert any(kind.startswith(family[:-1]) for kind in seen), family


def test_every_justified_kind_is_still_in_the_source_and_still_refused_by_the_queue():
    sites = [*task_kind_sites(), *action_kind_sites(), *handler_kind_sites()]
    assert set(UNREGISTERED_KINDS) - set(action_kind_accounts.unclassified(sites)) == set(), (
        "gone from the source, or classified by now: take these lines out of UNREGISTERED_KINDS")
    assert [kind for kind, reason in UNREGISTERED_KINDS.items() if len(reason.split()) < 5] == []
    keys = {site.key for site in sites}
    accounts = {*action_kind_accounts.CHOSEN_AT_RUN_TIME, *action_kind_accounts.PASSED_ON}
    assert sorted(accounts - keys) == [], "run-time choices that are gone from the source"
    # A run-time choice may only name classified kinds; none of them is excused by its account.
    for choose in action_kind_accounts.CHOSEN_AT_RUN_TIME.values():
        assert [kind for kind in choose() if kind in UNREGISTERED_KINDS] == []


@pytest.fixture
def new_module(tmp_path, monkeypatch):
    """What the matrix says about a program that is this one new module."""
    folder = tmp_path / "agents" / "core"
    folder.mkdir(parents=True)
    monkeypatch.setattr(task_kind_producers, "ROOT", tmp_path)

    def findings(source):
        path = folder / "brand_new_module.py"
        path.write_text(source, encoding="utf-8")
        return action_kind_accounts.findings(
            task_kind_sites(path), action_kind_sites(path), handler_kind_sites(path))
    return findings


_ACTION = "from agents.core.kernel import Action\n"
_NEW_KIND = {
    "action": _ACTION + "def f(k):\n    k(Action(kind='brand.new'))\n",
    "action by position": _ACTION + "def f(k):\n    k(Action('brand.new', 'jarvis'))\n",
    "action under another name": (
        "def f(k):\n    from .kernel import Action as Ask\n    k(Ask(kind='brand.new'))\n"),
    "action of the kernel module": (
        "from agents.core import kernel as gate\ndef f(k):\n    k(gate.Action(kind='brand.new'))\n"),
    "action through its package": (
        "import agents.core as core\ndef f(k):\n    k(core.kernel.Action(kind='brand.new'))\n"),
    "action by its full path": (
        "import agents.core.kernel\ndef f(k):\n    k(agents.core.kernel.Action(kind='brand.new'))\n"),
    "a choice": _ACTION + "def f(k, x):\n    k(Action(kind='tool.rpc' if x else 'brand.new'))\n",
    "a local name": (
        _ACTION + "def f(k, x):\n    kind = 'tool.rpc'\n    if x:\n        kind = 'brand.new'\n"
        "    k(Action(kind=kind))\n"),
    "a joined text": _ACTION + "def f(k):\n    for x in ('new',):\n        k(Action(kind=f'brand.{x}'))\n",
    "a parameter": (
        _ACTION + "def ask(k, kind):\n    return k(Action(kind=kind))\n"
        "def f(k):\n    ask(k, 'tool.rpc')\n    ask(k, kind='brand.new')\n"),
    "a parameter, on a thread": (
        _ACTION + "import asyncio\ndef ask(k, kind):\n    return k(Action(kind=kind))\n"
        "async def f(k):\n    ask(k, 'tool.rpc')\n    await asyncio.to_thread(ask, k, 'brand.new')\n"),
    "a parameter of another object's method": (
        _ACTION + "class A:\n    def _ask(self, k, kind):\n        k(Action(kind=kind))\n"
        "    def f(self, k):\n        self._ask(k, 'tool.rpc')\n"
        "def f(k, a):\n    a._ask(k, 'brand.new')\n"),
    "a parameter's default": (
        _ACTION + "def ask(k, kind='brand.new'):\n    return k(Action(kind=kind))\ndef f(k):\n    ask(k)\n"),
    "an inner function": (
        _ACTION + "def gate(k, kind):\n    def ask():\n        return k(Action(kind=kind))\n    return ask\n"
        "def f(k):\n    gate(k, 'brand.new')()\n"),
    "enqueue": "def f(q):\n    q.enqueue('a', 'brand.new', 'T', {})\n",
    "govern_enqueue": "def f(w):\n    w.govern_enqueue(agent='a', kind='brand.new', title='T')\n",
    "submit": "async def f(w):\n    await w.submit('jarvis', 'brand.new', 'T')\n",
    "submit with a named title": "async def f(w):\n    await w.submit('jarvis', 'brand.new', title='T')\n",
    "submit by name": "async def f(w):\n    await w.submit(agent='a', kind='brand.new', title='T')\n",
    "irreversible.enqueue": (
        "from agents.core.autonomy import irreversible\ndef f(o):\n"
        "    irreversible.enqueue(o, 'brand.new', title='T', payload={}, preview={})\n"),
    "an intake under another name": (
        "def f(w):\n    put = getattr(w, 'govern_enqueue', None)\n    put('a', 'brand.new', 'T')\n"),
    "an intake imported under another name": (
        "from agents.core.autonomy.irreversible import enqueue as put\ndef f(o):\n    put(o, 'brand.new', title='T')\n"),
    "an intake bound in a condition": (
        "def f(w):\n    if put := getattr(w, 'govern_enqueue', None):\n        put('a', 'brand.new', 'T')\n"),
    "an intake handed on": (
        "class Broker:\n    def __init__(self, propose):\n        self._propose = propose\n"
        "    def f(self):\n        self._propose('a', 'brand.new', 'T')\n"
        "def wire(w):\n    return Broker(propose=w.govern_enqueue)\n"),
    "a route's intake": (
        "from agents.core.routers._component import task_intake\ndef f(o):\n"
        "    task_intake(o)('a', 'brand.new', 'T')\n"),
    "a handler": "def f(executor, run):\n    executor.register('brand.new', run)\n",
    "irreversible.register": (
        "from agents.core.autonomy import irreversible\nirreversible.register('brand.new', print)\n"),
    "irreversible under another name": (
        "from agents.core.autonomy import irreversible as cards\ncards.register('brand.new', print)\n"),
    "register imported": (
        "from agents.core.autonomy.irreversible import register\nregister('brand.new', print)\n"),
}


@pytest.mark.parametrize("source", _NEW_KIND.values(), ids=_NEW_KIND)
def test_a_new_module_with_an_unknown_kind_is_reported_by_name_and_place(new_module, source):
    (finding,) = new_module(source)
    assert finding.startswith("brand.new: named in agents/core/brand_new_module.py::"), finding


@pytest.mark.parametrize("source", [
    _ACTION + "def f(k, row):\n    k(Action(kind=row['kind']))\n",
    _ACTION + "def f(k, fields):\n    k(Action(**fields))\n",
    _ACTION + "def f(k, name):\n    k(Action(kind=f'brand.{name}'))\n",
    _ACTION + "from functools import partial\nask = partial(Action, kind='brand.new')\n",
    _ACTION + "class Ask(Action):\n    pass\n",
    _ACTION + "class A:\n    def ask(self, k, kind):\n        k(Action(kind=kind))\n",
    _ACTION + ("def ask(k, kind):\n    k(Action(kind=kind))\n"
               "def f(k, run):\n    ask(k, 'tool.rpc')\n    run(target=ask, args=(k, 'brand.new'))\n"),
    "async def f(w, card):\n    await w.submit(**card)\n",
    "def f(q, task):\n    q.enqueue('a', task.kind, 'T', {})\n",
    "def f(q, card):\n    q.enqueue(**card)\n",
    "async def f(w, kind):\n    await w.submit('jarvis', kind, 'T')\n",
    "def f(executor, names, run):\n    for name in names:\n        executor.register(name, run)\n",
], ids=range(12))
def test_a_kind_chosen_at_run_time_has_to_be_accounted_for(new_module, source):
    (finding,) = new_module(source)
    assert finding.startswith("a kind chosen at run time: agents/core/brand_new_module.py::"), finding


def test_a_kind_is_found_where_another_module_hands_the_intake_over(new_module, tmp_path):
    new_module("def wire(w, broker):\n    return broker(propose=w.govern_enqueue)\n")
    path = tmp_path / "agents" / "core" / "brand_new_broker.py"
    path.write_text("class Broker:\n    def f(self):\n        self._propose('a', 'brand.new', 'T')\n",
                    encoding="utf-8")
    both = (path, path.with_name("brand_new_module.py"))
    assert set(action_kind_accounts.unclassified(task_kind_sites(*both))) == {"brand.new"}


def test_two_functions_that_import_two_kinds_under_one_name_are_told_apart(new_module, tmp_path):
    source = "".join(f"def {name}(k):\n    from agents.core.{module} import KIND\n    k(Action(kind=KIND))\n"
                     for name, module in (("f", "node_mesh"), ("g", "identity_manifest")))
    path = tmp_path / "agents" / "core" / "learning_two.py"
    path.write_text(_ACTION + source, encoding="utf-8")
    assert {(site.where.rpartition("::")[2], *site.kinds) for site in action_kind_sites(path)} == {
        ("f", "node.dispatch"), ("g", "identity.change")}


def test_a_kind_is_found_in_another_module_that_uses_a_gate_under_another_name(new_module, tmp_path):
    """By an imported name, and by a class made from the one that has the gate."""
    folder = tmp_path / "agents" / "core"
    gate, user = folder / "learning_gate.py", folder / "learning_user.py"
    gate.write_text(_ACTION + "def ask(k, kind):\n    k(Action(kind=kind))\nclass A:\n"
                    "    def _ask(self, k, kind):\n        k(Action(kind=kind))\n"
                    "    def f(self, k):\n        ask(k, 'tool.rpc')\n        self._ask(k, 'tool.rpc')\n",
                    encoding="utf-8")
    user.write_text("from .learning_gate import A, ask as put\ndef f(k):\n    put(k, 'brand.one')\n"
                    "class B(A):\n    def g(self, k):\n        self._ask(k, 'brand.two')\n", encoding="utf-8")
    assert set(action_kind_accounts.unclassified(action_kind_sites(gate, user))) == {"brand.one", "brand.two"}


def test_a_new_module_that_names_only_classified_kinds_is_quiet(new_module):
    assert new_module(
        "from argparse import Action as Option\n" + _ACTION +
        "def f(k, q, pool, executor, run):\n    k(Action(kind='kg.write'))\n"
        "    q.enqueue('a', 'toolrpc.file_write', 'T', {})\n    pool.submit(run, 'brand.new', 'T')\n"
        "    executor.register('social', run)\n    Option('brand.new', 'x')\n") == []


def test_desktop_step_is_registered_as_kernel_mediated():
    assert ACTION_REGISTRY.get("desktop.step") is Mediation.KERNEL


class _SpyKernel:
    """Stand-in for the bound kernel.authorize — records the Action it's handed, and what
    got past it: ``effects`` is what the exerciser saw happen behind the gate."""

    def __init__(self, verdict=Verdict.GRANT):
        self.calls = []
        self.effects = []
        self._verdict = verdict

    def past(self, effect, answer=None):
        """Note *effect*, and answer as the thing it stands for (a queue: task 1)."""
        self.effects.append(effect)
        return answer

    def enqueue(self, *args, **kwargs):
        return self.past("queued", 1)

    def __call__(self, action, capability=None, budget=None):
        self.calls.append(action)
        return Decision(self._verdict, reason="spy", tier=(action.payload or {}).get("risk_tier"))


def _exercise(kind, spy, tmp_path, monkeypatch=None):
    """Drive the broker/route that owns *kind* through its real entry-point."""
    if kind == "hermes.runtime":
        from agents.core.hermes_runtime.policy import HermesGate, RuntimeDenied

        with suppress(RuntimeDenied):
            HermesGate(kernel=spy).authorize("rpc", "session.list", {}, "test-generation")
            spy.past("authorized")
    elif kind == "call.outbound":
        from agents.core.autonomy.call_broker import CallBroker

        CallBroker(enqueue=spy.enqueue, kernel=spy).request(
            to="+15551234567", message="hi", provider="twilio"
        )
    elif kind == "social.*":
        from agents.core.social import SocialBroker

        SocialBroker(enqueue=spy.enqueue, kernel=spy).request("x", "post", {"text": "hi"})
    elif kind == "writeback.*":
        from agents.core.writeback import WriteBackBroker

        wb = WriteBackBroker(enqueue=spy.enqueue, kernel=spy)
        tgt = wb.targets()[0]
        wb.request(tgt["target"], tgt["action"], dict.fromkeys(tgt["required"], "x"))
    elif kind == "node.dispatch":
        from agents.core.node_mesh import NodeMesh
        from agents.core.security.capability import CapabilityBroker, KillSwitch

        nm = NodeMesh(
            capability_broker=CapabilityBroker(),
            kill_switch=KillSwitch(tmp_path / "kill.json"),
            enqueue=spy.enqueue,
            kernel=spy,
        )
        nm.register_node("n1", ["run"])
        nm.dispatch("n1", "run")
    elif kind == "payment":
        from agents.core.payments import PaymentBroker

        pb = PaymentBroker(path=str(tmp_path / "pay.json"), kernel=spy)
        # Only an *admissible* request reaches the kernel hook (mandate hard-caps gate
        # first), so set up a mandate that permits the request.
        m = pb.create_mandate(["acme"], per_payment_cap=100, total_cap=100, currency="EUR")
        if pb.request_payment(m["id"], "acme", 10, currency="EUR")["ok"]:
            spy.past("payment waiting")
    elif kind == "plugin.egress":
        # Not broker-backed: egress is mediated in http_client via an injected hook bound
        # to kernel.authorize. Drive the real _guard funnel with the production hook
        # wrapping the spy, then restore the global hook so other tests are unaffected.
        from agents.core import http_client as hc
        from agents.core.kernel.binding import make_egress_kernel_hook

        client = hc.PluginHTTPClient(plugin_name="egress_matrix_probe")
        hc.set_egress_kernel_hook(make_egress_kernel_hook(lambda: spy))
        try:
            with suppress(hc.PluginEgressError):
                client._guard("GET", "https://example.com/x")
                spy.past("sent")
        finally:
            hc.set_egress_kernel_hook(None)
    elif kind == "mcp.mutating":
        # An MCP mutating tool routes through the kernel after the identity gate.
        # Unlike legacy brokers, it now fails closed when the kernel flag is off;
        # that refusal is expected and still proves the spy was not consulted.
        import asyncio

        from agents.core.kernel import kernel_enabled
        from agents.core.mcp.route_tools import (
            MUTATING_ROUTE_ALLOWLIST,
            MutatingKernelError,
            MutatingRouteTool,
        )

        async def _invoke(_kwargs):
            return spy.past("route called", {"ok": True})

        tool = MutatingRouteTool(
            spec=MUTATING_ROUTE_ALLOWLIST[0],
            invoke=_invoke,
            auditor=type("_Audit", (), {"log": lambda self, _event: None})(),
            identity_check=lambda _t: True,
            kernel=spy,
        )
        try:
            asyncio.run(tool.call({"text": "x"}, token="ok"))
        except MutatingKernelError:
            if kernel_enabled() and spy._verdict is not Verdict.DENY:
                raise
    elif kind == "host.control":
        # Local-model start/load/unload crosses the shared lifecycle authorizer
        # immediately before controller execution. The authorizer is fail-closed
        # when the kernel rollout flag is off, so that matrix leg never consults
        # the spy and never reaches a host effect.
        from types import SimpleNamespace

        from agents.core.llm_control import authorize_local_model_lifecycle

        orch = SimpleNamespace(
            permission_gate=SimpleNamespace(
                check_call=lambda plugin, agent: (
                    plugin == "system-control" and agent == "jarvis"
                )
            ),
            audit=SimpleNamespace(log=lambda _event: None),
        )
        refused = authorize_local_model_lifecycle(
            orch,
            "lmstudio",
            "load",
            "qwen2.5:7b",
            channel="web",
            kernel=spy,
        )
        if refused is None:
            spy.past("model loaded")
    elif kind == "tool.rpc":
        # A gated Tool-RPC call is mediated by the kernel before it can enqueue.
        import asyncio

        from agents.core.tool_rpc import ToolRPCServer

        async def _gated(_a):
            return {"ok": True}

        srv = ToolRPCServer(enqueue=spy.enqueue, kernel=spy)
        srv.register_tool("danger", _gated, gated=True)
        asyncio.run(srv.handle({"tool": "danger", "args": {}}))
    elif kind == "repo.sync":
        # Oracle external repo sync is an external-triggered host action. Use the real
        # bridge entry point, with git/test subprocess seams faked so the matrix stays
        # hermetic.
        import asyncio

        from agents.core.plugins import oracle_bridge
        from agents.core.plugins.oracle_bridge import OracleBridgePlugin

        monkeypatch.setattr(oracle_bridge, "SESSION_FILE", tmp_path / "oracle-sessions.json")
        monkeypatch.setattr(oracle_bridge, "FILE_HASH_FILE", tmp_path / "oracle-file-hashes.json")
        bridge = OracleBridgePlugin(github_token="", kernel=spy)
        bridge._git_pull = lambda: spy.past("pulled", (True, ""))
        bridge._scan_file_hashes = lambda: None
        bridge._run_tests = lambda: (1, 1, 0, "")
        asyncio.run(
            bridge._process_claude_commit(
                "c" * 40,
                "feat: external repo sync",
                author_login="claude",
                trigger_verified=True,
            )
        )
    elif kind in ("admin.kill_switch", "admin.capability_issue"):
        # HTTP routes (not brokers/hooks): drive the REAL handler with a stub Request +
        # a tmp_path-backed orch, injecting the spy by monkeypatching the production
        # binding (make_action_kernel) the helper calls — no test-only seam. Branch on the
        # EXACT kind so each handler emits its own action kind (the two share the 'admin'
        # prefix, which the matrix's prefix assertion can't otherwise distinguish).
        import asyncio

        import agents.web as web
        from agents.core.autonomy.policy import AutonomyPolicy
        from agents.core.routers import security as secmod
        from agents.core.security.capability import CapabilityBroker, KillSwitch

        class _Orch:
            kill_switch = KillSwitch(tmp_path / "kill.json")
            capabilities = CapabilityBroker()
            autonomy_policy = AutonomyPolicy()
            intent_log = None

        class _Req:
            def __init__(self, body):
                self._b, self.headers = body, {}

            async def json(self):
                return self._b

        monkeypatch.setattr(web, "orch", _Orch())
        monkeypatch.setattr("agents.core.kernel.binding.make_action_kernel", lambda orch: spy)
        assert secmod.get_orch() is not None, "stub orch not visible to the handler"
        if kind == "admin.kill_switch":
            asyncio.run(secmod.kill_switch_set(_Req({"engage": True, "scope": "global"})))
            if web.orch.kill_switch.is_halted():
                spy.past("halted")
        else:
            reply = asyncio.run(secmod.capabilities_issue(_Req({"capabilities": ["x"]})))
            if reply.status_code == 200:
                spy.past("token issued")
    elif kind == "admin.agent_roster":
        # H202: a roster change (here a restore) crosses the kernel through the same admin
        # helper before the roster is read; the stub orch has no registry, so the change
        # itself is refused afterwards (503) — the crossing is what this proves.
        import asyncio

        import agents.web as web
        from agents.core.autonomy.policy import AutonomyPolicy
        from agents.core.routers import agents_api
        from agents.core.security.capability import CapabilityBroker, KillSwitch

        class _Orch:
            kill_switch = KillSwitch(tmp_path / "kill.json")
            capabilities = CapabilityBroker()
            autonomy_policy = AutonomyPolicy()
            intent_log = None

        class _Req:
            headers: dict = {}

        monkeypatch.setattr(web, "orch", _Orch())
        monkeypatch.setattr("agents.core.kernel.binding.make_action_kernel", lambda orch: spy)
        reply = asyncio.run(agents_api.agent_restore("vega", _Req()))
        assert reply.status_code == (403 if spy.calls and spy._verdict is Verdict.DENY else 503)
        if reply.status_code != 403:
            spy.past("change attempted")
    elif kind == "admin.provider_key_pool":
        # H372: a key pool change crosses the kernel before the audit row and the store; the
        # stub orch has no audit log, so the change itself is refused afterwards (503).
        import asyncio

        import agents.web as web
        from agents.core.autonomy.policy import AutonomyPolicy
        from agents.core.routers import key_pools
        from agents.core.security.capability import CapabilityBroker, KillSwitch

        class _Orch:
            kill_switch = KillSwitch(tmp_path / "kill.json")
            capabilities = CapabilityBroker()
            autonomy_policy = AutonomyPolicy()
            intent_log = None

        class _Req:
            headers: dict = {}

        monkeypatch.setattr(web, "orch", _Orch())
        monkeypatch.setattr("agents.core.kernel.binding.make_action_kernel", lambda orch: spy)
        reply = asyncio.run(key_pools.llm_pool_logout(_Req(), "openrouter"))
        assert reply.status_code == (403 if spy.calls and spy._verdict is Verdict.DENY else 503)
        if reply.status_code != 403:
            spy.past("change attempted")
    elif kind == "admin.maintenance":
        # H190: closing the open conversations crosses the kernel before the audit row and the
        # clear; the stub orch has no audit log, so the clear is refused afterwards (503).
        import asyncio

        import agents.web as web
        from agents.core.autonomy.policy import AutonomyPolicy
        from agents.core.routers import admin
        from agents.core.security.capability import CapabilityBroker, KillSwitch

        class _Orch:
            kill_switch = KillSwitch(tmp_path / "kill.json")
            capabilities = CapabilityBroker()
            autonomy_policy = AutonomyPolicy()
            intent_log = None
            memory = None

        class _Req:
            headers: dict = {}

        monkeypatch.setattr(web, "orch", _Orch())
        monkeypatch.setattr("agents.core.kernel.binding.make_action_kernel", lambda orch: spy)
        reply = asyncio.run(admin.admin_memory_clear(_Req()))
        assert reply.status_code == (403 if spy.calls and spy._verdict is Verdict.DENY else 503)
        if reply.status_code != 403:
            spy.past("clear attempted")
    elif kind == "admin.execution_target":
        # H219: choosing where commands run crosses the kernel before the audit row and the
        # setting; the stub orch has no audit log, so the change is refused afterwards (503).
        import asyncio

        import agents.web as web
        from agents.core.autonomy.policy import AutonomyPolicy
        from agents.core.routers import environments
        from agents.core.security.capability import CapabilityBroker, KillSwitch

        class _Orch:
            kill_switch = KillSwitch(tmp_path / "kill.json")
            capabilities = CapabilityBroker()
            autonomy_policy = AutonomyPolicy()
            intent_log = None

        class _Req:
            headers: dict = {}

        monkeypatch.setattr(web, "orch", _Orch())
        monkeypatch.setattr("agents.core.kernel.binding.make_action_kernel", lambda orch: spy)
        reply = asyncio.run(environments.set_target(_Req(), environments.TargetBody(enabled=False), "local-host"))
        assert reply.status_code == (403 if spy.calls and spy._verdict is Verdict.DENY else 503)
        if reply.status_code != 403:
            spy.past("change attempted")
    elif kind == "kg.write":
        # Externally-driven KG write (HTTP route): drive the REAL kg_upsert_entity handler.
        # The stub orch must carry memory.graph so _kg() resolves (else 503 before the gate).
        import asyncio

        import agents.web as web
        from agents.core.autonomy.policy import AutonomyPolicy
        from agents.core.memory.graph import InMemoryGraph
        from agents.core.routers import memory_kg as memkg
        from agents.core.security.capability import CapabilityBroker, KillSwitch

        class _Mem:
            graph = InMemoryGraph()

        class _Orch:
            memory = _Mem()
            kill_switch = KillSwitch(tmp_path / "kill.json")
            capabilities = CapabilityBroker()
            autonomy_policy = AutonomyPolicy()
            intent_log = None

        class _Req:
            def __init__(self, body):
                self._b, self.headers = body, {}

            async def json(self):
                return self._b

        monkeypatch.setattr(web, "orch", _Orch())
        monkeypatch.setattr("agents.core.kernel.binding.make_action_kernel", lambda o: spy)
        assert memkg._kg() is not None, "stub graph not visible to the handler"
        reply = asyncio.run(memkg.kg_upsert_entity(_Req({"name": "Probe", "type": "person"})))
        if reply.status_code == 200:
            spy.past("written")
    elif kind in ("media.present", "media.restore"):
        # O29: Media Director actuation routes through the O27 facade. Drive the REAL
        # route handlers with an in-memory director + fake driver; the facade builds
        # its authorizer via the production make_action_kernel binding (spy-patched).
        # Only the media/unified-API flags are set here — the kernel flag stays
        # owned by the calling test so the kernel-off matrix leg still proves the
        # facade never touches the spy when the kernel is disabled.
        import asyncio

        import agents.web as web
        from agents.core.autonomy.policy import AutonomyPolicy
        from agents.core.media_director import (
            DeviceRegistry,
            MediaDevice,
            MediaDirector,
            MediaSession,
            SessionBoard,
        )
        from agents.core.routers import media_director as media_routes
        from agents.core.security.capability import CapabilityBroker, KillSwitch

        class _Driver:
            def play(self, device, content):
                return spy.past("playing", {"ok": True, "state": "playing"})

            def status(self, device):
                return {"ok": True, "state": "playing", "content": {}}

            def pause(self, device):
                return {"ok": True, "state": "paused"}

            def resume(self, device):
                return {"ok": True, "state": "playing"}

            def stop(self, device):
                return spy.past("stopped", {"ok": True, "state": "idle"})

        class _Orch:
            kill_switch = KillSwitch(tmp_path / "kill.json")
            capabilities = CapabilityBroker()
            autonomy_policy = AutonomyPolicy()
            intent_log = None

        registry = DeviceRegistry(path=None)
        registry.register(MediaDevice(id="tv-1", name="TV", kind="tv", room="living"))
        director = MediaDirector(
            registry=registry, sessions=SessionBoard(path=None), drivers={"tv": _Driver()}
        )
        monkeypatch.setattr(media_routes, "_director", director)
        monkeypatch.setattr(web, "orch", _Orch())
        monkeypatch.setattr("agents.core.kernel.binding.make_action_kernel", lambda o: spy)
        monkeypatch.setenv("JARVIS_MEDIA_DIRECTOR", "1")
        monkeypatch.setenv("JARVIS_UNIFIED_ACTION_API", "1")
        if kind == "media.present":
            body = media_routes.PresentBody(
                content={"type": "url", "value": "https://example.local/x"}, target="tv-1"
            )
            reply = asyncio.run(media_routes.media_present(body))
            # Past the gate, and refused only for the address: no governed browser is here.
            if json.loads(reply.body)["status"] == "completed":
                spy.past("handler ran")
        else:
            director.sessions.set(
                MediaSession(
                    device_id="tv-1",
                    content={"type": "url", "value": "https://example.local/x"},
                    mode="play",
                    privacy="household",
                    started_at=1.0,
                )
            )
            asyncio.run(media_routes.media_restore("tv-1"))
    elif kind == "channel.reply":
        # Safe Comms: a governed reply request crosses the kernel before it can
        # enqueue a draft (ChannelReplyBroker checks kernel_enabled() itself).
        from agents.core.channel_inbox import ChannelInboxStore
        from agents.core.channel_reply import ChannelReplyBroker

        inbox = ChannelInboxStore(tmp_path / "inbox.json")
        message = inbox.record_inbound("telegram", "ping", metadata={"chat_id": 42})
        broker = ChannelReplyBroker(inbox=inbox, enqueue=spy.enqueue, kernel=spy)
        result = broker.request(message["thread_id"], "pong")
        assert result["ok"] is not (bool(spy.calls) and spy._verdict is Verdict.DENY), result
    elif kind == "skill.install":
        # O32: promoting an acquired capability crosses the kernel via the SAME
        # production gate binding (make_skill_install_kernel_gate) before a
        # proposal exists; the permanent owner-approval floor stays after it.
        import asyncio
        from dataclasses import asdict

        from agents.core.acquisition.generator import (
            CapabilityContract,
            ContractCase,
            StrictLocalGenerator,
        )
        from agents.core.acquisition.promotion import (
            PromotionBroker,
            PromotionError,
            PromotionJournal,
            PromotionStore,
            make_skill_install_kernel_gate,
        )
        from agents.core.acquisition.quarantine import QuarantineStore
        from agents.core.acquisition.receipt import make_receipt
        from agents.core.acquisition.sandbox_profile import AcquisitionSandboxProfile
        from agents.core.acquisition.store import CapabilityRequestStore

        contract = CapabilityContract(
            goal="parse items",
            entrypoint="run",
            cases=(ContractCase(input={"items": [{"id": 1}]}, expected=[1]),),
        )
        requests = CapabilityRequestStore(root=tmp_path / "requests")
        request = requests.capture(contract.goal, agent_id="jarvis", reason="tool_not_allowed")
        requests.transition(request.request_id, "researching", actor="research")
        requests.transition(request.request_id, "quarantined", actor="generator")

        async def _generate(_prompt):
            return {
                "name": "matrix_item_parser",
                "entrypoint": "run",
                "code": "def run(payload):\n    return [i['id'] for i in payload.get('items', [])]\n",
                "test": (
                    "import unittest\n"
                    "from main import run\n\n"
                    "class T(unittest.TestCase):\n"
                    "    def test_items(self):\n"
                    "        self.assertEqual(run({'items': [{'id': 2}]}), [2])\n"
                ),
            }

        package = asyncio.run(
            StrictLocalGenerator(generate=_generate, route="strict-local").generate(
                request=request,
                grounded_plan={"fully_grounded": True, "source_hash": "b" * 64},
                contract=contract,
            )
        )
        profile = AcquisitionSandboxProfile(image="python:3.12-slim@sha256:" + "a" * 64)
        receipt = make_receipt(
            package=package,
            contract=contract,
            profile=profile,
            generated_test_output="ok",
            contract_output="ok",
            mutation_output="detected",
            generated_test_exit=0,
            contract_exit=0,
            mutation_exit=1,
            started_at=1.0,
            finished_at=2.0,
        )
        quarantine = QuarantineStore(root=tmp_path / "quarantine")
        quarantine.put(package)
        quarantine.transition(package.artifact_id, "verified", receipt=asdict(receipt))
        broker = PromotionBroker(
            enabled=lambda: True,
            quarantine=quarantine,
            requests=requests,
            proposals=PromotionStore(root=tmp_path / "proposals"),
            packages=None,
            journal=PromotionJournal(root=tmp_path / "journal"),
            tool_rpc=None,
            runtime=None,
            marketplace=None,
            profile=profile,
            kernel_gate=make_skill_install_kernel_gate(spy),
        )
        try:
            proposal = broker.propose(package.artifact_id, contract=contract)
        except PromotionError:
            assert spy.calls and spy._verdict is Verdict.DENY
        else:
            spy.past("proposed")
            assert proposal.status == "pending"  # the owner floor holds even on GRANT
    elif kind == "skill.generation":
        # H330: every write of a skill's bytes crosses the kernel through the SAME
        # production gate binding (make_skill_generation_kernel_gate): a generated
        # skill, the owner's promotion of it to executable, and a skill batch's write.
        # The skill.generation contract and the CDX-8 quarantine stay around it.
        from agents.core.acquisition.promotion import make_skill_generation_kernel_gate
        from agents.core.skills import loader as loader_mod
        from agents.core.skills.approval import SkillApprovalStore
        from agents.core.skills.batch import run_batch
        from agents.core.skills.references import Holders

        root = tmp_path / "skill-generation"
        root.mkdir()
        monkeypatch.setattr(loader_mod, "SKILLS_DIR", root)
        monkeypatch.setattr(loader_mod, "_user_skills_dir", lambda: root)
        skills = loader_mod.SkillLoader(approval_store=SkillApprovalStore(root / ".private" / "approvals.json"))
        skills.kernel_gate = make_skill_generation_kernel_gate(spy)
        name = skills.generate_skill(agent_id="pepper", task_description="organize the morning inbox",
                                     solution_steps=["read inbox", "label", "archive"], command_name="tidy_inbox")
        if spy.calls and spy._verdict is Verdict.DENY:
            assert name is None
            created = run_batch([{"name": "matrix-notes", "action": "create", "content": "---\nname: matrix-notes\n"
                                  "description: Use when testing\n---\n## Steps\n\nDo the thing.\n"}],
                                skills, create_root=root, write_gate=make_skill_generation_kernel_gate(spy),
                                holders=Holders())
            assert created["ok"] is False
            if list(root.rglob("SKILL.md")):
                spy.past("skill written")
            return
        spy.past("skill written")
        assert name is not None and (root / name / "PENDING_REVIEW").exists()
        assert skills.approve_generated_skill(name, skills.pending_skill_fingerprint(name)) is True
        created = run_batch([{"name": "matrix-notes", "action": "create",
                              "content": "---\nname: matrix-notes\ndescription: Use when testing\n---\n"
                                         "## Steps\n\nDo the thing.\n"}],
                            skills, create_root=root, write_gate=make_skill_generation_kernel_gate(spy),
                            holders=Holders())
        assert created["ok"] is True, created
    elif kind == "plugin.load":
        from agents.core.acquisition.managed_signing import ManagedSigningKeyStore
        from agents.core.acquisition.sandbox_profile import AcquisitionSandboxProfile
        from agents.core.llm.providers import ProviderProfile
        from agents.core.llm.providers.packages import ProviderPackageError, ProviderPackageStore

        signing = ManagedSigningKeyStore(tmp_path / "provider-signing")
        signing.provision(key_id="synthetic-matrix", version=1, key=b"x" * 32)
        source = tmp_path / "provider-source"
        source.mkdir()
        (source / "provider.json").write_text(json.dumps(
            {"schema_version": 1, "id": "matrix-provider", "aliases": []}))
        (source / "main.py").write_text("def register_provider():\n    return {}\n")
        packages = ProviderPackageStore(tmp_path / "provider-packages", signing=signing,
                                        authorizer=spy, enabled=lambda: True,
                                        owner_authorizer=lambda *_: True)
        record = packages.stage(
            source, profile=ProviderProfile(id="matrix-provider", display_name="Synthetic",
                                            backend_kind="openai-compatible",
                                            is_user_defined=True),
            hooks=("prepare_messages",), source="user", home="synthetic",
            sandbox_profile=AcquisitionSandboxProfile(image="synthetic.invalid/worker@sha256:" + "a" * 64))
        proposal = packages.propose(record.artifact_id)
        packages.decide(proposal, approved=True, actor="owner", permanent=True)
        import contextlib

        with contextlib.suppress(ProviderPackageError):
            packages.promote(proposal)
            spy.past("loaded")
    elif kind == "provider.credential":
        # Drive the real signed owner service through its credential mutation.
        from dataclasses import replace
        from types import SimpleNamespace

        from agents.core.kernel import kernel_enabled
        from agents.core.llm.providers.packages import ProviderPackageError
        from tests.test_h361_provider_install_service import owner, service

        enabled = kernel_enabled()
        monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
        svc, profile, hooks, _ = service.__wrapped__(tmp_path, monkeypatch)
        svc.kernel = lambda: lambda _action, **_kwargs: Decision(Verdict.GRANT, tier=3)
        artifact = svc.stage("addon", profile=replace(profile, auth_type="bearer"),
                             hooks=hooks, source="user", actor=owner())
        offer = svc.propose(artifact["artifact_id"], actor=owner())
        svc.decide(offer["proposal_id"], artifact_id=artifact["artifact_id"],
                   package_hash=artifact["package_hash"], approved=True,
                   permanent=True, actor=owner())
        svc.promote(offer["proposal_id"], actor=owner())
        svc.audit = SimpleNamespace(log=lambda _event: None)
        svc.kernel = lambda: lambda action, **_kwargs: spy(action)
        if not enabled:
            monkeypatch.delenv("JARVIS_ACTION_KERNEL", raising=False)
        with suppress(ProviderPackageError):
            svc.put_credential("synthetic-addon", artifact["package_hash"],
                               "synthetic-matrix-key", actor=owner())
            spy.past("key stored")
    elif kind == "provider.selection":
        # The real owner service must reach its sealed selection Action with a
        # current signed record, Vault generation, and exact model. The spy
        # observes that Action only; preparation uses a synthetic local owner.
        from dataclasses import replace
        from types import SimpleNamespace

        from agents.core import settings_db
        from agents.core.kernel import kernel_enabled
        from agents.core.llm import provider_selection
        from agents.core.llm.providers.packages import ProviderPackageError
        from tests.test_h361_provider_install_service import owner, service

        enabled = kernel_enabled()
        selection_root = tmp_path / "selection-exercise"
        selection_root.mkdir(exist_ok=True)
        monkeypatch.setattr(settings_db, "DB_PATH", selection_root / "selection-settings.db")
        monkeypatch.setattr(settings_db, "_initialized", False)
        settings_db.init_db(force=True)
        monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
        svc, profile, hooks, _ = service.__wrapped__(selection_root, monkeypatch)
        svc.audit = SimpleNamespace(log=lambda _event: None)
        svc.kernel = lambda: lambda _action, **_kwargs: Decision(Verdict.GRANT, tier=3)
        artifact = svc.stage("addon", profile=replace(
            profile, auth_type="bearer", fallback_models=("synthetic-model",)),
            hooks=hooks, source="user", actor=owner())
        offer = svc.propose(artifact["artifact_id"], actor=owner())
        svc.decide(offer["proposal_id"], artifact_id=artifact["artifact_id"],
                   package_hash=artifact["package_hash"], approved=True,
                   permanent=True, actor=owner())
        svc.promote(offer["proposal_id"], actor=owner())
        svc.put_credential("synthetic-addon", artifact["package_hash"],
                           "synthetic-matrix-key", actor=owner())
        def selected_kernel(action, *, approval_check):
            assert approval_check(action) is True
            return spy(action)

        svc.kernel = lambda: selected_kernel
        if not enabled:
            monkeypatch.delenv("JARVIS_ACTION_KERNEL", raising=False)
        with suppress(ProviderPackageError):
            svc.select_provider("synthetic-addon", artifact["package_hash"],
                                "synthetic-model",
                                expected_revision=provider_selection.current_revision(),
                                acknowledge_unknown_price=True,
                                acknowledge_data_policy=True, actor=owner())
            spy.past("selected")
    elif kind == "provider.custom_endpoint":
        # Exercise the owner service through a real sealed Action Kernel. The
        # spy observes the post-receipt decision, including a DENY, without
        # replacing the receipt and schema checks or contacting a provider.
        from types import SimpleNamespace

        from agents.core import settings_db
        from agents.core.autonomy.policy import AutonomyPolicy
        from agents.core.kernel import kernel_enabled
        from agents.core.kernel.binding import make_action_kernel
        from agents.core.llm.custom_endpoint_service import CustomEndpointService
        from agents.core.llm.custom_endpoints import read_endpoint
        from agents.core.llm.providers.packages import ProviderPackageError
        from agents.core.security.capability import KillSwitch
        from tests.test_h361_provider_install_service import owner

        enabled = kernel_enabled()
        root = tmp_path / 'custom-endpoint-matrix'
        root.mkdir(exist_ok=True)
        monkeypatch.setattr(settings_db, 'DB_PATH', root / 'settings.db')
        monkeypatch.setattr(settings_db, '_initialized', False)
        settings_db.init_db(force=True)
        orch = SimpleNamespace(autonomy=SimpleNamespace(policy=AutonomyPolicy()),
                               kill_switch=KillSwitch(root / 'kill.json'),
                               capabilities=None, intent_log=None)
        bound = make_action_kernel(orch)
        events = []

        def gate(action, *, approval_check):
            decision = bound(action, approval_check=approval_check)
            assert decision.verdict is Verdict.GRANT
            return spy(action)

        svc = CustomEndpointService(root=root / 'custom', home='matrix-owner',
                                    kernel=lambda: gate,
                                    audit=SimpleNamespace(log=lambda event: events.append(event)))
        if not enabled:
            monkeypatch.delenv('JARVIS_ACTION_KERNEL', raising=False)
        with suppress(ProviderPackageError):
            svc.create('matrix', 'Synthetic', 'http://127.0.0.1:1234/v1',
                       'model', 'none', 'local', actor=owner())
        if read_endpoint('matrix') is not None:
            spy.past("endpoint stored")
        assert (read_endpoint('matrix') is not None) == (enabled and spy._verdict is Verdict.GRANT)
        assert bool(events) == (enabled and spy._verdict is Verdict.GRANT)
    elif kind == "desktop.step":
        # The optional real host seam must cross CapabilityActionAPI immediately
        # before driver execution. The unified facade stays default-off; the outer
        # matrix test owns the Action Kernel flag for its enabled/disabled legs.
        import asyncio

        from agents.core.desktop_operator import DesktopActionExecutor, GovernedDesktop

        class _Driver:
            requires_kernel = True

            def __init__(self):
                self.calls = []

            async def perform(self, action, args):
                self.calls.append((action, args))
                return spy.past("clicked", {"ok": True})

        async def _allow(_action, _args):
            return True

        monkeypatch.setenv("JARVIS_UNIFIED_ACTION_API", "1")
        driver = _Driver()
        executor = DesktopActionExecutor(driver, authorizer=spy)
        result = asyncio.run(
            GovernedDesktop(driver=driver, action_executor=executor).run(
                [{"action": "click", "args": {"query": "OK"}}],
                approver=_allow,
            )
        )
        if spy.calls and spy._verdict is Verdict.GRANT:
            assert driver.calls == [("click", {"query": "OK"})]
            assert result["ran"][0]["status"] == "ran"
        else:
            assert driver.calls == []
            assert result["ran"][0]["status"] == "blocked"
    elif kind == "browser.step":
        # The step Kernel is reached only from the owner-accepted, mediated
        # browser_run task. Direct run_step has no approved-plan receipt.
        import asyncio
        import importlib.util
        from types import SimpleNamespace

        from agents.core import browser_runtime
        from agents.core.autonomy.executor import TaskExecutor
        from agents.core.autonomy.policy import AutonomyPolicy
        from agents.core.autonomy.queue import TaskQueue
        from agents.core.autonomy.worker import AutonomyWorker
        from agents.core.autonomy_coordinator import AutonomyCoordinator
        from agents.core.browser_kernel import physical_browser_step_allowed
        from agents.core.kernel.binding import make_action_kernel
        from agents.core.security.capability import KillSwitch
        from tests.test_task_mediation_evidence import _head_anchor, _signer

        class _BrowserDriver:
            requires_kernel = True
            profile_dir = None
            owned_browser_identity = None

            def __init__(self):
                self.calls = []
                self.closed = False

            def set_transport(self, transport):
                self.transport = transport

            def set_url_guard(self, guard):
                self.url_guard = guard

            def set_execution_guard(self, guard):
                self.execution_guard = guard

            async def navigate(self, *, url):
                assert self.execution_guard() and self.url_guard(url)[0]
                self.calls.append(("navigate", url))
                return {"url": url}

            async def click(self, **kw):
                assert self.execution_guard()
                assert physical_browser_step_allowed("click", kw)
                self.calls.append(("click", kw))
                return spy.past("clicked", {"ok": True})

            async def close(self):
                self.closed = True

        monkeypatch.setenv("JARVIS_UNIFIED_ACTION_API", "1")
        monkeypatch.setenv("JARVIS_PLAYWRIGHT_HOST", "1")
        monkeypatch.setenv("JARVIS_PLAYWRIGHT_BROWSER", "chromium")
        monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
        # Only the installed-Chrome/Playwright availability probe is synthetic.
        # Runtime readiness still checks the Kernel, enforce queue and flags.
        real_find_spec = importlib.util.find_spec
        monkeypatch.setattr(importlib.util, "find_spec", lambda name: (
            object() if name in {"playwright", "psutil"} else real_find_spec(name)))
        monkeypatch.setattr(browser_runtime, "_chrome_binary", lambda: "/synthetic/chromium")
        origin = "http://fixture.browser.test:45678"
        path = tmp_path / "browser-matrix.db"
        queue = TaskQueue(str(path), mediation_mode="enforce", mediation_signer=_signer(),
                          mediation_head_anchor=_head_anchor(path),
                          mediation_scope="global").initialize()
        driver = _BrowserDriver()
        try:
            worker = AutonomyWorker(queue, policy=AutonomyPolicy())
            orch = SimpleNamespace(
                agents={}, autonomy=worker, autonomy_queue=queue, intent_log=None,
                kill_switch=KillSwitch(tmp_path / "browser-kill.json"),
                capabilities=None, budget_ledger=None, loop_detector=None,
                permission_gate=None,
            )
            kernel = make_action_kernel(orch)
            worker.bind_mediation(kernel, _signer())
            coordinator = AutonomyCoordinator(orch)
            coordinator._wire_agent_tool_runtime(
                action_kernel=worker.kernel_gate, _browser_fixture_origin=origin)
            runtime = orch.tool_rpc._tools["browser_run"]["handler"].__self__ if (
                orch.tool_rpc.allows("browser_run")) else None
            if runtime is None:
                # With the Kernel off, browser_run is not registered, so no
                # proposal, owner card, step Kernel or driver call exists.
                assert not spy.calls and driver.calls == []
                return
            runtime.driver_factory = lambda: driver
            real_authorizer = runtime.authorizer

            def observe_step(action, **kwargs):
                if action.kind == "browser.step":
                    assert kwargs["approval_check"](action)
                    return spy(action)
                return real_authorizer(action, **kwargs)

            runtime.authorizer = observe_step
            enqueued = []
            real_enqueue = runtime.enqueue

            def enqueue(*args, **kwargs):
                task_id = real_enqueue(*args, **kwargs)
                enqueued.append(task_id)
                return task_id

            runtime.enqueue = enqueue
            executor = TaskExecutor(execution_guard=worker.execution_allowed)
            executor.register("toolrpc.browser_run", coordinator._approved_desktop_tool_rpc_execute)
            worker.executor = executor.execute

            async def approved_run():
                proposal = await orch.tool_rpc.handle({"tool": "browser_run", "args": {
                    "steps": [{"action": "navigate", "url": origin + "/"},
                              {"action": "click", "selector": "#buy"}]}})
                assert proposal["reason"] == "approval_required", proposal
                task_id = proposal["task_id"]
                task = queue.get(task_id)
                assert task.status == "blocked" and task.mediation_receipt is not None
                await worker.apply_decision(task_id, "accept", decided_by="matrix-owner")
                await worker.tick(task_id=task_id)
                return queue.get(task_id)

            task = asyncio.run(approved_run())
            assert enqueued == [task.id]  # no second owner card for a denied step
            assert driver.closed is True
            if spy.calls and spy._verdict is Verdict.GRANT:
                assert driver.calls == [("navigate", origin + "/"),
                                        ("click", {"selector": "#buy"})]
                assert task.result["status"] == "ok"
            else:
                assert not any(call[0] == "click" for call in driver.calls)
                assert task.result["status"] != "ok"
        finally:
            queue.close()
    elif kind == "permission.grant":
        # 1.1.0: widening the consent ledger is itself privileged. The ask crosses
        # the kernel before it can reach the decision inbox; the grant row is only
        # ever written later, from the owner-approved task's execution.
        from agents.core.permission_ledger import PermissionLedger, PermissionRequestError

        class _Secrets:
            def __init__(self):
                self.rows = {}

            def put(self, name, value):
                self.rows[name] = value

            def get(self, name):
                return self.rows.get(name)

            def delete(self, name):
                self.rows.pop(name, None)

        ledger = PermissionLedger(
            tmp_path / "permissions.db", enabled=True, authorizer=spy, secret_store=_Secrets()
        )
        try:
            with suppress(PermissionRequestError):
                ledger.request("site", "example.com", "once", "browser", spy.enqueue)
        finally:
            ledger.close()
    elif kind == "terminal.exec":
        # 1.1.0: a governed host shell command crosses the kernel after the hardline
        # denylist, the target policy and the contract, and before any process exists.
        import asyncio

        from agents.core.environments.execution import GovernedTargetRunner
        from agents.core.environments.targets import (
            TargetAuditChain,
            TargetRegistry,
            TerminalTarget,
        )

        class _Transport:
            roots = ()
            max_timeout = 600

            def __init__(self, root):
                self.roots = (str(root.resolve()),)
                self.runs = []

            def bound_timeout(self, timeout):
                return int(timeout or 60)

            def resolve_cwd(self, cwd):
                return tmp_path

            async def run(self, argv, *, cwd=None, timeout=None, max_output=None):
                self.runs.append(list(argv))
                return spy.past("ran", {"ok": True, "exit_code": 0, "stdout": "", "stderr": ""})

        class _Sandbox:
            def active_backend(self):
                return "docker"

        monkeypatch.setenv("JARVIS_TERMINAL_LOCAL_HOST", "1")
        registry = TargetRegistry(
            (
                TerminalTarget(
                    name="local-host",
                    backend="local",
                    enabled=True,
                    allowed_agents=frozenset({"jarvis"}),
                    capabilities=frozenset({"terminal.exec"}),
                    approval_required=frozenset({"terminal.exec"}),
                ),
            ),
            audit=TargetAuditChain(),
        )
        transport = _Transport(tmp_path)
        runner = GovernedTargetRunner(
            registry,
            _Sandbox(),
            local_transport=transport,
            authorizer=spy,
            approval_check=lambda task_id: task_id == 12,
        )
        result = asyncio.run(
            runner.run(
                target="local-host",
                agent="jarvis",
                command="git status",
                approved_task_id=12,
                cwd=str(tmp_path),
            )
        )
        if spy.calls and spy._verdict is Verdict.GRANT:
            assert transport.runs == [["git", "status"]], result
        else:
            assert transport.runs == []
    elif kind == "file.write":
        # 1.1.0: a governed file write crosses the kernel after the snapshot is taken,
        # so the rollback contract is real whatever the verdict.
        import asyncio

        from agents.core.file_tools import FileScope, FileTools, SnapshotStore

        root = tmp_path / "workspace"
        root.mkdir()
        tools = FileTools(
            FileScope([root]),
            snapshots=SnapshotStore(tmp_path / "snapshots"),
            authorizer=spy,
        )
        asyncio.run(tools.write_file({"path": str(root / "note.txt"), "content": "hi"}))
        if (root / "note.txt").exists():
            spy.past("written")
    elif kind == "model.pull":
        # 1.1.0: pulling a local model crosses the O27 facade, whose authorizer is the
        # production kernel binding. The pull itself is stubbed — the gate is the point.
        import asyncio

        from agents.core.capability_actions import CapabilityActionAPI, PerformContext
        from agents.core.capability_manifests import ACTION_CAPABILITY_MANIFESTS
        from agents.core.llm.model_setup import MODEL_PULL_CAPABILITY_ID

        monkeypatch.setenv("JARVIS_UNIFIED_ACTION_API", "1")

        async def _handle(_params, _context=None):
            return spy.past("pulled", {"ok": True, "started": False, "already_installed": True})

        api = CapabilityActionAPI(
            authorizer=spy, manifests=list(ACTION_CAPABILITY_MANIFESTS.values())
        )
        api.register(MODEL_PULL_CAPABILITY_ID, _handle)
        asyncio.run(
            api.perform(
                MODEL_PULL_CAPABILITY_ID,
                {"model": "qwen2.5:7b"},
                PerformContext(capability_name="model.pull"),
            )
        )
    elif kind == "report.export":
        # 1.1.0: writing the redacted day report to disk leaves the process, so the
        # export crosses the kernel before the file is created.
        from agents.core.day_report import DayReportExporter, build_day_report

        report = build_day_report(None, None, now=1_760_000_000.0)
        exporter = DayReportExporter(tmp_path / "reports", authorizer=spy)
        # Default-off is the pre-kernel path, not a refusal: the export still
        # writes with the flag unset (the outer test proves the spy stayed idle).
        assert exporter.export(report, "json")["ok"] is not (bool(spy.calls) and spy._verdict is Verdict.DENY)
        if any(path.is_file() for path in (tmp_path / "reports").rglob("*")):
            spy.past("exported")
    elif kind == "goal.approve":
        # E5.0: proposing a goal for approval crosses the kernel before the card
        # can reach the decision inbox. A DENY refuses the night's work outright.
        from agents.core.autonomy.goal_contract import (
            GoalContractError,
            GoalDraft,
            SuccessCheck,
            propose,
        )
        from agents.core.autonomy.work_runs import Budget

        draft = GoalDraft(
            title="Prepare the quarterly brief",
            scope_kinds=("research",),
            budget=Budget(max_steps=5),
            deadline_at=1e12,
            stop_conditions=("the source data goes stale",),
            checks=(SuccessCheck(id="brief", describe="the brief exists"),),
        )
        with suppress(GoalContractError):
            propose(draft, spy.enqueue, authorizer=spy, now=0.0)
    elif kind in {"checkpoint.restore", "checkpoint.maintenance"}:
        import asyncio

        from agents.core.checkpoint_commands import _parse
        from agents.core.checkpoint_controller import CheckpointController
        from agents.core.commands import Principal
        from agents.core.kernel import kernel_enabled
        from tests.test_h011_checkpoint_owner_pipeline import checkpoint, make_pipeline

        enabled = kernel_enabled()

        async def exercise_checkpoint():
            checkpoint_tmp = tmp_path / kind
            checkpoint_tmp.mkdir()
            async with make_pipeline(checkpoint_tmp, monkeypatch) as (orch, root, snapshots, _sid):
                if not enabled:
                    monkeypatch.delenv("JARVIS_ACTION_KERNEL", raising=False)
                orch.autonomy.bind_mediation(spy, orch.autonomy_queue._mediation_signer)
                _note, identifier = await checkpoint(root, snapshots)
                args = ("restore " + identifier + " --execute"
                        if kind == "checkpoint.restore" else "clear --execute")
                result = await CheckpointController(orch).request(
                    Principal(channel="web", admin=True), _parse(args, rollback=False))
                assert result["status"] == (
                    "queued" if enabled and spy._verdict is not Verdict.DENY else
                    "refused" if enabled else "unavailable")

        asyncio.run(exercise_checkpoint())
    elif kind == "kanban.worker":
        import asyncio

        from agents.core.kernel import kernel_enabled
        from tests.test_hermes_kanban_dispatcher import OWNER, create, fixture_runtime

        enabled = kernel_enabled()
        controller, orch, _, _, _ = fixture_runtime(tmp_path, monkeypatch)
        if not enabled:
            monkeypatch.delenv("JARVIS_ACTION_KERNEL", raising=False)
        orch.autonomy.bind_mediation(spy, orch.autonomy_queue._mediation_signer)
        try:
            create(controller)
            result = asyncio.run(controller.request(OWNER))
            assert bool(result["queued"]) == (enabled and spy._verdict is not Verdict.DENY)
        finally:
            orch.autonomy_queue.close()
    elif kind in {
        "research",
        "search",
        "monitor",
        "scan",
        "lookup",
        "check",
        "summarize",
        "analyze",
        "review",
        "draft",
        "plan",
        "prepare",
        "note",
        "reminder",
        "memory_write",
        "prompt_optimization",
        "agent_promotion",
        "calendar_event",
        "restart_service",
        "email_send",
        "message",
        "channel_send",
        "skill_install",
        "monitor.alert",
        "monitor.recovery",
        "monitor.log_spike",
        "monitor.log_trend",
        "monitor.log_daily",
        "tech_scout.finding",
        "ambient.decision",
        "ambient.action",
        "create_task",
        "media.image",
        "media.thumbnail",
        "media.video",
        "roompeer.invite",
        "roompeer.confirm",
        "roompeer.call",
        "a2a.task",
    }:
        # A governed autonomy task proposal crosses the injected kernel
        # before it can reach the queue. The task is never dispatched here, so
        # no external backend or network access is needed for the matrix.
        import asyncio
        from types import SimpleNamespace

        from agents.core.autonomy.queue import KernelRefused, TaskQueue
        from agents.core.autonomy.worker import AutonomyWorker
        from agents.core.kernel.binding import MediationKernelBridge

        queue = TaskQueue(str(tmp_path / f"{kind}-matrix.db")).initialize()
        try:
            worker = AutonomyWorker(
                queue,
                policy=SimpleNamespace(decide=lambda _action: SimpleNamespace(
                    outcome="ask", tier=0, reason="governed ordinary task"
                )),
                kernel=MediationKernelBridge(spy),
            )
            with suppress(KernelRefused):
                asyncio.run(worker.submit(
                    "jarvis", kind, f"Governed {kind} probe",
                    {"query": "local probe"}, attention_mode="none",
                ))
            # The other door to the same queue: brokers, routes and tools come through here.
            with suppress(KernelRefused):
                worker.govern_enqueue("friday", kind, f"Governed {kind} probe",
                                      {"query": "local probe"}, attention_mode="none")
        finally:
            queue.close()
    elif kind in {
        "backup.restore",
        "extensions.install",
        "extensions.source_add",
        "files.delete",
        "files.move",
        "files.rename",
        "files.trash",
        "hooks.define",
        "hub.update_channel",
        "hub.update_rollback",
        "hub.update_trust",
        "lsp.install",
        "session.purge",
        "settings.retention",
        "skills.publish",
        "skills.publish_target",
        "skills.tap_add",
        "system.uninstall",
        "ui_plugins.install",
        "git.action",
    }:
        # Every request of these goes through ``irreversible.enqueue`` (their routes are
        # driven in test_mediate_owner_approval_kinds); the kernel sees it before the queue.
        from types import SimpleNamespace

        from agents.core.autonomy import irreversible
        from agents.core.autonomy.queue import TaskQueue
        from agents.core.autonomy.worker import AutonomyWorker
        from agents.core.kernel.binding import MediationKernelBridge

        queue = TaskQueue(str(tmp_path / f"{kind}-matrix.db")).initialize()
        try:
            worker = AutonomyWorker(queue, kernel=MediationKernelBridge(spy))
            queued = irreversible.enqueue(SimpleNamespace(autonomy=worker), kind, title="Card",
                                          payload={"operation": kind}, preview={"action": "Card"})
            if spy.calls and spy._verdict is Verdict.DENY:
                assert queued["refused"] == "approval_queue_refused" and "Action Kernel" in queued["detail"]
            else:
                assert queue.get(queued["pending"]).status == "blocked"
        finally:
            queue.close()
    elif kind == "memory.forget":
        import asyncio
        from types import SimpleNamespace

        from agents.core.kernel import binding
        from agents.core.memory import removal
        from agents.core.memory.decay import DecayMemory

        monkeypatch.setattr(binding, "make_action_kernel", lambda orch: spy)
        orch = SimpleNamespace(decay=DecayMemory(path=None))
        orch.decay.add("review")
        _, plan = asyncio.run(removal.request(orch, "review", None))
        code, _ = asyncio.run(removal.request(orch, "review", plan["review"]))
        assert code in (403, 503)  # Denied or no approval queue. Neither may remove anything.
        if code != 403:
            spy.past("asked for approval")
        assert orch.decay.ranking()
    elif kind == "settings.voice_command":
        import asyncio

        from agents.core.kernel import kernel_enabled
        from agents.core.voice import command_settings
        from tests.test_h517_voice_kernel import make_rig

        enabled = kernel_enabled()
        rig = make_rig(tmp_path, monkeypatch, mode="off", kernel=spy)
        if not enabled:
            monkeypatch.delenv("JARVIS_ACTION_KERNEL", raising=False)
        try:
            code, _ = asyncio.run(command_settings.request(rig.orch, "tts", rig.argv))
            assert code == (503 if enabled and spy._verdict is Verdict.DENY else 202)
        finally:
            rig.q.close()
    elif kind == "hub.restart":
        import asyncio
        from types import SimpleNamespace

        from agents.core import hub_restart_apply
        from agents.core.command_source import bind_source
        from agents.core.kernel import kernel_enabled
        from agents.core.kernel.binding import MediationKernelBridge
        from tests.test_h084_restart_authority import _source
        from tests.test_h084_update_kernel import _rig

        enabled = kernel_enabled()
        rig = _rig(tmp_path, monkeypatch)
        rig.worker._mediation_kernel = MediationKernelBridge(spy)
        rig.orch.sender_pairing = SimpleNamespace(is_allowed=lambda *_: True)
        if not enabled:
            monkeypatch.delenv("JARVIS_ACTION_KERNEL", raising=False)
        monkeypatch.setattr(hub_restart_apply.backup, "boot_restore_due", lambda: False)
        monkeypatch.setattr(hub_restart_apply.backup, "restore_in_progress", lambda: False)
        monkeypatch.setattr(hub_restart_apply.hub_update_apply, "current", lambda: None)

        async def original_command():
            source, principal = _source(rig)
            with bind_source(source):
                return await hub_restart_apply.request_restart(
                    rig.orch, principal=principal, source=source)

        try:
            result = asyncio.run(original_command())
            assert ("pending" in result) == (enabled and spy._verdict is Verdict.GRANT)
        finally:
            rig.queue.close()
    elif kind == "hub.update":
        from agents.core import hub_update_apply
        from agents.core.kernel import kernel_enabled
        from tests.test_h084_update_command import _admissible_plan
        from tests.test_h517_voice_kernel import make_rig

        enabled = kernel_enabled()
        rig = make_rig(tmp_path, monkeypatch, mode="off", kernel=spy)
        if not enabled:
            monkeypatch.delenv("JARVIS_ACTION_KERNEL", raising=False)
        monkeypatch.setattr(hub_update_apply, "state_dir", lambda: tmp_path / "update")
        monkeypatch.setattr(hub_update_apply, "plan", lambda *_a, **_kw: _admissible_plan())
        monkeypatch.setattr(hub_update_apply, "_audit", lambda *_a, **_kw: None)
        try:
            with suppress(hub_update_apply.UpdateRefused):
                hub_update_apply.request_apply(rig.orch)
        finally:
            rig.q.close()
    elif kind == "hook.exec":
        # G17: every run of an owner-approved hook asks the kernel before a process exists.
        import asyncio
        from types import SimpleNamespace

        from agents.core.hooks import runner, store
        from tests.support.trusted_python import NO_TRUSTED_PYTHON, trusted_dir, trusted_python

        # The program must pass the hook validator: CI's tool-cache Python sits under a
        # world-writable directory and is (rightly) refused, so use an interpreter the
        # validator accepts, else the system shell (the transport below never spawns it).
        python = trusted_python()
        folder = trusted_dir(tmp_path / "hook-scripts")
        if python is not None:
            argv0, script = python, folder / "hook.py"
            script.write_text("import sys; sys.stdin.read()\n", encoding="utf-8")
        elif not store.inspect_argv(["/bin/sh"])[0][0].startswith("argv[0]:"):
            argv0, script = "/bin/sh", folder / "hook.sh"
            script.write_text("cat >/dev/null\n", encoding="utf-8")
        else:
            pytest.skip(NO_TRUSTED_PYTHON)
        script.chmod(0o644)
        monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "hooks-home"))
        tasks = []
        accepted = {}
        autonomy = SimpleNamespace(govern_enqueue=lambda **kw: tasks.append(kw) or len(tasks),
                                   queue=SimpleNamespace(get=accepted.get))
        orch = SimpleNamespace(autonomy=autonomy, intent_log=None, kill_switch=None)
        hook = store.request_define(orch, event="tool.before", argv=[argv0, str(script)])
        task = SimpleNamespace(id=hook["pending"], kind="hooks.define", decision="accept", decided_by="owner",
                               status="done", payload=dict(tasks[-1]["payload"]))
        assert asyncio.run(store.apply_approved(task, orch))["status"] == "ok"
        accepted[task.id] = task
        ran = []

        class _Transport:
            async def run(self, argv, **_kw):
                ran.append(spy.past("hook ran", argv))
                return {"ok": True, "exit_code": 0, "stdout": "", "stderr": ""}

        monkeypatch.setattr(runner, "admin_credential_configured", lambda: True)
        monkeypatch.setattr(runner, "kernel_for", lambda _orch: (lambda action, **_kw: spy(action)))
        monkeypatch.setattr(runner, "transport_for", lambda _timeout: _Transport())
        asyncio.run(runner.before_tool("terminal_run", {"command": "ls"}, orch=orch))
        if spy.calls and spy._verdict is not Verdict.GRANT:
            assert not ran
    elif kind in {"session.loop_tick", "session.board_wake", "room.discussion_turn"}:
        # H460/H578, H472, H656: every turn Nerva starts in a conversation by itself asks the kernel first.
        from types import SimpleNamespace

        from agents.core.session_loops import tick_decision

        state = SimpleNamespace(created_at=0.0, max_ticks=0, ticks_fired=0)
        if tick_decision(SimpleNamespace(), "matrix-session", state, kernel=spy, kind=kind)[0]:
            spy.past("turn started")
    elif kind == "a2a.outbound":
        import asyncio

        # G14: an approved a2a_call asks the kernel before anything leaves (a fake peer
        # at the transport; no DNS, no network).
        import httpx

        from agents.core.a2a import A2ARegistry
        from agents.core.a2a_outbound import A2AOutbound
        from agents.core.http_client import PluginHTTPClient
        from agents.core.resilience import CircuitBreaker

        reg = A2ARegistry(path=str(tmp_path / "a2a.json"))
        reg.add_peer("peer")
        reg.set_outbound("peer", "https://peer.example")
        client = PluginHTTPClient(
            "a2a", circuit_breaker=CircuitBreaker(key="a2a-matrix"),
            resolver=lambda host, *, mode: (["93.184.216.34"], None),
            transport_factory=lambda _t: httpx.MockTransport(
                lambda _r: spy.past("sent", httpx.Response(404))))
        asyncio.run(A2AOutbound(lambda: reg, kernel=lambda: spy, client=lambda: client,
                                home=tmp_path / "a2a-home").run(
            "a2a_call", {"agent": "peer", "message": "hi"}))
    else:  # pragma: no cover - a new KERNEL kind needs an exerciser added here
        raise AssertionError(f"no exerciser for kernel-classified kind {kind!r}")


#: These two kinds exercise the file checkpoint history, which is POSIX-only by design.
_HISTORY_KINDS = ("checkpoint.maintenance", "checkpoint.restore")


_POSIX_MARKED_KINDS = [
    pytest.param(kind, marks=checkpoint_history_posix) if kind in _HISTORY_KINDS else kind
    for kind in _KERNEL_KINDS]


def _note_stored_tasks(watched, spy, monkeypatch):
    """Note each task of the *watched* kind that any queue of this process stores. A denied task has to
    leave no row at all: the store cannot tell a denied row from one that waits."""
    from agents.core.autonomy.queue import TaskQueue

    def noting(real):
        def store(queue, agent, kind, *args, **kwargs):
            task_id = real(queue, agent, kind, *args, **kwargs)
            return spy.past(f"task {kind}", task_id) if kind == watched else task_id
        return store

    for name in ("enqueue", "enqueue_mediated"):
        monkeypatch.setattr(TaskQueue, name, noting(getattr(TaskQueue, name)))


@pytest.mark.parametrize("kind", _POSIX_MARKED_KINDS)
def test_kernel_kinds_actually_invoke_kernel(kind, monkeypatch, tmp_path):
    """Ground truth: a kind declared KERNEL must really route through the facade —
    a snapshot can't claim 'kernel' while the broker bypasses it."""
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    spy = _SpyKernel()
    _note_stored_tasks(kind, spy, monkeypatch)
    _exercise(kind, spy, tmp_path, monkeypatch)
    assert spy.calls, f"{kind} is classified KERNEL but request() did not invoke the kernel"
    if kind.endswith(".*"):
        assert spy.calls[-1].kind.startswith(kind[:-1])
    elif kind in {"provider.credential", "provider.selection"}:
        # The service rechecks the signed record through plugin.load after
        # credential authorization and before writing the envelope.
        assert any(action.kind == kind for action in spy.calls)
    else:
        assert spy.calls[-1].kind == kind
    # What the next test looks for is there when the kernel allows it.
    assert spy.effects, f"{kind}: the exerciser saw nothing happen behind a kernel that grants"


@pytest.mark.parametrize("kind", _POSIX_MARKED_KINDS)
def test_a_denial_stops_every_kernel_kind_and_leaves_no_task_that_can_run(kind, monkeypatch, tmp_path):
    """The kernel on, task mediation off (the setting of the dogfood weeks): what the kernel
    denies has no effect and no row in the queue, which a policy or the owner could let run."""
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    monkeypatch.delenv("JARVIS_TASK_MEDIATION", raising=False)
    spy = _SpyKernel(Verdict.DENY)
    _note_stored_tasks(kind, spy, monkeypatch)
    _exercise(kind, spy, tmp_path, monkeypatch)
    assert spy.calls, f"{kind}: nobody asked the kernel"
    assert spy.effects == [], f"{kind}: denied, and still {spy.effects}"


@checkpoint_history_posix
def test_kernel_off_does_not_invoke_kernel(monkeypatch, tmp_path):
    """Default-off: with the flag unset, no broker touches the kernel."""
    monkeypatch.delenv("JARVIS_ACTION_KERNEL", raising=False)
    for kind in _KERNEL_KINDS:
        spy = _SpyKernel()
        _exercise(kind, spy, tmp_path, monkeypatch)
        assert not spy.calls, f"{kind} invoked the kernel with the flag OFF"


def test_browser_step_kernel_denial_after_owner_plan_never_actuates_or_adds_card(
        monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "1")
    spy = _SpyKernel(Verdict.DENY)
    _exercise("browser.step", spy, tmp_path, monkeypatch)
    assert len(spy.calls) == 1 and spy.calls[0].kind == "browser.step"


def test_custom_endpoint_kernel_denial_leaves_no_catalog_or_audit(monkeypatch, tmp_path):
    monkeypatch.setenv('JARVIS_ACTION_KERNEL', '1')
    spy = _SpyKernel(Verdict.DENY)
    _exercise('provider.custom_endpoint', spy, tmp_path, monkeypatch)
    assert len(spy.calls) == 1
    assert spy.calls[0].kind == 'provider.custom_endpoint'


def test_broker_kernel_wiring_matches_classification():
    """Honest mapping (ground truth) for the broker-backed kinds that aren't covered by
    the parametrized invoke test's exercisers: a KERNEL classification means the broker
    really accepts a `kernel` hook; a PENDING one means it genuinely doesn't yet — so the
    snapshot can never claim more (or less) migration than the code carries."""
    from agents.core.payments import PaymentBroker

    # kind → broker class (extend as more broker-backed kinds migrate).
    brokers = {"payment": PaymentBroker}
    for kind, cls in brokers.items():
        has_hook = "kernel" in inspect.signature(cls.__init__).parameters
        med = classify(kind)
        if med is Mediation.KERNEL:
            assert has_hook, f"{kind} is classified KERNEL but {cls.__name__} has no kernel hook"
        elif med is Mediation.PENDING_KERNEL:
            assert not has_hook, f"{kind} is PENDING_KERNEL but {cls.__name__} is already wired"
