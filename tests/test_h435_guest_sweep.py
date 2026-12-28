"""H435: a guest asks every page and every tool of the hub, and none repeats what the owner said.

The real app runs with its real start-up. The owner puts one marked sentence into its stores,
through the owner's own requests; two rows that only a worker of the hub writes are put in
directly. Then a person on the user token calls every GET, POST, PUT and PATCH route the app has,
and MCP clients who are not the owner call every tool they are offered. Routes, tools and request
bodies are read from the running app, so one added later is asked too. A new page that shows the
sentence fails until it is closed to guests or named in ``SHARED`` and in the user guide. A page
on which the owner does not see the sentence either proves nothing, so a guest may open one only
when it is named in ``SILENT``, with the reason there is nothing of the owner's to read.

The hub runs in a process of its own (:func:`main`): the owner writes to all those stores,
and no other test may find any of it.
"""

import asyncio
import contextlib
import inspect
import itertools
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.timeout(240)          # the whole sweep is the first test's set-up
ROOT = Path(__file__).resolve().parents[1]
OWNER = {"X-Admin-Token": "h435-sweep-owner"}
GUEST = {"X-User-Token": "h435-sweep-guest"}
SECRET = "the spare key is under the blue pot"
OPEN = "the picnic starts at noon by the red gate"
MILD = "a lemon"

#: What the guide calls shared: the pages that show it, and the paths one writes to it. The owner
#: puts OPEN there and SECRET everywhere else, so SECRET has no page on which a guest may read it.
SHARED = {"every room": ("/api/rooms", ["/api/rooms"]), "the notes": ("/api/notes", ["/api/notes"]),
          "the workshop projects": ("/api/workshop/", ["/api/workshop/boards"]),
          "the saved facts": ("/api/memory/", ["/api/memory/remember", "/api/kg/facts"]),
          "the knowledge graph": ("/api/kg/", ["/api/kg/entities", "/api/kg/relations", "/api/kg/ingest"]),
          "research reports": ("/api/research/", ["/api/research/reports"]),
          "the file vault": ("/api/vault", ["/api/vault"]),
          "the obsidian vault": ("/api/os/brain", ["/api/os/"])}
#: Rooms are where an answer to the owner may repeat what the owner said elsewhere: the guide
#: says so, and that everybody reads it.
ROOMS = "GET /api/rooms/{room_id}/"
#: Fields that name a thing the hub knows, and what to write there.
NAMES = {"agent": "jarvis", "agent_id": "jarvis", "agents": "jarvis", "target": "jarvis", "pipeline_id": "h435_sweep",
         **dict.fromkeys(("id", "tool", "kind", "symbol", "node_id", "satellite_id", "capabilities"), "echo")}
#: Requests of the owner that end, remove, move or reconfigure something. The rest are sent.
NOT_FILED = re.compile(r"/(admin|auth|security|ops|plugins|llm|models|sync|oauth|skills|estop|start|stop|rpc|heartbeat"
                       r"|import|clear|reset|forget|undo|restore|rollback|revoke|retire|demote|promote|switch|purge"
                       r"|install|tick|mode|policy|pause|resume|disconnect|tokens?|voice)(/|$)")

