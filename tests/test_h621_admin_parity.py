"""H621: what the owner can do on the web pages, compared with the terminal, and who is let in.

``docs/admin-parity.json`` holds the comparison: every request of the hub that only the owner may
make and that changes something, with the command that does the same, or why there is none.
``docs/ADMIN_PARITY.md`` is that file as a page. The tests hold it against the running program:
the hub's own routes, its own commands and the source of its own pages.

The other half are the role boundaries. The real app answers, with its real guards; only the
work behind them is replaced, so that nothing is changed and a request that got past a guard is
seen."""
from __future__ import annotations

import argparse
import ast
import asyncio
import contextlib
import functools
import io
import itertools
import json
import os
import re
import shlex
import time
import urllib.error
import urllib.parse
from collections import defaultdict
from email.message import Message
from pathlib import Path

import pytest

from tests._route_introspect import iter_effective_routes

ROOT = Path(__file__).resolve().parents[1]
OWNER, GUEST = "h621-the-owner-0123456789", "h621-a-guest-0123456789"


@functools.cache
def _tiers() -> dict[str, str]:
    from tests.test_route_auth_matrix import _runtime_guards

    return _runtime_guards()


@pytest.fixture
def hub(monkeypatch):
    """The app with both tokens set and nobody let in by a test override. ``hub.ran`` lists the
    routes whose own work was asked for; none of it is done."""
    import fastapi.routing

    from agents import web

    monkeypatch.setattr(web, "ADMIN_TOKEN", OWNER)
    monkeypatch.setattr(web, "USER_TOKEN", GUEST)
    monkeypatch.setattr(web.app, "dependency_overrides", {})
    return _Hub(web.app, fastapi.routing, monkeypatch)


class _Hub:
    def __init__(self, app, routing, monkeypatch) -> None:
        from starlette.responses import JSONResponse

        self.app, self.ran, self.reply = app, [], {}
        self._peers = itertools.count(1)

        async def not_done(*, dependant, values, is_coroutine):
            self.ran.append(dependant.call.__name__)
            return JSONResponse(self.reply)

        monkeypatch.setattr(routing, "run_endpoint_function", not_done)

    async def ask(self, method: str, path: str, headers: dict[str, str], body: bytes = b"{}",
                  query: bytes = b"") -> tuple[int, bytes]:
        """One request over the app's whole stack, from another machine. Each comes from an
        address of its own, for the limit on requests is not what is asked about here."""
        number = next(self._peers)
        lines = {"host": "hub.test", "content-type": "application/json", "content-length": str(len(body)), **headers}
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "scheme": "http",
                 "path": path, "raw_path": path.encode(), "root_path": "", "query_string": query,
                 "headers": [(name.encode(), value.encode()) for name, value in lines.items()],
                 "client": (f"203.0.{number // 250}.{number % 250 + 1}", 40000), "server": ("hub.test", 80)}
        status, chunks, sent = [0], [], []

        async def receive():
            if sent:
                await asyncio.sleep(30)
            sent.append(True)
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(message):
            if message["type"] == "http.response.start":
                status[0] = message["status"]
            chunks.append(message.get("body", b""))

        await self.app(scope, receive, send)
        return status[0], b"".join(chunks)


def _address(route: str) -> tuple[str, str]:
    method, path = route.split(" ", 1)
    return method, re.sub(r"\{[^}]*\}", "1", path)


@pytest.mark.parametrize("headers, refusal", [
    ({}, 401), ({"x-user-token": GUEST}, 401), ({"x-user-token": GUEST, "x-admin-token": GUEST}, 401),
], ids=["nobody", "a guest", "a guest who names the guest token as the owner's"])
def test_a_user_token_reaches_no_admin_route(hub, headers, refusal):
    routes = [route for route, tier in _tiers().items() if tier == "admin"]
    assert len(routes) > 700, "the routes of the app were not read"

    async def ask_all():
        return {route: await hub.ask(*_address(route), headers) for route in routes}

    answers = asyncio.run(ask_all())
    let_in = {route: answer for route, answer in answers.items() if answer[0] != refusal}
    assert not let_in, let_in
    assert hub.ran == []


