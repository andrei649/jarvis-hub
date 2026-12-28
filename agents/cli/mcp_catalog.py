"""``nerva mcp`` — the MCP server catalog and sign-in from the terminal (G9: H549, H550, H692).

* ``nerva mcp catalog [--search Q]`` lists the reviewed servers the hub can install
  (``GET /api/admin/mcp/catalog``).
* ``nerva mcp install <name>`` asks the hub for the install plan, prints exactly what would
  run, asks the owner to confirm (``--yes`` is that confirmation for a script) and reads each
  secret the plan names from the terminal without echo (or one line each from stdin). The hub
  then starts the server to list its tools (``POST /api/admin/mcp/catalog/reviews``), signing in
  first where the server needs it, and the owner chooses among them. Only that choice is
  installed; until then the hub saves nothing.
* ``nerva mcp add`` and ``nerva mcp choose`` (:mod:`.mcp_manage`) take the same way
  (:func:`choose_tools`) for a server the owner types and for an installed one.
* ``nerva mcp login <server>`` signs in to an OAuth-protected HTTP server when the browser is
  on this machine and the hub may be elsewhere (H692): a one-shot listener on this machine's
  loopback receives the browser's return and relays only its code and state, with the start's
  binding, to the hub, which alone redeems them. The listener closes on the first callback,
  on Ctrl-C or after five minutes.
"""

from __future__ import annotations

import argparse
import copy
import getpass
import hmac
import http.server
import json
import threading
import webbrowser
from contextlib import suppress
from urllib.parse import parse_qs, quote, urlsplit

CATALOG = "/api/admin/mcp/catalog"
REVIEWS = "/api/admin/mcp/reviews"
LOGIN_TIMEOUT = 300
#: The hub waits for the server's own connect timeout (at most 600 s).
LOOK_TIMEOUT = 660.0


def register_parser(verbs) -> None:
    mcp = verbs.add_parser("mcp", help="MCP servers: add, test, edit, connect, read failures, revoke, install (admin)")
    actions = mcp.add_subparsers(dest="mcp_action", required=True, metavar="action")
    catalog = actions.add_parser("catalog", help="list the reviewed MCP servers the hub can install")
    catalog.add_argument("--search", "-q", default="", help="words in the name, description or hosts")
    catalog.add_argument("--json", action="store_true")
    install = actions.add_parser("install", help="install one catalog server: shows what runs, asks first")
    install.add_argument("name", help="the catalog name (`nerva mcp catalog` lists them)")
    install.add_argument("--as", dest="server_name", default=None, help="install under another server name")
    install.add_argument("--input", action="append", default=[], metavar="NAME=VALUE",
                         help="a non-secret value the server declares (a server URL to type)")
    install.add_argument("--yes", action="store_true", help="confirm the plan without asking (you read it)")
    install.add_argument("--json", action="store_true")
    choice_flags(install)
    login = actions.add_parser("login", help="sign in to an OAuth MCP server through this machine's browser")
    login.add_argument("server", help="the server's name on the hub")
    login.add_argument("--port", type=int, default=0, help="loopback port for the browser's return (0: any)")
    login.add_argument("--no-browser", action="store_true", help="print the address instead of opening it")
    from .mcp_manage import register_actions

    register_actions(actions)


def choice_flags(parser) -> None:
    parser.add_argument("--tools", default=None, metavar="A,B",
                        help="the tools to take, by name, without asking")
    parser.add_argument("--trust", choices=("read-only", "full"), default=None,
                        help="full also allows tools the server does not mark read-only (they ask for approval)")


def _inputs(pairs: list[str]) -> dict[str, str]:
    out = {}
    for pair in pairs:
        name, sep, value = pair.partition("=")
        if not sep or not name.strip():
            raise argparse.ArgumentTypeError(f"--input takes NAME=VALUE, not {pair!r}")
        out[name.strip()] = value
    return out


def _clean(text, limit: int = 300) -> str:
    s = "".join(ch if ch.isprintable() else " " for ch in str(text or ""))
    return s[:limit]