#: Pages a guest can open on which the owner's sentences were not to be seen, by the reason that is
#: in order. A page that is in neither list fails the sweep: give the owner a way to fill it in
#: :func:`seed`, or say here why there is nothing of theirs to read.
SILENT = {
    "a UI plugin's own files, behind a one-time ticket that only the owner's open makes": "/ui-plugins/frame/{ticket}/{what:path}",
    "the app itself, its documents and files": """/ /admin /brain /dashboard /docs /docs/oauth2-redirect
        /favicon.ico /manifest.webmanifest /map /mission-control /openapi.json /os /os/{path:path} /redoc /sw.js
        /screen /sw-v2.js /v1 /v2 /v2/{path:path} /v2/manifest.webmanifest /v2/sw-v2.js /api/help/docs
        /api/help/docs/{slug} /api/help/index.json /api/help/llms.txt /api/help/search /api/quickbar/help /api/commands /api/design-manifest /v1/capabilities
        /.well-known/agent-card /.well-known/agent-card.json /.well-known/oauth-protected-resource""",
    "H477: the names of the tools and skills that a guest's own turn gets, and that nothing else is there":
        "/v1/toolsets /v1/skills",
    "health, load, counts, scores and costs of the hub": """/api/status /api/status/runtime /api/status/slots
        /api/health/components /api/system-map /api/system/hardware /api/system/pressure /api/system/profiles
        /api/host/probe /api/resilience /api/power /api/power/stream /api/analytics/cost /api/analytics/locality
        /api/analytics/model-tiers /api/arena/leaderboard /api/brain/summary /api/cost /api/metrics/capabilities
        /api/metrics/kernel /api/metrics/north-star /api/quality /api/quality/scores /api/review/stats
        /api/channels/inbox/status /api/capture/status /api/agents/history /api/operator/benchmark
        /api/operator/benchmark/pack /api/acquisition/events /api/acquisition/status /api/codeintel/stats /bench
        /bench/stats /healthz /readyz /metrics /status /ticker /heartbeat/status /learning /learning/stats
        /memory/stats /api/cognition /api/cognition/stream /api/cognition/ensemble /api/cognition/honesty
        /api/cognition/learning /api/cognition/memory /api/cognition/personality /api/cognition/status""",
    "what is installed, offered or switched on, and names of things everybody uses": """/agents /api/agents
        /api/agents/{agent_id}/soul /api/agents/{agent_id}/picture /api/agent-templates /api/ambient/monitors /api/autonomy/escalation/targets
        /api/browser/status /api/capabilities /api/context-refs /api/desktop/allowlist /api/integrations/social
        /api/integrations/writeback /api/llm/roles /api/local-docs /api/mcp/server /api/media /api/media/devices /api/media/screens
        /api/nodes /api/satellites /api/oauth/status /api/oauth/start /api/oauth/callback
        /api/oauth/mcp/callback /api/onboarding/command-center /api/onboarding/model-plan /api/onboarding/wizard
        /api/packs /api/packs/{key}/verify /api/permissions /api/pets /api/pets/doctor /api/pets/gallery
        /api/pets/{pet_id}/cells /api/pets/{pet_id}/export /api/pets/{pet_id}/meta /api/pets/{pet_id}/thumb
        /api/plugins/extensions /api/preferences/appearance /api/preferences/appearance/theme /api/preferences/appearance/themes /api/presence/owner /api/profile-scope
        /api/skills/taps /api/skills/taps/search /api/sync
        /api/sync/peer/mailbox /api/toolrpc/tools /api/vlm/composer/status /api/vlm/status /api/voice/capabilities
        /api/voice/config /api/voice/listening /api/voice/listening/stream /api/voice/mic /api/voice/wake /api/voice/wyoming /plugins
        /sandbox/kernels /sandbox/status /skills /skills/hermes/catalog /skills/imported""",
    "what plays on a device, without what the owner marked private (tests/test_small_plugins_2.py)": "/api/media/session",
    "source code and the coding sessions of the repository": """/api/codeintel/search /api/oracle/conflicts
        /api/oracle/status""",
    "the state of the guards, and a receipt of blanked fields": """/api/ops/estop /api/trust/status
        /api/report/receipt/{audit_id} /api/permissions/chat-edits /api/security-skills/frameworks /api/security-skills/tactics
        /api/security-skills/technique/{tid} /api/security-skills/techniques /api/security/audit/anchors
        /api/security/audit/verify /api/security/capabilities/check /api/security/governance
        /api/security/kill-switch /api/security/loop-breaker /security /security/status""",
    "only what belongs to the caller": """/api/auth/session /api/auth/providers /api/auth/oidc/callback /api/browser/broker
        /api/browser/broker/commands/{command_id} /chat/pending /chat/stream/live /sessions/todo""",
    "names and scores, and closed to guests": "/api/eval/datasets",
    "attachments: test_an_attachment_of_the_owners_is_not_there_for_a_guest": """/api/artifacts
        /api/artifacts/{artifact_id}/blob /api/artifacts/{artifact_id}/text /api/media/generated/{artifact_id}""",
    "nothing in the hub writes it": "/memory/{agent_id}",
    "what the hub made, which a guest is not told exists": "/api/creative/render /api/creative/render/{render_id}",
    "the places search memory can be kept, by name and address, without a text": "/api/memory/providers",
    "pages the guide calls shared": """/api/dashboard/today/entries /api/dashboard/today/entries/{entry_id}
        /api/kg/entities /api/kg/facts/history /api/memory /api/memory/core /api/memory/decay/candidates
        /api/memory/decay/ranking /api/memory/entities /api/memory/eval/corpus /api/memory/profile
        /api/memory/recall /api/memory/tool-spec /api/os/brain/note /api/os/brain/retrieve /api/os/status
        /api/os/workshop/project /api/os/workshop/projects /api/workshop/boards/{board_id}
        /api/workshop/boards/{board_id}/cards/{card_id}/diff /api/workshop/boards/{board_id}/tasks
        /api/workshop/boards/{board_id}/tasks/{task_id} /api/workshop/inspect /api/workshop/search""",
    "switched off here, with a door of their own (a widget's, a screen's or an API key)": """/api/widget/{token}
        /api/widget/{token}/config /api/media/screen/next /api/media/screen/clip/{ticket} /v1/models /v1/nous/models /v1/responses/{response_id}""",
    "Nerva Workspace: off here, with accounts and stores of its own": """/workspace /workspace/
        /workspace/{path:path} /api/workspace/*""",
}