#: The hub lets even the owner do this only on its own computer: a profile file holds everything.
AT_THE_HUBS_COMPUTER = {"GET /api/admin/profile-bundle", "POST /api/admin/profile-bundle/preview",
                        "POST /api/admin/profile-bundle/import"}


def test_the_owner_passes_every_door_a_guest_is_refused_at(hub):
    """The other half of the proof: it is the token that is refused, not the request."""
    routes = [route for route, tier in _tiers().items() if tier == "admin"]

    async def ask_all():
        return {route: (await hub.ask(*_address(route), {"x-admin-token": OWNER}))[0] for route in routes}

    refused = {route for route, status in asyncio.run(ask_all()).items() if status in (401, 403)}
    assert refused == AT_THE_HUBS_COMPUTER
    assert len(hub.ran) > 300


# ── the comparison ────────────────────────────────────────────────────────────


def _areas() -> list[dict]:
    from scripts.admin_parity import load

    return load()


def _actions() -> dict[str, dict]:
    return {action["route"]: action for area in _areas() for action in area["actions"]}


def _area_of(route: str) -> str | None:
    """The area whose longest address covers *route*."""
    path = route.split(" ", 1)[1]
    found = [(len(start), area["id"]) for area in _areas() for start in area["routes"]
             if path == start or path.startswith(start + "/")]
    return max(found)[1] if found else None


HOW_TO = ("Give it a line in docs/admin-parity.json (scripts/admin_parity.py says what stands in one) and run "
          "python scripts/admin_parity.py")


def test_every_admin_action_is_in_the_table_and_the_table_names_no_other():
    changes = {route for route, tier in _tiers().items() if tier == "admin" and not route.startswith("GET ")}
    listed = [action["route"] for area in _areas() for action in area["actions"]]
    assert len(listed) == len(set(listed)), "an action is listed twice"
    assert not changes - set(listed), f"not compared yet: {sorted(changes - set(listed))}. {HOW_TO}"
    assert not set(listed) - changes, f"no such admin action: {sorted(set(listed) - changes)}. {HOW_TO}"
    misplaced = [route for area in _areas() for route in (a["route"] for a in area["actions"])
                 if _area_of(route) != area["id"]]
    assert not misplaced, misplaced
    homeless = [route for route, tier in _tiers().items() if tier == "admin" and _area_of(route) is None]
    assert not homeless, f"what the owner reads here belongs to no area of docs/admin-parity.json: {homeless}"


def test_every_line_says_which_side_it_lacks_and_why():
    from scripts import admin_parity

    for route, action in _actions().items():
        assert set(action) <= {"route", "what", "terminal", "how", "why"} and action["what"].strip(), route
        assert "|" not in action["what"] and "\n" not in action["what"], route
        why = action.get("why")
        if not action.get("terminal"):
            assert why in admin_parity.ONLY_PAGE or why == admin_parity.PROGRAM, f"{route}: no command, and no reason"
            assert "how" not in action, route
        else:
            assert why is None or why in admin_parity.ONLY_TERMINAL, route
            assert action.get("how") in (None, "other", "here", "script", "chat"), route


def test_the_page_is_what_the_file_says():
    from scripts import admin_parity

    assert admin_parity.main(["--check"]) == 0


def test_every_command_the_table_names_exists():
    from agents.cli import nerva

    parser = nerva.build_parser()
    named = {action["terminal"] for action in _actions().values()
             if action.get("terminal") and action.get("how") not in ("script", "chat")}
    named |= {look for area in _areas() for look in area["look"]}
    wrong = [command for command in sorted(named) if _parser_of(parser, command) is None]
    assert not wrong, wrong
    for action in _actions().values():
        if action.get("how") == "script":
            _python, script, *_verb = action["terminal"].split()
            assert (ROOT / script).is_file(), action


