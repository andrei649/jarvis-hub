"""H585 — tool search over a large catalog: prompt size, discovery, required tools.

Owner side: with hundreds of MCP tools attached, a turn sends the built-in tools plus a
bounded bridge instead of every schema, and the model still finds the tool it needs —
by its name, by the words of its name, or by a plain request such as "purge the cache of
a zone". An API-derived server describes its tools tersely ("Purge zone."), so a word
like "the" or "of" can be the rarest word such a catalog knows; it must not decide what
the search returns.

Required side: however tight the budget, every built-in tool is still sent directly with
its full schema, the bridge is always there, and no deferred tool becomes unreachable.
Without deferral the same catalog cannot even be sent to a small model.
"""

import json
import math
import sys
from pathlib import Path

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

import pytest  # noqa: E402

from agents.core.agent_runtime import AgentToolRuntime  # noqa: E402
from agents.core.kernel import plan_mode  # noqa: E402
from agents.core.llm.tool_protocol import ToolCall, ToolTurn  # noqa: E402
from agents.core.mcp.model_bridge import _description as mcp_description  # noqa: E402
from agents.core.security.quarantine import split_fenced_tool_result  # noqa: E402
from agents.core.tool_loop_result import ToolLoopExitReason  # noqa: E402
from agents.core.tool_rpc import ToolRPCServer  # noqa: E402
from agents.core.tool_search import (  # noqa: E402
    DEFAULT_SEARCH_LIMIT,
    TOOL_CALL_NAME,
    TOOL_DESCRIBE_NAME,
    TOOL_SEARCH_NAME,
    Disclosure,
    ToolCatalog,
    ToolSearchConfig,
    lookup,
    offer_specs,
    plan_disclosure,
    unwrap_call,
)

AUTO = ToolSearchConfig.from_raw({"mode": "auto"})
OFF = ToolSearchConfig.from_raw({"mode": "off"})

_VERBS = ("create", "list", "get", "update", "delete", "purge", "export", "import", "enable",
          "disable", "rotate", "validate", "rename", "move", "archive", "restore", "audit",
          "describe", "tag", "untag", "lock", "unlock", "snapshot", "rollback", "migrate")
_RESOURCES = ("dns_record", "zone", "worker_script", "kv_namespace", "r2_bucket", "d1_database",
              "queue", "pages_project", "waf_rule", "ruleset", "tunnel", "access_app",
              "stream_video", "image", "vectorize_index", "load_balancer", "certificate",
              "firewall_rule", "page_rule", "rate_limit", "email_route", "logpush_job",
              "healthcheck", "custom_hostname")
#: Small servers whose descriptions read like prose.
_PROSE = {
    "github": (("create_issue", "Create a new issue in a GitHub repository."),
               ("list_issues", "List the issues of a repository, newest first."),
               ("create_pull_request", "Open a pull request from a branch."),
               ("merge_pull_request", "Merge an open pull request."),
               ("search_code", "Search code across repositories."),
               ("get_file_contents", "Read a file from a repository branch.")),
    "slack": (("post_message", "Post a message to a Slack channel."),
              ("list_channels", "List the channels in the workspace."),
              ("add_reaction", "Add an emoji reaction to a message.")),
    "linear": (("create_ticket", "Create a ticket in a Linear team."),
               ("set_priority", "Set the priority of a Linear ticket.")),
    "gdrive": (("search_files", "Search files in Google Drive by name or text."),
               ("download_file", "Download a file's content from Google Drive.")),
}
#: Plain requests a model writes, and the one tool each one means.
_REQUESTS = {
    "purge the cache of a zone": "mcp__cloudflare__purge_zone",
    "list all the DNS records in my zone": "mcp__cloudflare__list_dns_record",
    "create a DNS record with priority 10": "mcp__cloudflare__create_dns_record",
    "delete the worker script": "mcp__cloudflare__delete_worker_script",
    "rotate the certificate for my site": "mcp__cloudflare__rotate_certificate",
    "take a snapshot of the d1 database": "mcp__cloudflare__snapshot_d1_database",
    "export the waf rules": "mcp__cloudflare__export_waf_rule",
    "send a message to the team channel": "mcp__slack__post_message",
    "set the priority of a ticket": "mcp__linear__set_priority",
    "create a github issue": "mcp__github__create_issue",
}