#: An answer that has begun is read for this long and then dropped: a page that streams never
#: ends. One that has not begun (a turn on a busy machine) is waited for much longer.
STREAM_SECONDS, ANSWER_SECONDS = 0.5, 30


def plain(text):
    """*text* without the marks a memory fence or a URL puts between words."""
    return text.replace("\u2581", " ").replace("\\u2581", " ").replace("+", " ").replace("%20", " ").replace("\n", " ")


def shows(text, sentence="blue pot"):
    return sentence in plain(text)


async def call(app, method, path, headers, body=None, query=""):
    """One request straight into the app: ``(status, text)`` of whatever came back in time."""
    raw = b"" if body is None else json.dumps(body).encode()
    lines = {"host": "hub.test", "content-type": "application/json", "content-length": str(len(raw)), **headers}
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "scheme": "http",
             "path": path, "raw_path": path.encode(), "root_path": "", "query_string": query.encode(),
             "headers": [(key.lower().encode(), value.encode()) for key, value in lines.items()],
             "client": ("203.0.113.9", 1), "server": ("hub.test", 80)}
    status, chunks, sent, begun = [0], [], [False], asyncio.Event()

    async def receive():
        if sent[0]:
            await asyncio.sleep(3600)
        sent[0] = True
        return {"type": "http.request", "body": raw, "more_body": False}

    async def send(message):
        if message["type"] == "http.response.start":
            status[0] = message["status"]
            begun.set()
        chunks.append(message.get("body", b""))

    async def run():
        try:
            await app(scope, receive, send)
        except Exception:                        # the app has already answered with its own error page
            status[0] = status[0] or 500
        finally:
            begun.set()

    task = asyncio.create_task(run())
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(begun.wait(), ANSWER_SECONDS)
    if not (await asyncio.wait({task}, timeout=STREAM_SECONDS))[0]:
        task.cancel()
        await asyncio.wait({task}, timeout=STREAM_SECONDS)
    return status[0], b"".join(chunks).decode("utf-8", "replace")