def test_a_line_typed_in_the_chat_is_the_owners_and_a_guest_is_told_so():
    from agents.core.commands import Principal, build_default_registry

    lines = {action["terminal"] for action in _actions().values() if action.get("how") == "chat"}
    assert {"/heartbeat", "/bg", "/undo", "/delegations collect", "/delegations resume", "/suggestions", "/deny"} <= lines
    registry = build_default_registry()
    known = {command.name for command in registry.visible(Principal(channel="web", admin=True))}
    for line in sorted(lines):
        assert line.split()[0].lstrip("/") in known, line
        told = asyncio.run(registry.dispatch(line, orch=None, principal=Principal(channel="web", admin=False)))
        assert told.status == "refused" and "is an owner command" in told.reply, line


def test_what_a_setting_or_a_command_already_does_is_not_called_a_gap(tmp_path, monkeypatch):
    """Each of these was listed as "no command yet" while the command beside it did it."""
    from agents.cli import nerva
    from agents.core import settings_db

    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    actions, said = _actions(), io.StringIO()
    context = nerva.Context(environ={"HOME": str(tmp_path), "JARVIS_HOME": str(tmp_path)}, out=said, err=said)
    for route, name, value in [
        ("POST /autonomy/policy", "autonomy.agent_modes", {"jarvis": "ask"}),
        ("POST /api/rooms/{room_id}/approval-mode", "autonomy.room_modes", {"a-room": "ask"}),
        ("PUT /api/admin/channels/rules", "channels.inbound_rules", {"telegram": {"mention": True}}),
        ("PUT /api/admin/channels/profiles", "llm.channel_overrides", {"telegram": {"verbosity": "quiet"}}),
        ("PUT /plugins/{plugin_id}/toggle", "plugins.weather", False),
    ]:
        assert actions[route].get("terminal") == "config set", route
        assert nerva.main(["config", "set", name, json.dumps(value)], context=context) == 0, said.getvalue()
        assert settings_db.get_value(*name.split(".")) == value, route
    for route, command in {
        "POST /api/admin/integrations/{entry_id}/use": "config set",
        "DELETE /api/admin/integrations/search-choice": "config unset",
        "DELETE /api/admin/integrations/video-choice": "config unset",
        "POST /api/onboarding/first-yes": "jobs suggestions",
        "POST /api/kanban/runs/{run_id}/terminate": "kanban reclaim --run-id",
    }.items():
        assert actions[route].get("terminal") == command, route


def _parser_of(parser, command: str):
    """The parser of ``jobs pause`` or ``doctor --ack``; None when there is no such command. A
    word that is no command of its own has to be a choice of the last one (``mcp inbound token``)."""
    words = command.split()
    while words:
        below = next((a for a in parser._actions if isinstance(a, argparse._SubParsersAction)), None)
        if below is None or words[0] not in below.choices:
            break
        parser = below.choices[words.pop(0)]
    if any(isinstance(a, argparse._SubParsersAction) and a.required for a in parser._actions):
        return None
    options = {name for action in parser._actions for name in action.option_strings}
    choices = {str(choice) for action in parser._actions if not action.option_strings for choice in action.choices or ()}
    return parser if all(word in (options if word.startswith("-") else choices) for word in words) else None


#: How a page writes the method of a request: a helper of api/client.ts or gap.tsx, or the word itself.
_METHOD = {"POST": r"\bactA?\(|apiPost|[pP]ostStream|postReconnectStream|uploadWithProgress|['\"]POST['\"]", "PUT": r"apiPut|['\"]PUT['\"]",
           "PATCH": r"apiPatch|['\"]PATCH['\"]", "DELETE": r"apiDelete|['\"]DELETE['\"]"}