def run(ns: argparse.Namespace, ctx) -> int:
    from .nerva import EXIT_FAILED, EXIT_OK

    action = ns.mcp_action
    client = ctx.client()
    if action == "catalog":
        reply = client.get(CATALOG + (f"?q={quote(ns.search)}" if ns.search else ""))
        if ns.json:
            ctx.dump(reply)
            return EXIT_OK
        rows = reply.get("entries") if isinstance(reply, dict) else None
        if not isinstance(rows, list):
            ctx.err.write("unexpected reply from the hub\n")
            return EXIT_FAILED
        ctx.say(f"MCP catalog @{_clean(str(reply.get('commit') or '')[:8], 8)}: "
                f"{len(rows)} of {reply.get('total')} shown")
        for row in rows:
            mark = "installed" if row.get("installed") else row.get("status")
            where = row.get("url") or row.get("command") or "(URL typed at install)"
            ctx.say(f"  {_clean(row.get('name'), 40):<20} {_clean(row.get('auth'), 8):<6} {_clean(mark, 16):<10} "
                    f"{_clean(where, 70)}")
            if row.get("description"):
                ctx.say(f"      {_clean(row.get('description'), 110)}")
        if not reply.get("http_client_enabled"):
            ctx.say("note: HTTP servers connect only once JARVIS_MCP_HTTP_CLIENT=1 is set on the hub")
        return EXIT_OK
    if action == "install":
        from .mcp_manage import in_its_words

        return in_its_words(lambda: _install(ns, ctx, client))
    if action == "login":
        from .mcp_manage import in_its_words

        return in_its_words(lambda: _login(ns, ctx, client))
    from . import mcp_manage

    if action in mcp_manage.ACTIONS:
        return mcp_manage.run(ns, ctx)
    raise argparse.ArgumentTypeError("unknown mcp action")


def _install(ns, ctx, client) -> int:
    from .nerva import EXIT_FAILED

    dump, ctx = ctx.dump, _words_apart(ns, ctx)
    body = {"name": ns.name, **({"server_name": ns.server_name} if ns.server_name else {})}
    values = _inputs(ns.input)
    if values:
        body["inputs"] = values
    reply = client.post(CATALOG + "/preview", body)
    plan = reply.get("plan") if isinstance(reply, dict) else None
    if not isinstance(plan, dict) or not plan.get("digest"):
        ctx.err.write("unexpected reply from the hub: no install plan\n")
        return EXIT_FAILED
    if plan.get("needs"):
        ctx.err.write("this server needs " + ", ".join(plan["needs"]) + ": pass --input NAME=VALUE\n")
        return EXIT_FAILED
    ctx.say(f"Install MCP server '{_clean(plan.get('name'), 64)}'"
            + (f" from the Hermes catalog @{_clean(str(plan.get('commit') or '')[:8], 8)}"
               if plan.get("origin") == "catalog" else " (not from the reviewed catalog)"))
    ctx.say(f"  will {_clean(plan.get('will_run'), 400)}")
    for key, value in (plan.get("env") or {}).items():
        ctx.say(f"  env {_clean(key, 64)}={_clean(value, 200)}")
    for spec in plan.get("secrets") or []:
        ctx.say(f"  secret {_clean(spec.get('name'), 64)}: {_clean(spec.get('prompt'), 120)} "
                "(stored encrypted on the hub, never in the config)")
    ctx.say(f"  trust: {_clean(plan.get('trust'), 20)}; starts {_clean(plan.get('starts'), 60)}")
    if plan.get("auth") == "oauth":
        ctx.say("  sign-in: OAuth in your browser, before its tools are listed")
    if plan.get("name_taken"):
        ctx.err.write("a server with this name exists and is never overwritten: use --as NAME\n")
        return EXIT_FAILED
    if plan.get("transport") == "streamable-http" and plan.get("http_client_enabled") is False:
        ctx.err.write("not installed: remote MCP servers are switched off on this hub. Set "
                      "JARVIS_MCP_HTTP_CLIENT=1 for the hub, restart it, then install it again\n")
        return EXIT_FAILED
    if not ns.yes:
        ctx.out.write("Start it and list its tools? [y/N] ")
        ctx.out.flush()
        if ctx.inp.readline().strip().lower() not in ("y", "yes"):
            ctx.say("not installed")
            return EXIT_FAILED
    secrets: dict[str, str] = {}
    for spec in plan.get("secrets") or []:
        name = str(spec.get("name"))
        prompt = f"{_clean(spec.get('prompt'), 120)} ({name}): "
        if getattr(ctx.inp, "isatty", lambda: False)():
            value = getpass.getpass(prompt)
        else:
            value = ctx.inp.readline().rstrip("\r\n")
        if value:
            secrets[name] = value
    body.update({"confirm": plan["digest"], **({"secrets": secrets} if secrets else {})})
    return choose_tools(ns, ctx, client, CATALOG + "/reviews", body, dump=dump)


