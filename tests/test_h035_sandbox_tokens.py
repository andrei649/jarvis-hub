"""H035: a sandboxed script gets a token of its own, and only the hub turns it into the key.

The scripts here are real processes on this machine run through the real ``execute_code``
tool, mailbox and session kernel; the service is a real HTTP server on loopback. What no
test here shows is a container: the sandbox only claims isolation (``test_code_tools``).
"""

from __future__ import annotations

import asyncio
import json
import re
import time

import pytest
from fastapi.testclient import TestClient

import agents.web as web
from agents.core import settings_db
from agents.core.code_env import CodeEnvRegistry
from agents.core.kernel import Decision, Verdict
from agents.core.observability.egress_monitor import EGRESS_MONITOR
from agents.core.security.credential_boundary import PLUGIN, SETTING, parse_binding, setting_problem
from tests._credential_boundary_kit import NAME, REAL, boundary, hub, service
from tests.test_code_tools import GUEST, _run, _session_tool, _tool

TOKEN = re.compile(r"nvsbx_[0-9a-f]{32}")


@pytest.fixture
def weather():
    with service() as running:
        yield running


def _bound(weather, *options):
    return [" ".join((NAME, weather.url, "header=X-API-Key", *options))]


def _granted(_action):
    """Running code with the owner's context is a kernel decision of its own (H595)."""
    return Decision(Verdict.GRANT)


_granted.revalidate = _granted


def _oneshot(tmp_path, gate, *, names=(), source=None, **kwargs):
    server, tool = _tool(tmp_path, **kwargs)
    tool._authorizer = _granted
    tool._sandbox()._allow_host_context_for_tests = True
    return server, _with(tool, gate, names, source)


def _with(tool, gate, names=(), source=None):
    tool._credential_boundary = gate
    registry = CodeEnvRegistry()
    if names:
        invocation = tool._invocation()
        registry.declare(agent=invocation.agent, principal=invocation.principal,
                         session_id=invocation.session_id, skill_id="synthetic", names=list(names))
    tool._environment_registry = registry
    tool._environment_source = {NAME: REAL} if source is None else source
    return tool


def _rows(host="127.0.0.1"):
    return [row for row in EGRESS_MONITOR.snapshot(plugin=PLUGIN, limit=50)["recent"] if row["host"] == host]


ASK = f"""
import json, os, urllib.request, urllib.error
def ask(url, headers=None, data=None, method=None):
    try:
        with urllib.request.urlopen(urllib.request.Request(
                url, headers=headers or {{}}, data=data, method=method)) as answer:
            return answer.status, answer.read().decode(), dict(answer.headers)
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode(), dict(error.headers)
    except urllib.error.URLError as error:
        return 0, str(error.reason), {{}}
token = os.environ.get({NAME!r}, "")
"""


@pytest.mark.asyncio
async def test_a_script_uses_a_key_it_never_holds(tmp_path, weather):
    weather.echo = True
    _, tool = _oneshot(tmp_path, boundary(_bound(weather)))
    result = await _run(tool, ASK + f"print(token)\nprint(ask({weather.url + '/now'!r}, {{'X-API-Key': token}}))")
    assert result["ok"], result
    assert TOKEN.match(result["stdout"]) and "200" in result["stdout"]
    # The service was asked with the real key, and echoed it: the script still never saw it.
    assert weather.requests[0]["headers"]["x-api-key"] == REAL
    assert REAL not in json.dumps(result) and "Set-Cookie" not in result["stdout"]
    assert result["credentials"]["tokens"][0]["name"] == NAME
    row = _rows()[0]
    assert row["allowed"] and row["method"] == "GET"