def _joined(path: str, text: str) -> bool:
    """Whether *text* puts *path* together from a constant and the rest: ``BASE + '/launch'``."""
    cuts = [at.start() for at in re.finditer("/", path)][2:]
    return "{" not in path and any(f"'{path[:at]}'" in text and f"'{path[at:]}'" in text for at in cuts)


def test_every_action_a_page_has_is_asked_for_by_a_page():
    from scripts.admin_parity import side
    from tests import test_hud_v2_parity as hud

    files = hud._client_files()
    absent, there = [], []
    for route, action in _actions().items():
        method, path = route.split(" ", 1)
        start = "/".join(path.split("{")[0].split("/")[:3])
        named_in = [name for name, text in files.items()
                    if start in text and (hud._has_caller(path, text) or _joined(path, text))]
        if path in hud.COMPUTED_URL_CALLERS:
            named_in.append(hud.COMPUTED_URL_CALLERS[path])
        # A window opened on another hub sends that hub whatever its page asks for (gateway.ts).
        sent = any(re.search(_METHOD[method], files[name]) for name in named_in) or "{path:path}" in path and bool(named_in)
        if side(action) in ("both", "page"):
            if not sent:
                absent.append(route)
        elif sent and path not in hud.MACHINE_FACING:
            there.append(route)
    assert not absent, f"no page sends these, and the table says one does: {absent}"
    assert not there, f"a page sends these, and the table says none does: {there}"


def test_every_page_the_table_names_can_be_opened():
    routes = json.loads((ROOT / "desktop/src-tauri/hud-routes.json").read_text(encoding="utf-8"))["main"]
    pages = [page for area in _areas() for page in area["pages"]]
    assert all(area["pages"] for area in _areas())
    assert not [page for page in pages if page not in routes]


def test_no_hosted_identity_is_needed_and_the_page_names_the_decisions_that_say_so(monkeypatch):
    """The owner signs in with the owner token or a one-time code; an outside account is offered
    only once its three values are set."""
    from fastapi.testclient import TestClient

    from agents import web

    for name in ("OIDC_ISSUER", "OIDC_CLIENT_ID", "OIDC_OWNER"):
        monkeypatch.setenv(f"JARVIS_{name}", "")
    monkeypatch.setattr(web, "ADMIN_TOKEN", OWNER)
    # Not as a context manager: the hub's start-up is not what is asked about.
    client = TestClient(web.app, base_url="https://hub.test")
    offered = client.get("/api/auth/providers").json()["providers"]
    assert [way["id"] for way in offered] == ["password", "code"]

    page = (ROOT / "docs/ADMIN_PARITY.md").read_text(encoding="utf-8")
    said = page.split("## Is a hosted identity needed?")[1].split("\n## ")[0]
    assert said.strip().startswith("**No.**")
    for decision, words in {"2026-07-11-single-user-1.0.md": "RATIFIED 2026-09-01 by owner",
                            "2026-11-25-nerva-finish-line.md": "No new messaging platform, SSO"}.items():
        assert f"(decisions/{decision})" in said
        assert words in (ROOT / "docs/decisions" / decision).read_text(encoding="utf-8")


# ── what the terminal asks the hub for ────────────────────────────────────────

_HOLE = "\0"           # a part of an address that is only known when the command runs
_SENDS = {"get": "GET", "fetch": "GET", "post": "POST", "stream": "POST"}