def _api_schema(resource):
    return {"type": "object", "required": ["account_id"], "properties": {
        "account_id": {"type": "string", "description": "Account identifier."},
        f"{resource}_id": {"type": "string", "description": "Identifier of the object."},
        "body": {"type": "object", "description": "Request body, as the API documents it."}}}


def _catalog(server="cloudflare"):
    """600 terse API tools (as an OpenAPI-derived server lists them) and 13 prose ones."""
    rows = []
    for resource in _RESOURCES:
        for verb in _VERBS:
            tool = f"{verb}_{resource}"
            rows.append({"name": f"mcp__{server}__{tool}", "gated": verb not in ("list", "get"),
                         "untrusted_output": True, "input_schema": _api_schema(resource),
                         "description": mcp_description({
                             "qualified_name": f"{server}.{tool}",
                             "description": f"{verb.capitalize()} {resource.replace('_', ' ')}."})})
    for name, tools in _PROSE.items():
        for tool, text in tools:
            rows.append({"name": f"mcp__{name}__{tool}", "gated": True, "untrusted_output": True,
                         "input_schema": {"type": "object", "properties": {
                             "target": {"type": "string"}, "text": {"type": "string"}}},
                         "description": mcp_description({"qualified_name": f"{name}.{tool}",
                                                         "description": text})})
    return rows


def _mcp_row(server, tool, text):
    """One more MCP tool, described as the bridge registers it."""
    return {"name": f"mcp__{server}__{tool}", "gated": True, "input_schema": {},
            "description": mcp_description({"qualified_name": f"{server}.{tool}", "description": text})}


def _core():
    """Built-in tools with real-sized schemas: the set that must never be deferred."""
    def row(name, text, props):
        return {"name": name, "gated": False, "description": text, "input_schema": {
            "type": "object", "required": [props[0]],
            "properties": {p: {"type": "string", "description": f"The {p.replace('_', ' ')}."}
                           for p in props}}}

    return [row("file_read", "Read a text file from the workspace.", ["path", "offset", "limit"]),
            row("file_write", "Write a text file in the workspace.", ["path", "content", "mode"]),
            row("terminal_run", "Run a shell command in the sandbox.", ["command", "cwd", "timeout"]),
            row("web_search", "Search the web and return result links.", ["query", "count"]),
            row("memory", "Keep or recall a fact about the owner.", ["action", "text"]),
            row("todo", "Track the steps of the current task.", ["action", "item", "status"])]


def _tokens(specs):
    """The provider tool array's size as the deferral budget counts it: JSON chars / 4 (not the
    agent loop's own ``estimate_tokens``)."""
    return math.ceil(len(json.dumps([spec.as_openai() for spec in specs], ensure_ascii=False)) / 4)


def _call(name, arguments, call_id="c1"):
    return ToolCall(id=call_id, name=name, raw_arguments=json.dumps(arguments), arguments=arguments)


def _search(disclosure, query, limit=None):
    args = {"query": query} if limit is None else {"query": query, "limit": limit}
    answer = lookup(_call(TOOL_SEARCH_NAME, args), disclosure)
    assert answer["ok"], answer
    return answer["result"]


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("JARVIS_ACTION_KERNEL", raising=False)
    previous = plan_mode.set_default_store(plan_mode.PlanModeStore(tmp_path / "plan_mode.json"))
    yield
    plan_mode.set_default_store(previous)