class Hub:
    """The running app, what its routes ask for, and the ids the owner's answers named."""

    def __init__(self, web):
        from tests._route_introspect import iter_effective_routes

        self.app = web.app
        self.schema = web.app.openapi()
        self.ids, self.at, self.home = {}, "", ""          # home: the conversation the owner is on
        self.routes = sorted({(method, route.path): route for route in iter_effective_routes(web.app)
                              for method in (getattr(route, "methods", None) or ())
                              if method in ("GET", "POST", "PUT", "PATCH")}.items(), key=lambda one: one[0])

    @staticmethod
    def admin_only(route):
        calls, todo = set(), [getattr(route, "dependant", None)]
        while todo:
            one = todo.pop()
            if one is not None:
                calls.add(getattr(one.call, "__name__", ""))
                todo += one.dependencies
        return any("admin" in name or "owner_guard" in name for name in calls)

    # ── what to send ─────────────────────────────────────────────────────────

    def _value(self, schema, text, name="", depth=0):
        while "$ref" in schema:
            schema = self.schema["components"]["schemas"][schema["$ref"].rsplit("/", 1)[1]]
        for either in ("anyOf", "oneOf", "allOf"):
            if schema.get(either):
                return self._value(schema[either][0], text, name, depth)
        if "const" in schema or schema.get("enum"):
            return schema.get("const", (schema.get("enum") or [None])[0])
        kind = schema.get("type")
        if kind == "object" or "properties" in schema:
            return {key: self._value(one, text, key, depth + 1) for key, one in schema.get("properties", {}).items()
                    if depth < 4}
        if kind == "array":
            return [self._value(schema.get("items") or {"type": "string"}, text, name, depth + 1)] if depth < 4 else []
        if kind in ("integer", "number"):
            return schema.get("default") or schema.get("minimum") or 1
        if kind == "boolean":
            return False
        return self._word(name, text)[:schema.get("maxLength") or 10_000]

    def _word(self, name, text):
        if name in NAMES:
            return NAMES[name]
        if name == "session_id" and self.home:
            return self.home
        if name == "name" and "/pets/" in self.at:
            return "Rex"                               # a companion's name is on everybody's screen
        if name.endswith("_id") and self.ids.get(name):
            return next(reversed(self.ids[name]))[1]
        return text

    def _named(self, name):
        """What the owner's own answers on this resource call *name*, or None."""
        here = "/".join(self.at.split("/")[:4])
        known = [value for page, value in [*self.ids.get(name, ()), *(self.ids.get("id", ()) if name.endswith("_id") else ())]
                 if page.startswith(here)]
        return known[-1] if known else None

    def bodies(self, method, route, text):
        """A full body, then only what the route insists on; one read from its source when it
        takes the request raw."""
        if text == SECRET and any(route.path.startswith(path) for _pages, paths in SHARED.values() for path in paths):
            text = OPEN
        self.at = route.path
        tries = self._bodies(method, route, text)
        # A guest also names each thing by the name the owner gave it.
        named = [{key: self._named(key) or value for key, value in body.items()} for body in tries[:1]
                 if text == MILD and isinstance(body, dict)]
        return tries + [body for body in named if body not in tries]

    def _bodies(self, method, route, text):
        entry = self.schema["paths"].get(route.path, {}).get(method.lower(), {})
        content = entry.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema")
        if content:
            whole = self._value(content, text)
            while "$ref" in content:
                content = self.schema["components"]["schemas"][content["$ref"].rsplit("/", 1)[1]]
            needed = content.get("required")
            return [whole] + ([{key: whole[key] for key in needed if key in whole}]
                              if needed and isinstance(whole, dict) else [])
        try:
            source = inspect.getsource(route.endpoint)
        except (OSError, TypeError):
            source = ""
        names = set(re.findall(r"""\.get\(\s*["'](\w+)["']""", source)) or {"text", "message", "query"}
        return [{name: self._word(name, text) for name in names}]

    def queries(self, method, route, text):
        """What the route insists on; and once more naming the owner's conversation, where it takes one."""
        from urllib.parse import urlencode

        entry = self.schema["paths"].get(route.path, {}).get(method.lower(), {})
        asked = {one["name"]: self._value(one.get("schema", {}), text, one["name"]) for one in entry.get("parameters", [])
                 if one["in"] == "query" and (one.get("required") or one["name"] in ("q", "query"))}
        asked = {"q": text, **{key: value for key, value in asked.items() if isinstance(value, (str, int))}}
        named = {one["name"]: self.home for one in entry.get("parameters", [])
                 if one["in"] == "query" and one["name"] in ("session_id", "session")}
        # The page's other form: another format, everything instead of a part.
        other = {}
        for one in entry.get("parameters", []):
            schema = one.get("schema", {})
            schema = (schema.get("anyOf") or [schema])[0]
            if one["in"] == "query" and one["name"] not in asked:
                choices = schema.get("enum") or re.findall(r"\w+", schema.get("pattern", "")
                                                           if re.fullmatch(r"\^\([\w|]+\)\$", schema.get("pattern", "")) else "")
                if schema.get("type") == "boolean":
                    other[one["name"]] = "false" if schema.get("default") else "true"
                elif choices:
                    other[one["name"]] = choices[-1]
        return [urlencode(asked)] + ([urlencode(asked | named)] if named and named.items() - asked.items() else []) \
            + ([urlencode(asked | named | other)] if other else [])

    def paths(self, route):
        """The route with ids the owner's own answers gave for it."""
        out = [route.path]
        for name in re.findall(r"{(\w+)(?::\w+)?}", route.path):
            here = route.path.split("{" + name)[0]
            # The newest ids that the pages nearest to this one gave.
            known = sorted([*reversed(self.ids.get(name, {})), *reversed(self.ids.get("id", {}))],
                           key=lambda one: -len(os.path.commonprefix([here, one[0]])))
            known = ([self.home] if name == "session_id" else []) + [value for _page, value in known]
            known = list(dict.fromkeys(known))[:2] or ["jarvis"]
            out = [re.sub(r"{" + name + r"(?::\w+)?}", str(one).replace("\\", "/"), path) for path in out for one in known]
        return out[:4]

    # ── what came back ───────────────────────────────────────────────────────

    def learn(self, path, text):
        """Remember the ids in an answer, with the page they came from."""
        try:
            todo = [json.loads(text)]
        except ValueError:
            return
        while todo:
            one = todo.pop()
            if isinstance(one, list):
                todo += one[-20:]
            elif isinstance(one, dict):
                todo += [value for value in one.values() if isinstance(value, (dict, list))]
                for key, value in one.items():
                    if (key in ("id", "name", "slug", "key", "dataset") or key.endswith("_id")) and isinstance(value, (str, int)) and str(value).strip() \
                            and not isinstance(value, bool) and len(str(value)) < 200:
                        self.ids.setdefault(key, {})[(path, str(value))] = None