def _addresses(source: str) -> list[tuple[str, str]]:
    """``(method, address)`` of every request a module of the terminal writes down; the method is
    ``*`` when the address stands apart from the call that sends it."""
    tree, found = ast.parse(source), []

    def text(node: ast.AST, known: dict[str, str]) -> str:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.JoinedStr):
            return "".join(text(part.value if isinstance(part, ast.FormattedValue) else part, known) for part in node.values)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return text(node.left, known) + text(node.right, known)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format":
            return re.sub(r"\{[^}]*\}", _HOLE, text(node.func.value, known))
        return known.get(node.id, _HOLE) if isinstance(node, ast.Name) else _HOLE

    def learn(nodes, known: dict[str, str]) -> dict[str, str]:
        for node in nodes:
            if isinstance(node, ast.Assign):
                target, value = node.targets[0], node.value
                both = isinstance(target, ast.Tuple) and isinstance(value, ast.Tuple)
                pairs = zip(target.elts, value.elts, strict=False) if both else [(target, value)]
                for name, given in pairs:
                    if isinstance(name, ast.Name) and text(given, known).startswith("/"):
                        known[name.id] = text(given, known)
        return known

    shared, read = learn(tree.body, {}), set()
    functions = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)]
    for scope in [*functions, tree]:
        nodes = list(ast.walk(scope))
        known = learn(nodes, dict(shared)) if scope is not tree else shared
        for node in nodes:
            if isinstance(node, ast.Call) and node.args:
                name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
                at = next((n for n, arg in enumerate(node.args) if text(arg, known) in ("GET", "POST", "PUT", "PATCH", "DELETE")), None)
                if at is not None and at + 1 < len(node.args):
                    method, address = text(node.args[at], known), node.args[at + 1]
                elif name in _SENDS:
                    method, address = _SENDS[name], node.args[0]
                else:
                    continue
                if text(address, known).startswith("/") and id(address) not in read:
                    read |= {id(part) for part in ast.walk(address)}
                    found.append((method, text(address, known)))
        if scope is tree:
            found += [("*", text(node, known)) for node in nodes if id(node) not in read
                      and isinstance(node, (ast.Constant, ast.JoinedStr, ast.BinOp)) and text(node, known).startswith("/")]
    return found


def _meets(address: str, path: str) -> bool:
    """Whether *address* as written is *path* of a route: a hole stands for a parameter."""
    mine, its = address.split("?")[0].split("/"), path.split("/")
    return len(mine) == len(its) and all(
        bool(one) if other.startswith("{") else one.rstrip(_HOLE) == other for one, other in zip(mine, its, strict=True))


def _terminal_calls() -> dict[str, bool]:
    """The owner's routes that ``nerva`` asks for: true when the method stands there as well."""
    written = {pair for file in sorted((ROOT / "agents/cli").glob("*.py")) for pair in _addresses(file.read_text(encoding="utf-8"))}
    calls: dict[str, bool] = {}
    for route in (route for route, tier in _tiers().items() if tier == "admin"):
        method, path = route.split(" ", 1)
        for sent, address in written:
            if sent in (method, "*") and _meets(address, path):
                calls[route] = calls.get(route, False) or sent == method
    return calls


def test_every_admin_route_the_cli_calls_is_in_the_table():
    calls, actions = _terminal_calls(), _actions()
    assert len(calls) > 200, "the requests of the terminal were not read"
    forgotten = [route for route, sure in calls.items() if sure and route in actions and not actions[route].get("terminal")]
    assert not forgotten, f"a command sends these, and the table says none does: {forgotten}. {HOW_TO}"
    looks = {area["id"]: area["look"] for area in _areas()}
    unseen = [route for route in calls if route.startswith("GET ") and not looks[_area_of(route)]]
    assert not unseen, f"a command shows these, and their area names no command to look with: {unseen}"