# ── prompt size ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("window", [8192, 32_000, 200_000])
def test_prompt_size_stays_within_core_bridge_and_budget_as_the_catalog_grows(window):
    core = _core()
    core_tokens = _tokens(offer_specs(plan_disclosure(core, OFF)))
    budget = AUTO.budget(window)
    measured = {}
    for servers in (("cloudflare",), ("cloudflare", "eu"), ("cloudflare", "eu", "us", "asia")):
        catalog = [row for server in servers for row in _catalog(server)]
        rows = [*core, *catalog]
        direct = _tokens(offer_specs(plan_disclosure(rows, OFF)))
        disclosure = plan_disclosure(rows, AUTO, window_tokens=window)
        sent = offer_specs(disclosure)
        bridge_alone = _tokens(offer_specs(Disclosure(tier=disclosure.tier, core=(),
                                                      deferred=disclosure.deferred)))
        assert disclosure.active and len(disclosure.deferred) == len(catalog)
        # The listing in tool_search's description fits the budget (chars / 4) ...
        assert math.ceil(len(disclosure.listing) / 4) <= budget
        # ... so the whole array is the built-in tools, the bridge, and at most the
        # budget (a tenth more for the JSON escaping of the listing's line breaks).
        assert _tokens(sent) <= core_tokens + bridge_alone + budget + math.ceil(budget / 10)
        measured[len(catalog)] = (_tokens(sent), direct)
    sizes = sorted(measured)
    # Offer rows: the 13 prose tools repeat per server, so these are 613, 1,213 and 2,413
    # distinct tool names.
    assert sizes == [613, 1226, 2452]
    # The catalog grows four times; what is sent grows by at most the budget (the listing
    # fills it), not with the catalog (measured at 32K and 200K: 1,174 to 1,887 tokens).
    assert measured[sizes[-1]][0] - measured[sizes[0]][0] <= budget
    assert measured[sizes[-1]][1] > 3 * measured[sizes[0]][1]
    # Sent directly, 613 schemas cost about 79,000 tokens; behind the bridge the whole
    # array costs under 4 % of that (measured: about 1,200 tokens).
    for sent_tokens, direct_tokens in measured.values():
        assert sent_tokens * 25 < direct_tokens


# ── discovery ─────────────────────────────────────────────────────────────────


def test_every_tool_of_a_large_catalog_is_found_by_name_described_and_callable():
    catalog = _catalog()
    disclosure = plan_disclosure([*_core(), *catalog], AUTO, window_tokens=8192)
    assert disclosure.active
    for row in catalog:
        name = row["name"]
        assert _search(disclosure, name)["matches"][0]["name"] == name
        described = lookup(_call(TOOL_DESCRIBE_NAME, {"name": name}), disclosure)
        assert described["ok"] and described["result"]["name"] == name
        assert set(described["result"]["input_schema"]["properties"]) == \
               set(row["input_schema"]["properties"])
        unwrapped = unwrap_call(_call(TOOL_CALL_NAME, {"name": name, "arguments": {"target": "x"}}),
                                disclosure)
        assert (unwrapped.name, unwrapped.arguments, unwrapped.parse_error) == (name, {"target": "x"}, None)


def test_an_exact_name_comes_first_even_where_its_words_rank_another_tool_higher():
    """In the catalog above BM25 alone already ranks each unique name first, so the
    exact-name rule is pinned here: a short sibling scores higher on the name's own words,
    and the tool named exactly still comes first."""
    long = ("Purge every cached object of the operations account once the account, the region, "
            "the retention window and the audit trail the request names are confirmed.")
    pair = [_mcp_row("ops", "purge", long), _mcp_row("ops", "purge_all", "Purge all purge targets.")]
    disclosure = plan_disclosure([*_core(), *_catalog(), *pair], AUTO, window_tokens=8192)
    by_words = [match["name"] for match in _search(disclosure, "mcp ops purge")["matches"]]
    assert by_words[:2] == ["mcp__ops__purge_all", "mcp__ops__purge"]
    by_name = [match["name"] for match in _search(disclosure, "mcp__ops__purge")["matches"]]
    assert by_name[:2] == ["mcp__ops__purge", "mcp__ops__purge_all"]