def _words_apart(ns, ctx):
    """With ``--json`` only the hub's answer goes to standard output, the words to the other."""
    if getattr(ns, "json", False):
        ctx = copy.copy(ctx)
        ctx.out = ctx.err
    return ctx


def _review(reply) -> dict:
    review = reply.get("review") if isinstance(reply, dict) else None
    return review if isinstance(review, dict) and review.get("id") else {}


def _drop(client, review: dict) -> None:
    from .client import HubError

    with suppress(HubError):                     # it ends by itself when the hub is gone
        client.request("DELETE", f"{REVIEWS}/{quote(str(review['id']), safe='')}")


def choose_tools(ns, ctx, client, path: str, body: dict, *, dump=None) -> int:
    """Have the hub look at the server, show its tools, and install the ones the owner takes.
    Any other way out ends the review, so the hub keeps nothing of it."""
    from .nerva import EXIT_FAILED, EXIT_OK

    dump, ctx = dump or ctx.dump, _words_apart(ns, ctx)
    ctx.say("Starting it to list its tools (nothing is saved yet)...")
    review = _review(client.post(path, body, timeout=LOOK_TIMEOUT))
    if not review:
        ctx.err.write("unexpected reply from the hub: no review\n")
        return EXIT_FAILED
    installed, url = False, f"{REVIEWS}/{quote(str(review['id']), safe='')}"
    try:
        if review.get("state") == "sign_in":
            ctx.say(_clean((review.get("failure") or {}).get("message"), 300))
            if _login(argparse.Namespace(server=review["server"], port=0, no_browser=False), ctx, client) != EXIT_OK:
                return EXIT_FAILED
            review = _review(client.post(url + "/probe", {}, timeout=LOOK_TIMEOUT))
        trust = getattr(ns, "trust", None)
        if review.get("state") == "ready" and trust and trust != review.get("trust"):
            review = _review(client.post(url + "/probe", {"trust": trust}, timeout=LOOK_TIMEOUT))
        if review.get("state") != "ready":
            from .mcp_manage import show_failure

            ctx.err.write(f"'{_clean(review.get('server') or body.get('name'), 64)}' was not listed; nothing was saved\n")
            show_failure(ctx.err, review.get("failure"), review.get("output"))
            return EXIT_FAILED
        rows = review.get("tools") or []
        _list_tools(ctx, review, rows)
        picked = _picked(ns, ctx, rows)
        if picked is None:
            ctx.say("nothing was saved")
            return EXIT_FAILED
        done = client.post(url + "/install", {"listing": review["listing"], "tools": picked,
                                              "trust": review["trust"]}, timeout=LOOK_TIMEOUT)
        installed = True
    finally:
        if not installed:
            _drop(client, review or {"id": url.rsplit("/", 1)[-1]})
    if getattr(ns, "json", False):
        dump(done)
        return EXIT_OK
    ctx.say(_clean(done.get("message") if isinstance(done, dict) else done, 300))
    if isinstance(done, dict) and done.get("tools"):
        ctx.say(f"  tools: {_clean(', '.join(map(str, done['tools'])), 2000)}")
        ctx.say(f"  about {done.get('prompt_tokens')} tokens of each prompt")
    return EXIT_OK