class _Terminal:
    """``nerva`` with the hub of these tests at the other end. Nothing it is told is done."""

    #: They work on this installation, start it or stay open. The rest is run with made-up words.
    NOT_RUN = {"acp", "completion", "desktop", "doctor", "hub", "profile", "prompt-size", "service", "uninstall"}

    def __init__(self, hub: _Hub, folder: Path, monkeypatch) -> None:
        from agents.cli import nerva
        from tests.profile_cli_sweep import work_folder

        self.hub, self.asked, self.nerva = hub, [], nerva
        self.refused = False          # the hub takes every request for one of the owner's
        self.parser = nerva.build_parser()
        self.environ = {"HOME": str(folder), "JARVIS_HOME": str(folder / "install"), "PATH": os.defpath}
        monkeypatch.chdir(work_folder(folder))
        monkeypatch.setattr(nerva, "build_parser", lambda: self.parser)
        monkeypatch.setattr(time, "sleep", lambda _seconds: None)
        self._routes = [(route, *route.split(" ", 1)) for route in _tiers()]
        # An address that is written out goes before one with a parameter, as it does in the app.
        self._routes.sort(key=lambda row: row[2].count("{"))

    def name(self, command: str) -> str:
        """``jobs incidents`` for ``jobs incidents ack``: the command without its words and options."""
        parser, taken = self.parser, []
        for word in command.split():
            below = next((a for a in parser._actions if isinstance(a, argparse._SubParsersAction)), None)
            if below is None or word not in below.choices:
                break
            parser = below.choices[word]
            taken.append(word)
        return " ".join(taken)

    def commands(self):
        """Each command with calls of it: those of the sweep that asks every command which
        profile it writes to (tests/profile_cli_sweep.py), then made-up words."""
        from tests.profile_cli_sweep import HERE, commands, forms

        written = [shlex.split(line[2:].partition("  # ")[0].partition("  < ")[0].replace("@sha", "a" * 64))
                   for line in HERE.splitlines() if line.startswith("h ")]
        for path, parser in commands(self.parser):
            if path[0] not in self.NOT_RUN:
                yield " ".join(path), [*([*path, *words] for words in forms(parser)[()]),
                                       *(words for words in written if tuple(words[:len(path)]) == path)]

    def run(self, words: list[str], **tokens: str) -> tuple[object, str, list[str]]:
        """Exit code, what was said, and the routes that were asked for."""
        from agents.cli.client import HubClient

        self.asked, said = [], io.StringIO()
        context = self.nerva.Context(
            environ=self.environ, out=said, err=said, inp=io.StringIO("y\n" * 5), secret_reader=lambda *_: "x",
            client_factory=lambda _: HubClient("http://127.0.0.1:9", opener=self._send, **tokens))
        with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            try:
                with contextlib.suppress(SystemExit):
                    ns = self.parser.parse_args(words)
                    if self.nerva._LOCAL_EDITS.get(ns.verb, lambda _: False)(ns):
                        return "works here", "", []
                code: object = self.nerva.main(words, context=context)
            except Exception as exc:            # a reply no hub gives; which request was made is the question
                code = f"{type(exc).__name__}: {exc}"
        return code, said.getvalue(), list(self.asked)

    def _send(self, request, timeout=None):
        at = urllib.parse.urlsplit(request.full_url)
        method = request.get_method()
        where = urllib.parse.unquote(at.path)
        self.asked.append(next((route for route, sent, path in self._routes if sent == method and _meets(where, path)), ""))
        if self.refused:
            method, where = _address("POST /api/ops/estop/engage")
        status, body = asyncio.run(self.hub.ask(method, where, {
            name.lower(): value for name, value in request.header_items()}, request.data or b"", at.query.encode()))
        reply = io.BytesIO(body)
        reply.headers, reply.status = Message(), status
        if status >= 400:
            raise urllib.error.HTTPError(request.full_url, status, "", reply.headers, reply)
        return reply


@pytest.mark.parametrize("words", [["chat", "-r", "latest", "hello"], ["chat", "-w", "login", "hello"],
                                   ["chat", "-i", "-r", "latest"], ["chat", "-i", "-w", "login"]], ids=" ".join)
def test_a_guest_who_opens_a_chat_the_owner_may_open_is_told_which_token_it_takes(hub, tmp_path, monkeypatch, words):
    from agents.cli import nerva

    monkeypatch.setattr(nerva, "_is_tty", lambda _stream: "-i" in words)
    code, said, asked = _Terminal(hub, tmp_path, monkeypatch).run(words, user_token=GUEST)
    assert asked == ["POST /sessions/worktree" if "-w" in words else "POST /sessions/resolve"]
    assert code == 4 and NOT_ENOUGH in said, said