@pytest.mark.asyncio
async def test_a_declared_key_without_a_binding_is_withheld_and_named(tmp_path):
    """The behaviour this replaces: the declared key itself was in the script's environment."""
    for gate in (None, boundary([])):
        _, tool = _oneshot(tmp_path, gate, names=[NAME, "MODEL_NOTE"], source={NAME: REAL, "MODEL_NOTE": "plain"})
        result = await _run(tool, f"import os\nprint(os.environ.get({NAME!r}), os.environ.get('MODEL_NOTE'))")
        assert result["stdout"].strip() == "None plain"
        assert result["credentials"]["withheld"] == [NAME]


@pytest.mark.asyncio
async def test_a_token_is_worth_nothing_to_another_run(tmp_path, weather):
    gate = boundary(_bound(weather))
    _, tool = _oneshot(tmp_path, gate)
    stolen = TOKEN.search((await _run(tool, ASK + "print(token)"))["stdout"]).group()
    result = await _run(tool, ASK + f"print(token != {stolen!r}, ask({weather.url!r}, {{'X-API-Key': {stolen!r}}}))")
    assert "True" in result["stdout"] and "token_not_live" in result["stdout"]
    assert weather.requests == [] and not _rows()[0]["allowed"]


@pytest.mark.asyncio
async def test_a_session_cell_gets_new_tokens_and_the_old_ones_are_dead(tmp_path, weather):
    _, tool = _session_tool(tmp_path)
    _with(tool, boundary(_bound(weather)))
    tool._sandbox()._allow_host_context_for_tests = True
    try:
        first = await _run(tool, ASK + f"old = token\nprint(ask({weather.url!r}, {{'X-API-Key': token}})[0])")
        second = await _run(tool, ASK + f"print(old != token)\nprint(ask({weather.url!r}, {{'X-API-Key': old}}))\n"
                                        f"print(ask({weather.url!r}, {{'X-API-Key': token}})[0])")
        assert first["stdout"].strip() == "200", first
        assert second["continuity"] == "continued"
        lines = second["stdout"].split("\n")
        assert lines[0] == "True" and "token_not_live" in lines[1] and lines[2] == "200"
        assert len(weather.requests) == 2
        assert REAL not in json.dumps([first, second])
    finally:
        await tool._kernels.shutdown()


@pytest.mark.asyncio
async def test_the_key_goes_only_to_the_place_it_belongs_to(tmp_path, weather):
    with service() as other:
        _, tool = _oneshot(tmp_path, boundary(_bound(weather)))
        result = await _run(tool, ASK + f"print(ask({other.url!r}, {{'X-API-Key': token}}))")
        assert "host_not_bound" in result["stdout"]
        # A redirect is handed back, not followed: the next hop is a new request, refused too.
        weather.redirect_to = other.url + "/collect"
        result = await _run(tool, ASK + f"print(ask({weather.url!r}, {{'X-API-Key': token}}))")
        assert "host_not_bound" in result["stdout"]
        assert other.requests == [] and len(weather.requests) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(("call", "reason"), [
    ("ask(URL + '/?key=' + token)", "token_misplaced"),
    ("ask(URL, {'X-Other': token})", "token_misplaced"),
    ("ask(URL, {'X-API-Key': token, 'X-Other': token})", "token_misplaced"),
    ("ask(URL, {'X-API-Key': 'prefix ' + token})", "token_misplaced"),
    ("ask(URL)", "token_required"),
    ("ask(URL, {'X-API-Key': token}, method='DELETE')", "method_not_bound"),
    ("ask(URL, {'X-API-Key': token, 'X-HTTP-Method-Override': 'DELETE'})", "header_refused"),
    ("ask('http://example.com/', {'X-API-Key': token})", "cleartext_refused"),
    ("ask(URL.replace('://', '://user:pw@'), {'X-API-Key': token})", "raw_credential_refused"),
    ("jarvis_http_request('GET', 'file:///etc/passwd', {'X-API-Key': token})", "invalid_url"),
    ("jarvis_http_request('GET', URL, {'X-API-Key': token + chr(13) + chr(10) + 'X-A: b'})", "invalid_request"),
    ("jarvis_http_request('TRACE', URL, {'X-API-Key': token})", "invalid_request"),
    ("jarvis_http_request('GET', URL, {'X-API-Key': token}, b'x' * 600000)", "request_too_large"),
    ("jarvis_tool_call('credential_http_request', {})", "invalid_request"),
])
async def test_a_request_that_is_not_the_agreed_one_is_refused(tmp_path, weather, call, reason):
    _, tool = _oneshot(tmp_path, boundary(_bound(weather)))
    result = await _run(tool, ASK + f"URL = {weather.url!r}\nprint({call})")
    assert reason in result["stdout"], result
    assert weather.requests == []