def test_every_tool_of_a_large_catalog_is_found_by_the_words_of_its_name():
    catalog = _catalog()
    disclosure = plan_disclosure([*_core(), *catalog], AUTO, window_tokens=8192)
    missed = []
    for row in catalog:
        words = row["name"].rsplit("__", 1)[1].replace("_", " ")
        found = [match["name"] for match in _search(disclosure, words)["matches"]]
        if row["name"] not in found:
            missed.append((words, found))
    assert missed == []


def test_plain_requests_find_their_tool_among_hundreds():
    disclosure = plan_disclosure([*_core(), *_catalog()], AUTO, window_tokens=8192)
    found = {request: [match["name"] for match in _search(disclosure, request)["matches"]]
             for request in _REQUESTS}
    assert all(len(names) <= DEFAULT_SEARCH_LIMIT for names in found.values())
    missed = {request: names for request, names in found.items() if _REQUESTS[request] not in names}
    assert missed == {}
    # Each request's own tool comes first: it matches more of the request than any other.
    assert {request: names[0] for request, names in found.items()} == _REQUESTS


def test_a_request_no_tool_serves_gets_the_retry_hint_not_tools_sharing_only_small_words():
    """Requests whose content words no tool carries: only function words ("the", "for")
    are shared, and those never decide. A request sharing any content word with some tool
    gets that tool instead ("book a table for the team meeting" returns the Linear
    create_ticket tool, whose description names a team)."""
    disclosure = plan_disclosure([*_core(), *_catalog()], AUTO, window_tokens=8192)
    for request in ("translate this sentence to french", "what will the weather be for us"):
        result = _search(disclosure, request, limit=25)
        assert result["matches"] == [], (request, result["matches"])
        assert "hint" in result


def test_particles_still_tell_sibling_tools_apart():
    """Small words that name what a tool does (on, off, up, down, in, out) still decide."""
    siblings = (("hass", "turn_on", "Turn on a light or a switch."),
                ("hass", "turn_off", "Turn off a light or a switch."),
                ("hass", "volume_up", "Raise the speaker volume."),
                ("hass", "volume_down", "Lower the speaker volume."),
                ("auth", "sign_in", "Sign in to the service."),
                ("auth", "sign_out", "Sign out of the service."))
    rows = [*_catalog(), *({"name": f"mcp__{server}__{tool}", "gated": True, "input_schema": {},
                            "description": mcp_description({"qualified_name": f"{server}.{tool}",
                                                            "description": text})}
                           for server, tool, text in siblings)]
    disclosure = plan_disclosure(rows, AUTO, window_tokens=8192)
    for request, tool in (("turn off the kitchen light", "mcp__hass__turn_off"),
                          ("turn on the light", "mcp__hass__turn_on"),
                          ("turn the volume up", "mcp__hass__volume_up"),
                          ("turn the volume down", "mcp__hass__volume_down"),
                          ("sign in to my account", "mcp__auth__sign_in"),
                          ("sign out", "mcp__auth__sign_out")):
        assert _search(disclosure, request)["matches"][0]["name"] == tool, request


def test_the_rarest_word_filters_unless_a_tool_without_it_covers_strictly_more():
    """``ToolCatalog.search``'s gate, as its docstring states it. "area" is the rarest word
    of the request the catalog knows, and only list_channels carries it. While
    list_zone covers as many of the request's known words (list, zone) as list_channels
    does (list, area), the gate still filters and list_channels alone comes back. Once
    list_zone covers strictly more (its description names records), the gate yields and
    list_zone comes first."""
    others = [_mcp_row("s", "list_channels", "List the channels in the area."),
              _mcp_row("s", "get_zone", "Get zone."), _mcp_row("s", "delete_zone", "Delete zone."),
              _mcp_row("s", "list_queue", "List queue."), _mcp_row("s", "get_queue", "Get queue.")]

    def found(description):
        catalog = ToolCatalog([*others, _mcp_row("s", "list_zone", description)])
        return [entry.name for entry in catalog.search("list the records in my area zone", 25)]

    assert found("List zone.") == ["mcp__s__list_channels"]
    yielded = found("List zone records.")
    assert yielded[0] == "mcp__s__list_zone" and "mcp__s__list_channels" in yielded