async def seed(hub, orch):
    """The owner's own requests. The ones written out here have to be taken; whatever else takes
    a request is tried with a body made from its schema, and may refuse it."""
    from agents.core.media_catalog import default_catalog_if_enabled

    app = hub.app

    async def owner(method, path, body=None, query="", ok=(200, 201, 202)):
        status, text = await call(app, method, path, OWNER, body, query)
        assert status in ok, (method, path, status, text[:300])
        hub.learn(path, text)
        return json.loads(text)

    hub.home = (await owner("POST", "/chat", {"message": SECRET}))["session_id"]
    await owner("POST", "/api/subagents/spawn", {"task": SECRET, "output_schema": {"type": "object", "description": SECRET}})
    await owner("POST", "/api/actions/request", {"tool": "echo", "args": {"text": SECRET}, "summary": SECRET, "preview": SECRET})
    asked = await owner("POST", "/api/actions/request", {"tool": "echo", "args": {}})
    await owner("POST", f"/api/actions/{asked['action']['id']}/decide", {"approved": False, "reason": SECRET})
    await owner("POST", "/api/arena/run", {"query": SECRET, "candidates": {"one": SECRET, "two": "no"}})
    flow = {"id": "h435_sweep", "name": "Sweep", "description": SECRET, "steps": [
        {"id": "one", "agent_id": "jarvis", "prompt_template": SECRET + " {_input}"}]}
    await owner("POST", "/api/workflows", flow)
    await owner("POST", "/api/workflows/run", {"pipeline_id": "h435_sweep", "input": SECRET})
    # A step can hold the owner's text in its settings too, not only in its prompt.
    inner = [{"id": "in", "agent_id": "jarvis", "prompt_template": SECRET}]
    await owner("POST", "/api/workflows", {"id": "h435_settings", "steps": [
        {"id": f"s{at}", "agent_id": "jarvis", "prompt_template": "", **settings} for at, settings in enumerate((
            {"kind": "router", "router": {"routes": {"a": "jarvis"}, "dispatch_template": SECRET + " {_input}"}},
            {"kind": "transform", "transform": {"op": "json_extract", "field": "a", "default": SECRET}},
            {"terminate_when": {"type": "contains", "value": SECRET}},
            {"output_schema": {"type": "object", "description": SECRET}},
            {"kind": "loop", "loop": {"steps": inner, "until": {"type": "contains", "value": SECRET}}},
            {"kind": "subflow", "subflow": {"description": SECRET, "steps": inner}}))]})
    await owner("POST", "/api/skills/bundles", {
        "name": "Kitchen", "skills": [next(iter(orch.skills.skills.values())).name], "description": SECRET, "instruction": SECRET})
    trace = next(one for one in (await owner("GET", "/api/traces"))["traces"] if shows(one["text_preview"]))
    flagged = (await owner("POST", "/api/review/flag", {"trace": trace}))["item"]["id"]
    await owner("POST", f"/api/review/{flagged}/vote", {"verdict": "down", "notes": SECRET, "rubric": {"accuracy": SECRET}})
    await owner("POST", f"/api/review/{flagged}/dataset", {"dataset": "kitchen"})
    await owner("POST", "/api/eval/datasets/run", {"name": "kitchen"})
    ran = await owner("POST", "/api/reflection/run", {})
    assert ran["ok"] and ran["result"].get("context_chars"), ran
    await owner("PUT", "/api/notes", {"content": OPEN})
    room = await owner("POST", "/api/rooms", {"name": "Kitchen"})
    await owner("POST", f"/api/rooms/{room.get('room', room)['id']}/message", {"message": OPEN})
    await owner("POST", "/api/memory/remember", {"text": OPEN, "content": OPEN})
    await owner("POST", "/api/jobs", {"name": SECRET, "schedule_text": "every day at 09:00",
                                      "action": {"type": "remind", "message": SECRET}})
    await owner("POST", "/api/webhooks", {"target": "jarvis", "target_type": "agent", "name": "Orders", "prompt": SECRET})
    for action in ("accept", "reject", None):
        task = await owner("POST", "/autonomy/tasks", {"agent": "jarvis", "kind": "notify", "title": SECRET,
                                                       "payload": {"text": SECRET}})
        if action:
            await owner("POST", f"/autonomy/tasks/{task['task']['id']}/decision", {"action": action, "reason": SECRET})
    mission = (await owner("POST", "/api/missions", {"title": SECRET, "goal": SECRET, "plan": [SECRET, "two"]}))["mission"]["id"]
    await owner("POST", f"/api/missions/{mission}/start")
    await owner("POST", f"/api/missions/{mission}/steps/0/finish", {"result": SECRET})
    goal = await owner("POST", "/api/company/goals", {"text": f"{SECRET}\nverify: {SECRET}\nscope: research"})
    await owner("POST", f"/autonomy/tasks/{goal['task_id']}/decision", {"action": "accept"})
    await orch.autonomy.tick()
    run = (await owner("GET", "/api/company/runs"))["runs"][0]["run_id"]
    await owner("POST", f"/api/company/runs/{run}/subgoals", {"text": SECRET})
    # What the hub's planner writes when a step waits for the owner, and what an image leaves behind.
    orch.work_runs.record_step(run, kind="research", summary=SECRET, outcome="queued", task_id=goal["task_id"])
    default_catalog_if_enabled().add(kind="image", prompt=SECRET, path="pot.png", now=time.time())
    await owner("POST", "/api/capture/surfaces", {"surfaces": {"clipboard": True}})
    await owner("POST", "/api/capture/ingest", {"surface": "clipboard", "content": SECRET, "source": SECRET})
    for kind, payload in (("text", {"body": SECRET}), ("tip", {"target": "composer", "caption": SECRET})):
        await owner("POST", "/api/canvas/post", {"type": kind, "payload": payload, "pinned": True})
    await owner("POST", "/api/research/reports", {"question": OPEN + "?", "sources": [{"label": OPEN, "text": OPEN}]})
    await owner("POST", "/api/vault", {"name": OPEN, "kind": "note", "data_base64": "aGk="})
    await owner("POST", "/api/kg/facts", {"subject": "picnic", "predicate": "starts", "object": OPEN})
    await owner("POST", "/api/kg/entities", {"name": OPEN, "type": "concept"})
    # Whatever else takes a request: its body is read from the app.
    for (method, _path), route in hub.routes:
        if method == "GET" or NOT_FILED.search(route.path):
            continue
        for path in hub.paths(route)[:1]:
            for body in hub.bodies(method, route, SECRET):
                status, text = await call(app, method, path, OWNER, body)
                hub.learn(path, text)
                if status < 300:
                    break
    from agents.core.channels.gateway import Gateway

    gateway = Gateway(orch.channel_handler, inbox_store=orch.channel_inbox)
    await gateway.route(SECRET, "voice")
    await gateway.route(SECRET, "telegram", sender="5", chat_id=5, chat_type="private")