@pytest.mark.asyncio
async def test_basic_and_bearer_forms_carry_the_key_in_the_same_place(tmp_path, weather):
    _, tool = _oneshot(tmp_path, boundary([f"{NAME} {weather.url}"]))
    result = await _run(tool, ASK + f"""
import base64
pair = base64.b64encode(('me:' + token).encode()).decode()
print(ask({weather.url!r}, {{'Authorization': 'Bearer ' + token}})[0])
print(ask({weather.url!r}, {{'Authorization': 'Basic ' + pair}})[0])
""")
    assert result["stdout"].split() == ["200", "200"], result
    import base64

    assert weather.requests[0]["headers"]["authorization"] == f"Bearer {REAL}"
    assert weather.requests[1]["headers"]["authorization"] == (
        "Basic " + base64.b64encode(f"me:{REAL}".encode()).decode())


@pytest.mark.asyncio
async def test_an_encoded_echo_of_the_key_is_taken_out_too(weather):
    """A service that answers with the whole Basic header it was sent."""
    import base64

    gate = boundary([f"{NAME} {weather.url}"])
    weather.echo = True
    lease = gate.lease(agent="jarvis", names=[NAME])
    pair = base64.b64encode(f"me:{lease.env[NAME]}".encode()).decode()
    answer = await lease.request({"url": weather.url, "headers": {"Authorization": f"Basic {pair}"}})
    body = base64.b64decode(answer["body_b64"]).decode()
    assert answer["status"] == 200 and "you_sent" in body
    assert REAL not in body and base64.b64encode(f"me:{REAL}".encode()).decode() not in body


@pytest.mark.asyncio
async def test_a_changing_request_is_refused_once_the_run_has_read_outside_text(tmp_path, weather):
    _, tool = _oneshot(tmp_path, boundary(_bound(weather, "methods=GET+POST")))
    result = await _run(tool, ASK + f"""
print(ask({weather.url!r}, {{'X-API-Key': token}}, data=b'one')[0])
print(ask({weather.url!r}, {{'X-API-Key': token}}, data=b'two'))
print(ask({weather.url!r}, {{'X-API-Key': token}})[0])
""")
    lines = result["stdout"].strip().split("\n")
    assert lines[0] == "200" and "untrusted_write_refused" in lines[1] and lines[2] == "200", result
    assert [row["method"] for row in weather.requests] == ["POST", "GET"]


@pytest.mark.asyncio
async def test_a_lease_ends_with_time_with_the_run_and_with_the_binding(weather):
    clock = [time.time()]
    bindings = _bound(weather)
    gate = boundary(bindings, clock=lambda: clock[0])
    lease = gate.lease(agent="jarvis", names=[NAME], expires_at=clock[0] + 60)
    ask = {"url": weather.url, "headers": {"X-API-Key": lease.env[NAME]}}
    assert (await lease.request(ask))["ok"]
    saved = bindings[:]
    bindings[:] = []
    assert (await lease.request(ask))["reason"] == "binding_changed"
    bindings[:] = saved
    clock[0] += 61
    assert (await lease.request(ask))["reason"] == "token_not_live"
    clock[0] -= 61
    lease.close()
    assert (await lease.request(ask))["reason"] == "token_not_live"
    assert len(weather.requests) == 1