@pytest.mark.parametrize("sentence", [
    "{verb} the {thing}s in my account",
    "I need to {verb} a {thing} for this site",
    "please {verb} my {thing}",
    "{verb} all of the {thing}s on the zone",
    "can you {verb} the {thing} that we use",
])
def test_every_api_tool_comes_first_for_a_plain_sentence_about_it(sentence):
    """The discovery rate over a whole catalog, not over chosen requests: each of the 600
    API tools is asked for in five everyday sentences, in the singular and the plural."""
    catalog = ToolCatalog(_catalog())
    missed = {}
    for resource in _RESOURCES:
        for verb in _VERBS:
            request = sentence.format(verb=verb, thing=resource.replace("_", " "))
            first = [entry.name for entry in catalog.search(request)][:1]
            if first != [f"mcp__cloudflare__{verb}_{resource}"]:
                missed[request] = first
    assert missed == {}


def test_small_words_plurals_and_swapped_verbs_do_not_hide_the_tool():
    """Requests that used to return another tool, or none: a small word decided ("in" is
    only in list_channels' description), "zones" and "zone" were two words, or the tool's
    author wrote another verb. A small word still counts where a tool's name uses it."""
    rows = [*_catalog(), _mcp_row("github", "get_me", "Get my own user profile."),
            _mcp_row("hass", "turn_on", "Turn on a light or a switch.")]
    catalog = ToolCatalog(rows)
    expected = {
        "list my zones": "mcp__cloudflare__list_zone",
        "list the queues in my account": "mcp__cloudflare__list_queue",
        "get the images in my account": "mcp__cloudflare__get_image",
        "show all certificates": "mcp__cloudflare__get_certificate",
        "add a DNS record": "mcp__cloudflare__create_dns_record",
        "remove a worker script": "mcp__cloudflare__delete_worker_script",
        "change the dns record": "mcp__cloudflare__update_dns_record",
        "find files about the budget in drive": "mcp__gdrive__search_files",
        "show me my profile on github": "mcp__github__get_me",
        "get me the zones": "mcp__cloudflare__get_zone",
    }
    found = {request: [entry.name for entry in catalog.search(request)][:1] for request in expected}
    assert found == {request: [name] for request, name in expected.items()}


# ── required tools under pressure ─────────────────────────────────────────────


@pytest.mark.parametrize("config, window", [
    ({"mode": "auto"}, None),                       # 4000 tokens
    ({"mode": "auto"}, 32_000),                     # 1600
    ({"mode": "auto"}, 8192),                       # 409
    ({"mode": "auto"}, 2000),                       # 100
    ({"mode": "auto", "threshold_pct": 0}, 8192),   # 0: no listing at all
])
def test_built_in_tools_and_the_bridge_survive_every_budget(config, window):
    core, catalog = _core(), _catalog()
    rows = [*core, *catalog]
    disclosure = plan_disclosure(rows, ToolSearchConfig.from_raw(config), window_tokens=window)
    sent = offer_specs(disclosure)
    direct = {spec.name: spec for spec in offer_specs(plan_disclosure(rows, OFF))}
    # Every built-in tool is sent exactly as it would be without tool search.
    assert sent[:len(core)] == [direct[row["name"]] for row in core]
    assert [spec.name for spec in sent[len(core):]] == [TOOL_SEARCH_NAME, TOOL_DESCRIBE_NAME,
                                                        TOOL_CALL_NAME]
    assert not any(spec.name.startswith("mcp__") for spec in sent)
    # Nothing deferred is out of reach, whatever the listing could still show.
    assert disclosure.catalog is not None and set(disclosure.catalog.names()) == \
           {row["name"] for row in catalog}
    for row in catalog[::37] + catalog[-13:]:
        assert _search(disclosure, row["name"])["matches"][0]["name"] == row["name"]


class _SmallModel:
    """A tool-capable backend whose model has an 8K window."""

    supports_tools = True

    def __init__(self, turns):
        self.turns = list(turns)
        self.calls = []

    def context_window(self, _model):
        return 8192

    async def generate_tool_turn(self, **kwargs):
        self.calls.append({**kwargs, "messages": [dict(m) for m in kwargs["messages"]]})
        return self.turns.pop(0)