def _list_tools(ctx, review: dict, rows: list[dict]) -> None:
    ctx.say(f"'{_clean(review.get('server'), 64)}' answered in {review.get('connect_ms')} ms and offers "
            f"{len(rows)} tool{'' if len(rows) == 1 else 's'} (trust: {_clean(review.get('trust'), 20)}):")
    for number, row in enumerate(rows, 1):
        if row.get("findings"):
            note = "refused by the scan: " + ", ".join(map(str, row["findings"]))
        elif row.get("read_only"):
            note = "marked read-only by the server"
        else:
            note = "may make changes" + ("" if row.get("callable") else "; not callable at this trust")
        ctx.say(f"  {number:>3} [{'x' if row.get('suggested') else ' '}] {_clean(row.get('name'), 200)}  "
                f"({note}; about {row.get('prompt_tokens')} tokens)")
        if row.get("description"):
            ctx.say(f"          {_clean(row.get('description'), 200)}")
    if review.get("tools_unusable"):
        ctx.say(f"  {review['tools_unusable']} more cannot be used: they ask for a header the MCP specification forbids")
    if review.get("holds_keys"):
        ctx.say("  this server receives real keys: " + _clean(", ".join(map(str, review["holds_keys"])), 300))


def _picked(ns, ctx, rows: list[dict]) -> list[str] | None:
    """The chosen names: ``--tools``, the marked ones (``--yes`` or Enter), or typed numbers."""
    marked = [str(row["name"]) for row in rows if row.get("suggested")]
    if getattr(ns, "tools", None) is not None:
        return [name.strip() for name in ns.tools.split(",") if name.strip()]
    if ns.yes:
        return marked
    ctx.out.write("Tools to take [Enter: the marked ones; numbers like 1,3-5; none; q: stop] ")
    ctx.out.flush()
    line = ctx.inp.readline()
    answer = line.strip().lower()
    if not line or answer in ("q", "quit"):
        return None
    if not answer:
        return marked
    if answer == "none":
        return []
    chosen: list[str] = []
    for part in answer.replace(" ", ",").split(","):
        if not part:
            continue
        first, _, last = part.partition("-")
        if not first.isdigit() or (last and not last.isdigit()) or not (
                1 <= int(first) <= int(last or first) <= len(rows)):
            ctx.err.write(f"'{_clean(part, 40)}' is not one of the numbers above\n")
            return None
        chosen += [str(row["name"]) for row in rows[int(first) - 1:int(last or first)]]
    return list(dict.fromkeys(chosen))


class _OneShot(http.server.BaseHTTPRequestHandler):
    """Receives one browser return on loopback; keeps only ``code``, ``state``, ``error`` and
    ``iss``. A request without the expected state (a probe, a stale tab, another site's page
    pointing at the port) is answered 400 and ignored: it does not end the login."""

    result: dict = {}
    done = threading.Event()
    expected = ""

    def do_GET(self):  # noqa: N802 - http.server API
        parts = urlsplit(self.path)
        if parts.path != "/callback":
            self.send_response(404)
            self.end_headers()
            return
        query = {k: v[0] for k, v in parse_qs(parts.query).items() if k in ("code", "state", "error", "iss")}
        expected = type(self).expected
        if not expected or not hmac.compare_digest(query.get("state", "").encode(), expected.encode()):
            self.send_response(400)
            self.end_headers()
            return
        type(self).result = query
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"<!doctype html><meta charset='utf-8'><title>Nerva</title>"
                         b"<p>Received. Return to the terminal; you can close this tab.</p>")
        type(self).done.set()

    def log_message(self, *args):  # the query holds a code: never logged
        return


#: The hub's refusals of a return address that neither the owner's document nor a registration names.
_NEEDS_THE_KNOWN_PORT = frozenset({"client_document_unusable", "client_registration_unavailable"})