@pytest.mark.asyncio
async def test_a_rotated_key_is_used_and_a_removed_one_ends_the_exchange(weather):
    values = {NAME: "older-service-value-11111"}
    lease = boundary(_bound(weather), values=values).lease(agent="jarvis", names=[NAME])
    ask = {"url": weather.url, "headers": {"X-API-Key": lease.env[NAME]}}
    assert (await lease.request(ask))["status"] == 401
    values[NAME] = REAL
    assert (await lease.request(ask))["status"] == 200
    values.clear()
    assert (await lease.request(ask))["reason"] == "credential_unavailable"


@pytest.mark.asyncio
async def test_a_kernel_that_asks_the_owner_first_sends_nothing(weather):
    """Only the hold for outside text lets a read through, never the policy's own question."""
    answers = {"verdict": Verdict.QUEUE, "reason": "ask first"}
    gate = boundary(_bound(weather))
    gate._authorizer = lambda: lambda _action: Decision(answers["verdict"], reason=answers["reason"])
    lease = gate.lease(agent="jarvis", names=[NAME])
    ask = {"url": weather.url, "headers": {"X-API-Key": lease.env[NAME]}}
    assert (await lease.request(ask))["reason"] == "egress_denied"
    answers.update(verdict=Verdict.DENY, reason="tainted-source escalation (x)")
    assert (await lease.request(ask))["reason"] == "egress_denied"
    assert weather.requests == []


@pytest.mark.asyncio
async def test_no_kernel_a_refusing_kernel_and_a_stopped_hub_send_nothing(weather):
    from types import SimpleNamespace

    stopped = hub(kill_switch=SimpleNamespace(allows=lambda *a, **k: False, is_active=lambda *a, **k: True))
    for orch in (SimpleNamespace(), stopped):
        lease = boundary(_bound(weather), orch=orch).lease(agent="jarvis", names=[NAME])
        answer = await lease.request({"url": weather.url, "headers": {"X-API-Key": lease.env[NAME]}})
        assert answer["reason"] == "egress_denied", orch
        assert not _rows()[0]["allowed"]
    assert weather.requests == []


def test_a_strictly_local_agent_gets_no_key_to_an_outside_place(weather):
    gate = boundary([f"{NAME} https://api.weather.example", f"HOME_API_KEY {weather.url}"],
                    values={NAME: REAL, "HOME_API_KEY": REAL})
    names = [NAME, "HOME_API_KEY"]
    assert set(gate.lease(agent="jarvis", names=names).env) == set(names)
    for agent in ("frigga", "ultron", "howard", "Howard"):
        assert set(gate.lease(agent=agent, names=names).env) == {"HOME_API_KEY"}


@pytest.mark.asyncio
async def test_a_guest_run_has_no_tokens(tmp_path, weather):
    _, tool = _oneshot(tmp_path, boundary(_bound(weather)), principal=GUEST)
    context, _ = tool._execution_context(tool._invocation())
    assert not (context or {}).get("credential_names")


@pytest.mark.asyncio
async def test_parallel_runs_do_not_share_tokens(tmp_path, weather):
    gate = boundary(_bound(weather))
    leases = [gate.lease(agent="jarvis", names=[NAME]) for _ in range(8)]
    answers = await asyncio.gather(*(lease.request(
        {"url": weather.url, "headers": {"X-API-Key": lease.env[NAME]}}) for lease in leases))
    assert all(answer["status"] == 200 for answer in answers)
    crossed = await leases[0].request({"url": weather.url, "headers": {"X-API-Key": leases[1].env[NAME]}})
    assert crossed["reason"] == "token_not_live"
    assert REAL not in repr(leases)