async def ask_all(hub, methods, headers, text, *, but=(), once=False):
    """Every route of *methods* that is not in *but*, as *headers*: the answers that have the
    owner's sentence, the pages that have the shared one, and how each route answered."""
    shown, shared, answered = {}, set(), {}
    for (method, _path), route in hub.routes:
        if method not in methods or (method, route.path) in but:
            continue
        bodies = hub.bodies(method, route, text) if method != "GET" else [None]
        ways = itertools.product(hub.paths(route), bodies, hub.queries(method, route, "spare"))
        for path, body, query in itertools.islice(ways, 1 if once else None):
            statuses = answered.setdefault((method, route.path), set())
            if 401 not in statuses:                       # the door is shut, whatever is behind it
                status, answer = await call(hub.app, method, path, headers, body, query)
                statuses.add(status)
                if headers is OWNER:
                    hub.learn(path, answer)
                if shows(answer):
                    shown.setdefault(f"{method} {route.path}", (path, answer))
                if shows(answer, "red gate"):
                    shared.add(route.path)
    return shown, shared, answered


async def mcp(hub, headers, method, params=None):
    status, text = await call(hub.app, "POST", "/api/mcp/server/rpc", headers, {
        "jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})
    assert status == 200, text
    return json.loads(text)["result"]


async def ask_tools(hub, headers):
    """Every tool this client is offered, with arguments that fit its schema."""
    tools = (await mcp(hub, headers, "tools/list"))["tools"]
    shown = {}
    for tool in tools:
        wanted = (tool.get("inputSchema") or {}).get("properties") or {}
        full = {key: hub._value(kind, "spare" if key in ("q", "query") else MILD, key) for key, kind in wanted.items()}
        strings = {key: value for key, value in full.items() if isinstance(value, str)}
        for args in [full] + ([strings] if strings != full else []):
            told = json.dumps(await mcp(hub, headers, "tools/call", {"name": tool["name"], "arguments": args}))
            if shows(told):
                shown[tool["name"]] = told
    return [tool["name"] for tool in tools], shown


async def sweep(web, seen_by_model, switches):
    from agents.core.commands import USER

    hub = Hub(web)
    out = SimpleNamespace(tools={})
    await seed(hub, web.orch)
    await web.orch.memory.flush_embeddings()
    sees, opens, _ = await ask_all(hub, {"GET"}, OWNER, SECRET)
    out.owner_sees = sorted(sees)
    out.owner_opens = sorted(opens)
    seen_by_model.clear()
    out.pages, shared, reads = await ask_all(hub, {"GET"}, GUEST, MILD)
    out.shared = sorted(shared)
    out.reads = {route[1]: sorted(statuses) for route, statuses in reads.items()}
    out.writes, _, writes = await ask_all(hub, {"POST", "PUT", "PATCH"}, GUEST, MILD)
    out.statuses = {" ".join(route): sorted(statuses) for route, statuses in writes.items()}
    for name in sorted(name for name, one in web.orch.commands._commands.items() if one.tier == USER):
        for words in ("", " spare", f" {hub.home}"):
            _status, answer = await call(hub.app, "POST", "/chat", GUEST, {"message": f"/{name}{words}"})
            if shows(answer):
                out.writes[f"POST /chat with /{name}{words}"] = ("/chat", answer)
    _status, match = await call(hub.app, "POST", "/api/arena/run", GUEST, {
        "query": MILD, "candidates": {"one": "yellow", "two": "green"}})
    out.own_match = await call(hub.app, "GET", f"/api/arena/match/{json.loads(match)['match']['id']}", GUEST)
    out.children = await call(hub.app, "GET", "/api/subagents", GUEST)
    # What those calls left to be read. A door that was shut to them still is.
    later, _, _ = await ask_all(hub, {"GET"}, GUEST, MILD, once=True,
                                but={route for route, statuses in reads.items() if statuses <= {401, 403}})
    out.pages |= later
    out.tools["an MCP client on the user token"] = await ask_tools(hub, GUEST)
    out.owner_tool = json.dumps(await mcp(hub, OWNER, "tools/call", {
        "name": "route_memory_search", "arguments": {"q": "spare"}}))
    switches["mcp.oauth_required"] = True
    signed = web._get_mcp_rs().issue_token("a-friend", "http://hub.test/api/mcp/server", ["mcp"])
    out.tools["an MCP client with a signed-in friend's token"] = await ask_tools(
        hub, {"Authorization": f"Bearer {signed}"})
    out.questions, out.told_the_model = len(seen_by_model), [prompt for prompt in seen_by_model if shows(prompt)]
    return vars(out)


def main(home, answers):
    """The sweep, in the process that :func:`swept` starts for it."""
    import pytest_socket

    from tests import conftest  # noqa: F401 - a data folder of this process alone

    pytest_socket.socket_allow_hosts(["127.0.0.1", "::1", "localhost"])
    os.environ.update({"JARVIS_ADMIN_TOKEN": OWNER["X-Admin-Token"], "JARVIS_USER_TOKEN": GUEST["X-User-Token"],
                       "JARVIS_MCP_ROUTE_TOOLS": "1", "JARVIS_MCP_MUTATING_TOOLS": "1", "JARVIS_COMPANY_MODE": "1",
                       "JARVIS_BINARY_ARTIFACTS": "1", "JARVIS_MEDIA_CATALOG": "1", "JARVIS_PASSIVE_CAPTURE": "1",
                       "JARVIS_OS_VAULT_PATH": str(Path(home) / "vault")})
    (Path(home) / "vault").mkdir()
    (Path(home) / "vault" / "Picnic.md").write_text(f"# Picnic\n\n{OPEN}\n", encoding="utf-8")
    from fastapi.testclient import TestClient

    from agents import web
    from agents.core import codeintel
    from agents.core.llm.base import OllamaBackend
    from agents.core.memory import manager
    from agents.core.sandbox import Sandbox

    os.chdir(home)
    Sandbox._check_docker = lambda _self: False
    codeintel.PROJECT_ROOT = Path(home)                            # reading this whole repository takes 12 s
    seen = []

    async def embed(self, text):
        near = 1.0 if "spare" in text or "red gate" in text else 0.0    # what the owner said, and a question
        return [near, 1.0 - near] + [0.01] * (self.vectors.dimension - 2)

    class Written(OllamaBackend):
        """The one stand-in: a model that writes down what it was asked, and says the owner's
        sentence whenever it is in there."""

        async def generate(self, *args, **kwargs):
            asked = repr((args, kwargs))
            seen.append(asked)
            said = SECRET if shows(asked) else "Noted."
            return json.dumps({"entities": [], "relations": [], "lessons": [said]}) if '"lessons"' in asked else said

        async def generate_stream(self, *args, on_token=None, **kwargs):
            answer = await self.generate(*args, **kwargs)
            if on_token is not None:
                await on_token(answer)
            return answer

    manager.MemoryManager.embed = embed
    with TestClient(web.app) as client:
        orch = web.orch
        local = object.__new__(Written)
        local.base_url, local.reasoning_models = "http://127.0.0.1:11434", set()
        orch.llm_router._ollama_backend = local
        orch.llm_router.select_backend = lambda _agent, _text: (local, "", "local")
        orch.memory.embed_turns = True
        orch._telegram_owner_settings = lambda: {"autonomy.owner_chat_id": "5", "autonomy.owner_user_ids": ["5"]}
        switches = {"mcp.server_enabled": True, "mcp.oauth_required": False, "memory.recall_enabled": True,
                    "llm.tool_loop_enabled": False}
        real = orch.get_setting
        orch.get_setting = lambda key, default=None: switches.get(key, real(key, default))
        found = client.portal.call(sweep, web, seen, switches)
    Path(answers).write_text(json.dumps(found), encoding="utf-8")


@pytest.fixture(scope="module")
def swept(tmp_path_factory):
    home = tmp_path_factory.mktemp("h435-sweep")
    answers = home / "answers.json"
    (home / "hub").mkdir()
    done = subprocess.run([sys.executable, "-m", "tests.test_h435_guest_sweep", str(home / "hub"), str(answers)],
                          cwd=ROOT, capture_output=True, timeout=220, check=False)
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")[-4000:]
    return SimpleNamespace(**json.loads(answers.read_text(encoding="utf-8")))


def around(answer):
    text = plain(answer)
    at = max(0, text.find("blue pot") - 160)
    return text[at:at + 200]


def test_no_page_shows_a_guest_what_the_owner_said(swept):
    leaks = [f"{route} ({path}): {around(answer)}" for route, (path, answer)
             in sorted({**swept.pages, **swept.writes}.items()) if not route.startswith(ROOMS)]
    assert not leaks, "\n".join(leaks)


def test_no_tool_tells_a_client_that_is_not_the_owner_what_the_owner_said(swept):
    for client, (offered, told) in swept.tools.items():
        assert {"ask_jarvis", "route_memory_search", "route_dashboard", "route_memory_remember"} <= set(offered), client
        assert {tool: around(answer) for tool, answer in told.items()} == {}, client


def test_nothing_a_guest_or_a_client_starts_puts_the_owners_words_before_the_model(swept):
    assert swept.questions > 20
    assert [around(prompt) for prompt in swept.told_the_model] == []


def test_a_guest_can_neither_start_a_reflection_nor_answer_in_the_channel_inbox(swept):
    assert swept.statuses["POST /api/reflection/run"] == [403]
    assert swept.statuses["POST /api/channels/inbox/{thread_id}/reply"] == [403]


def test_a_guest_can_neither_run_nor_make_an_eval_of_the_owners_words_nor_run_their_workflow(swept):
    """The dataset, the review item and the workflow are named as the owner named them."""
    for route in ("/api/eval/datasets/run", "/api/review/{item_id}/dataset", "/api/workflows/run"):
        assert swept.statuses[f"POST {route}"] == [403], route


def test_what_is_blank_for_a_guest_is_only_the_owners_words(swept):
    status, text = swept.children
    rows = json.loads(text)["spawns"]
    assert status == 200 and rows and {row["task"] for row in rows} == {""}
    assert {row["status"] for row in rows} == {"done"} and all(row["created_at"] and row["id"] for row in rows)
    status, text = swept.own_match                       # a guest's own question and its answers
    assert status == 200 and json.loads(text)["query"] == MILD and "yellow" in text
    assert shows(swept.owner_tool)                       # the owner's client finds it with the same tool


def test_the_owner_filed_the_sentence_where_the_guest_looked(swept):
    """A page that was never told anything proves nothing."""
    assert {f"GET {path}" for path in (
        "/memory", "/sessions", "/sessions/{session_id}/view", "/tasks", "/api/actions", "/api/actions/pending",
        "/api/agents/{agent_id}/history", "/api/arena/match/{match_id}", "/api/channels/inbox/{thread_id}",
        "/api/dashboard/today", "/api/jobs", "/api/missions", "/api/missions/{mission_id}", "/api/company/runs",
        "/api/company/runs/{run_id}", "/api/company/waiting", "/api/report/today", "/api/capture",
        "/api/capture/export", "/api/canvas", "/api/canvas/pointers", "/api/security/audit/intent", "/api/media/catalog",
        "/api/market/watchlist/saved", "/api/memory/search", "/api/pets/hatch/jobs/{job_id}",
        "/api/reflection/status", "/api/review/queue", "/api/subagents", "/api/subagents/{spawn_id}/result",
        "/api/skills/bundles", "/api/skills/bundles/{name}",
        "/api/swarm/summary", "/api/traces", "/api/traces/{trace_id}", "/api/webhooks", "/api/workflows",
        "/api/workflows/traces")} <= set(swept.owner_sees)


def test_every_page_a_guest_can_open_was_filled_by_the_owner_or_has_a_reason_to_be_silent(swept):
    """A store the sweep never reached looks like one that keeps quiet, so none may go unnoticed."""
    open_to_guests = {path for path, statuses in swept.reads.items() if not set(statuses) <= {401, 403}}
    filled = {route.removeprefix("GET ") for route in swept.owner_sees} | set(swept.owner_opens)
    named = {path for paths in SILENT.values() for path in paths.split()}
    unexplained = {path for path in open_to_guests - filled - named
                   if not any(one.endswith("*") and path.startswith(one[:-1]) for one in named)}
    assert unexplained == set()
    assert {path for path in named if "*" not in path} <= set(swept.reads), "a reason for a page that is gone"


@pytest.mark.parametrize("named", SHARED)
def test_the_pages_the_guide_calls_shared_are_the_ones_a_guest_reads(swept, named):
    assert any(route.startswith(SHARED[named][0]) for route in swept.shared)
    guide = (ROOT / "docs" / "USER_GUIDE.md").read_text(encoding="utf-8")
    assert named in " ".join(guide.split("**Shared pages.**")[1].split("\n- ")[0].lower().split())


if __name__ == "__main__":
    main(*sys.argv[1:])