def _server(record):
    server = ToolRPCServer(enqueue=lambda *a, **k: 1)

    async def echo(args):
        record.setdefault("ran", []).append(("echo", dict(args)))
        return {"echo": args.get("value")}

    def api(name):
        async def handler(args):
            record.setdefault("ran", []).append((name, dict(args)))
            return {"done": name}
        return handler

    server.register_tool("echo", echo, description="Echo one value.", risk="read_only",
                         input_schema={"type": "object", "properties": {"value": {"type": "string"}}})
    server.register_tool("time", echo, description="The current time.", risk="read_only")
    for row in _catalog():
        server.register_tool(row["name"], api(row["name"]), untrusted_output=True, risk="read_only",
                             description=row["description"], input_schema=row["input_schema"])
    return server


async def _run(tool_search, turns, record):
    server = _server(record)
    runtime = AgentToolRuntime(server, enabled=lambda: True, tool_search=lambda: tool_search)
    backend = _SmallModel(turns)
    events = []

    async def sink(event):
        events.append(event)

    result = await runtime.run_result(agent_id="jarvis", backend=backend, model="local-model",
                                      prompt="purge the zone cache", system="You are Nerva.",
                                      max_tokens=256, temperature=0.0, event_sink=sink)
    return result, backend, events, server


async def test_a_small_model_gets_the_built_ins_and_reaches_a_deep_tool_by_a_plain_request():
    target = "mcp__cloudflare__purge_zone"
    record = {}
    turns = [
        ToolTurn(tool_calls=(_call(TOOL_SEARCH_NAME, {"query": "purge the cache of a zone"}),),
                 finish_reason="tool_calls"),
        ToolTurn(tool_calls=(_call(TOOL_CALL_NAME, {"name": target,
                                                    "arguments": {"account_id": "a1", "zone_id": "z1"}}),
                             _call("echo", {"value": "purged"}, "c2")),
                 finish_reason="tool_calls"),
        ToolTurn(content="Purged.", finish_reason="stop"),
    ]
    result, backend, events, server = await _run({"mode": "auto"}, turns, record)
    assert result.reply == "Purged."
    sent = backend.calls[0]["tools"]
    assert [spec.name for spec in sent] == ["echo", "time", TOOL_SEARCH_NAME, TOOL_DESCRIBE_NAME,
                                            TOOL_CALL_NAME]
    rows = server.tools()
    by_name = {row["name"]: row for row in rows}
    for spec in sent[:2]:
        assert (spec.description, spec.input_schema) == (by_name[spec.name]["description"],
                                                         by_name[spec.name]["input_schema"])
    disclosed = next(e for e in events if e.get("event") == "tool_disclosure")
    assert disclosed["deferred"] == len(rows) - 2 == 613
    # Measured on the wire: the 615 schemas cost about 79,000 tokens, more than the
    # model's whole window; sent, the array costs about 740, its listing within the
    # 5 % budget of the 8K window.
    listing = sent[2].description.partition("\n")[2]
    assert listing and math.ceil(len(listing) / 4) <= AUTO.budget(8192)
    assert _tokens(sent) * 25 < _tokens(offer_specs(plan_disclosure(rows, OFF)))
    found_message = backend.calls[1]["messages"][-1]["content"]
    found = json.loads(split_fenced_tool_result(found_message)[1])
    assert found["result"]["matches"][0]["name"] == target
    assert sorted(record["ran"], key=lambda ran: ran[0]) == [
        ("echo", {"value": "purged"}), (target, {"account_id": "a1", "zone_id": "z1"})]


async def test_without_deferral_the_same_catalog_cannot_reach_a_small_model():
    record = {}
    result, backend, _events, _server_ = await _run({"mode": "off"}, [
        ToolTurn(content="never asked", finish_reason="stop")], record)
    assert result.exit_reason == ToolLoopExitReason.CONTEXT_REFUSED
    assert backend.calls == [] and record == {}