@pytest.mark.asyncio
@pytest.mark.parametrize("sessions", [False, True])
async def test_a_backend_without_contexts_still_runs_a_script_and_names_the_key_it_lacks(
        tmp_path, monkeypatch, sessions):
    """The real WASM route of the sandbox, with this interpreter in wasmtime's place (and the
    guest's /workspace put back to the directory it stands for)."""
    import sys

    from tests.test_code_tools import _sandbox

    box = _sandbox(tmp_path)
    box.allow_wasm, box._has_wasmtime, box.wasm_runtime = True, True, sys.executable
    monkeypatch.setattr(box, "_build_wasm_command", lambda script: [
        sys.executable, "-c", f"exec(open({str(box.work_dir / script)!r}, encoding='utf-8').read()"
                              f".replace('/workspace', {box.work_dir.as_posix()!r}))"])
    assert box.active_backend() == "wasm"
    _, tool = _session_tool(tmp_path, sandbox=box) if sessions else _tool(tmp_path, sandbox=box)
    tool._authorizer = _granted
    if sessions:  # where Docker is missing no session worker starts, and the cell falls back
        from agents.core.session_kernels import KernelStartupUnavailable

        async def unavailable(*_args, **_kwargs):
            raise KernelStartupUnavailable("kernel_unavailable")

        monkeypatch.setattr(tool._kernels, "_acquire", unavailable)
    _with(tool, boundary([f"{NAME} https://api.weather.example"]), ["OTHER_TOKEN"],
          {NAME: REAL, "OTHER_TOKEN": "another-value-123"})
    result = await _run(tool, f"import os\nprint('hello', os.environ.get({NAME!r}))")
    assert result["ok"] and result["stdout"].strip() == "hello None", result
    assert result["credentials"]["withheld"] == ["OTHER_TOKEN", NAME] and "tokens" not in result["credentials"]
    assert "Docker" in result["credentials"]["withheld_why"]


@pytest.mark.asyncio
async def test_a_bound_key_with_an_unusual_name_is_not_handed_over_when_no_token_is(tmp_path):
    """A strictly local agent gets no token to an outside place, and not the key instead."""
    gate = boundary(["WEATHER_ACCESS https://api.weather.example"], values={"WEATHER_ACCESS": "onlyletters"})
    monitor = gate.lease(agent="howard", names=["WEATHER_ACCESS"])
    assert monitor.env == {}
    _, tool = _oneshot(tmp_path, gate, source={})
    invocation = tool._invocation()
    object.__setattr__(invocation, "agent", "howard")
    plain, granted, withheld = tool._without_credentials({"WEATHER_ACCESS": "onlyletters", "NOTE": "x"}, invocation)
    assert (plain, granted, withheld) == ({"NOTE": "x"}, {}, ["WEATHER_ACCESS"])


def test_the_child_text_holds_the_token_and_not_the_key(weather):
    from agents.core.security.credential_boundary import child_source

    lease = boundary(_bound(weather)).lease(agent="jarvis", names=[NAME])
    source = child_source(lease)
    compile(source, "child", "exec")
    assert lease.env[NAME] in source and REAL not in source and "@" not in source.split("def ")[0]
    assert child_source(None) == ""


# ── the owner's side ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("line", [
    "", "WEATHER_API_KEY", "PATH https://a.example", "bad-name https://a.example",
    "WEATHER_API_KEY http://a.example", "WEATHER_API_KEY https://u:p@a.example",
    "WEATHER_API_KEY https://a.example/path", "WEATHER_API_KEY https://a.example?x=1",
    "WEATHER_API_KEY https://a.example header=Host", "WEATHER_API_KEY https://a.example header=Cookie",
    "WEATHER_API_KEY https://a.example methods=CONNECT",
    "WEATHER_API_KEY https://a.example methods=GET+DELETE", "WEATHER_API_KEY https://a.example methods=",
    "WEATHER_API_KEY https://a.example other=1", "WEATHER_API_KEY https://a.example base_env=PATH",
    "WEATHER_API_KEY ftp://a.example", 7,
])
def test_a_binding_that_cannot_be_kept_is_refused(line):
    with pytest.raises(ValueError):
        parse_binding(line)
    assert setting_problem([line])