def _login(ns, ctx, client) -> int:
    from .client import HubError
    from .nerva import EXIT_FAILED, EXIT_OK

    handler = type("OneShot", (_OneShot,), {"result": {}, "done": threading.Event(), "expected": ""})
    path = f"/api/admin/mcp/{quote(ns.server, safe='')}/oauth"
    status = client.get(path)
    status = status if isinstance(status, dict) else {}
    pin = status.get("redirect_pin")
    host, wanted, taken_from_hub = "127.0.0.1", int(ns.port or 0), False
    if isinstance(pin, str) and pin:
        # The vendor accepts exactly this address (localhost and 127.0.0.1 differ to it).
        parts = urlsplit(pin)
        host, wanted = parts.hostname or "127.0.0.1", int(parts.port or 0)
    elif not wanted:
        # Reuse the port the registered client already accepts, so no new registration.
        for known in status.get("loopback_redirects") or []:
            parts = urlsplit(str(known))
            if parts.port and parts.path == "/callback":
                host, wanted, taken_from_hub = parts.hostname or "127.0.0.1", parts.port, True
                break
    server, reason = None, ""
    for port_try in dict.fromkeys([wanted, 0] if not pin else [wanted]):
        try:
            server = http.server.HTTPServer(("127.0.0.1", port_try), handler)
            break
        except OSError as exc:
            reason = exc.strerror or str(exc)
    if server is None:
        ctx.err.write(f"cannot listen on 127.0.0.1:{wanted}: {reason}\n")
        return EXIT_FAILED
    server.timeout = 1
    port = server.server_address[1]
    if port != wanted:
        host = "127.0.0.1"
    redirect = f"http://{host}:{port}/callback"
    try:
        try:
            start = client.post(f"/api/admin/mcp/{quote(ns.server, safe='')}/oauth/start",
                                {"redirect": "loopback", "redirect_uri": redirect})
        except HubError as exc:
            if port == wanted or not taken_from_hub or exc.code not in _NEEDS_THE_KNOWN_PORT:
                raise
            # The document may be right: what the server cannot take is the other port.
            ctx.err.write(f"the browser has to return to 127.0.0.1:{wanted}, and that port cannot be opened here "
                          f"({_clean(reason)}): close the program that uses it, then try again\n")
            return EXIT_FAILED
        if not isinstance(start, dict) or not start.get("authorization_url"):
            ctx.err.write("unexpected reply from the hub: no sign-in address\n")
            return EXIT_FAILED
        handler.expected = str(start.get("state") or "")
        ctx.say(f"Sign in to '{_clean(ns.server, 64)}': your browser opens "
                f"{_clean(start.get('authorize_host') or start.get('as_host'), 120)} "
                f"(authorization server {_clean(start.get('as_host'), 120)}).")
        ctx.say(f"Its token will be sent only to {_clean(start.get('server_origin'), 120)}.")
        ctx.say("Open this address in the browser on this machine:")
        ctx.say(_clean(start["authorization_url"], 4096))
        if not ns.no_browser:
            with suppress(Exception):  # the address is printed above
                webbrowser.open(start["authorization_url"])
        thread = threading.Thread(target=_serve_until, args=(server, handler), daemon=True)
        thread.start()
        if not handler.done.wait(LOGIN_TIMEOUT):
            ctx.err.write("no browser return within five minutes; nothing was signed in\n")
            return EXIT_FAILED
    finally:
        server.server_close()
    got = handler.result
    body = {"state": got.get("state", ""), "binding": start["binding"],
            **({"code": got["code"]} if got.get("code") else {}),
            **({"error": got["error"][:200]} if got.get("error") else {}),
            **({"iss": got["iss"][:2048]} if got.get("iss") else {})}
    done = client.post(f"/api/admin/mcp/{quote(ns.server, safe='')}/oauth/callback", body)
    if not isinstance(done, dict) or not done.get("ok"):
        ctx.err.write("the hub did not confirm the sign-in\n")
        return EXIT_FAILED
    ctx.say(f"Signed in to '{_clean(ns.server, 64)}'. Connect it from the MCP panel or the HUD.")
    return EXIT_OK


def _serve_until(server, handler) -> None:
    while not handler.done.is_set():
        try:
            server.handle_request()
        except (OSError, ValueError):
            return


def dumps(value) -> str:  # pragma: no cover - debugging helper
    return json.dumps(value, indent=2)