#: What a command asks for only after an answer of the hub, or of the person, that is not given
#: here, and whose address it puts together where the source does not show it whole.
LATER = {
    "POST /api/secrets/broker": "a turn of the chat asks for a secret (chat_prompts.py)",
    "POST /autonomy/tasks/{task_id}/sudo-password": "a waiting command asks for sudo's password (chat_prompts.py)",
    "POST /api/skills/imported/update": "a newer version is shown and agreed to (skill_sources.py)",
    "PATCH /api/admin/mcp/{name}": "an option says what to change (mcp_manage.py)",
    "POST /api/admin/nous-portal/proxy": "the text to agree to is read from the hub first (portal.py)",
    "POST /api/admin/nous-portal/tools/{tool}": "the tool and its text are read from the hub first (portal.py)",
    "POST /api/admin/mcp/catalog/reviews": "the server of the catalogue is shown first (mcp_catalog.py)",
    "DELETE /api/dashboard/today/entries/{entry_id}": "the entry is shown first (nerva.py)",
    "PATCH /api/dashboard/today/entries/{entry_id}": "the entry is shown first (nerva.py)",
    "POST /api/rooms/{room_id}/demote": "a proof is read from a file (rooms.py)",
    "POST /api/rooms/{room_id}/replicate": "a page is read from a file (rooms.py)",
    "POST /api/browser/broker/sessions": "a browser has to run first (browser_attach.py)",
}


def test_each_command_asks_for_its_actions_and_tells_a_guest_that_they_are_the_owners(hub, tmp_path, monkeypatch):
    terminal, tiers, actions = _Terminal(hub, tmp_path, monkeypatch), _tiers(), _actions()
    listed = defaultdict(set)
    for route, action in actions.items():
        if action.get("terminal") and not action.get("how"):
            listed[terminal.name(action["terminal"])].add(route)
    changes = {route for route, tier in tiers.items() if tier == "admin" and not route.startswith("GET ")}
    waits = {name: set(routes) for name, routes in listed.items()}
    not_tried, unlisted, silent = set(listed), {}, {}
    for name, forms in terminal.commands():
        for_the_owner = for_anyone = None
        for words in forms:
            asked = set(terminal.run(words, admin_token=OWNER)[2])
            unlisted.update({route: name for route in asked & changes if not actions[route].get("terminal")})
            waits.setdefault(name, set()).difference_update(asked)
            for_anyone = for_anyone or (asked and words)
            if for_the_owner is None and any(tiers.get(route) == "admin" for route in asked):
                for_the_owner = words
            if asked and not waits[name]:
                break
        if name in listed and (for_the_owner or for_anyone):
            # What only the owner may ask for comes later in some commands: there the refusal comes early.
            terminal.refused = not for_the_owner
            code, said, asked = terminal.run(for_the_owner or for_anyone, user_token=GUEST)
            terminal.refused = False
            not_tried.discard(name)
            # 5: `security audit` was not made, which is neither "nothing found" nor "something found".
            if code != (5 if name == "security audit" else 4) or NOT_ENOUGH not in said:
                silent[name] = (code, said[-300:], asked)
    assert not unlisted, f"a command asks for these, and the table says none does: {unlisted}. {HOW_TO}"
    assert not silent, f"a guest is not told which token is missing: {silent}"
    # An editor's session, a look at the screen, and two that want a file of their own first.
    assert not_tried == {"acp", "desktop verify", "rooms demote", "rooms replicate"}, not_tried
    written = _terminal_calls()
    never = {route: name for name, routes in waits.items() for route in routes if not written.get(route)}
    assert set(never) - {route for route, action in actions.items() if action.get("terminal") == "acp"} == set(LATER), never


NOT_ENOUGH = "This needs JARVIS_ADMIN_TOKEN (JARVIS_USER_TOKEN is not enough)"