def test_a_binding_says_where_and_how():
    bound = parse_binding("REPO_TOKEN https://API.repo.example+https://up.repo.example:8443 "
                          "methods=get+post base_env=REPO_API_URL")
    assert bound.origins == ("https://api.repo.example:443", "https://up.repo.example:8443")
    assert bound.header == "Authorization" and bound.methods == {"GET", "POST"}
    assert setting_problem(["A_KEY https://a.example", "A_KEY https://b.example"])


@pytest.fixture
def admin(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)
    monkeypatch.setattr(web, "ADMIN_TOKEN", "test-boundary")
    client = TestClient(web.app)
    client.headers["X-Admin-Token"] = "test-boundary"
    return client


def test_the_owner_binds_a_key_in_the_settings_and_a_bad_line_is_not_saved(admin):
    good = ["WEATHER_API_KEY https://api.weather.example header=X-API-Key"]
    path = "/api/admin/settings/security"
    assert admin.put(path, json={"values": {"credential_bindings": good}}).status_code == 200
    bad = admin.put(path, json={"values": {"credential_bindings": ["WEATHER_API_KEY http://api.weather.example"]}})
    assert bad.status_code == 422
    saved = {row["key"]: row["value"] for row in settings_db.get_category("security")}
    assert saved["credential_bindings"] == good
    assert saved["refuse_raw_child_keys"] is True and saved["raw_key_servers"] == []


def test_the_network_monitor_shows_the_coverage_without_a_value(admin, monkeypatch):
    from types import SimpleNamespace

    from agents.core.routers import admin as admin_routes

    gate = boundary([f"{NAME} https://api.weather.example", "MISSING_KEY https://b.example"])
    orch = SimpleNamespace(credential_boundary=gate, mcp=SimpleNamespace(servers={
        "docs": SimpleNamespace(name="docs", raw_credentials=["DOCS_TOKEN"])}))
    monkeypatch.setattr(admin_routes, "get_orch", lambda: orch)
    answer = admin.get("/api/admin/network/calls")
    shown = answer.json()["credential_boundary"]
    assert [(row["name"], row["available"]) for row in shown["bindings"]] == [("MISSING_KEY", False), (NAME, True)]
    assert shown["uncovered_servers"] == [{"server": "docs", "names": ["DOCS_TOKEN"]}]
    assert shown["raw_child_keys"] == "refused" and len(shown["never_exchanged"]) == 2
    assert REAL not in answer.text


@pytest.mark.asyncio
async def test_the_hub_that_starts_exchanges_under_its_own_kernel(monkeypatch, weather):
    """The real orchestrator: its settings, environment, policy and capabilities."""
    from agents.core.config import JarvisConfig
    from agents.core.orchestrator import Orchestrator

    monkeypatch.setenv(NAME, REAL)
    orch = Orchestrator(JarvisConfig())
    gate = orch.credential_boundary
    assert orch.mcp.host.credentials() is gate and gate.status()["bindings"] == []
    settings = {SETTING: _bound(weather)}
    monkeypatch.setattr(gate, "_settings", lambda key, default: settings.get(key, default))
    for agent in ("jarvis", "mcp:weather", "howard"):
        lease = gate.lease(agent=agent, names=[NAME])
        answer = await lease.request({"url": weather.url, "headers": {"X-API-Key": lease.env[NAME]}})
        assert answer.get("status") == 200, (agent, answer)
    monkeypatch.setattr(orch, "autonomy_policy", None, raising=False)
    monkeypatch.setattr(orch, "autonomy", None, raising=False)
    assert (await lease.request({"url": weather.url, "headers": {"X-API-Key": lease.env[NAME]}}))["reason"] == (
        "egress_denied")
