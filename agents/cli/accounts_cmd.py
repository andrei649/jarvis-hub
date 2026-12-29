"""``nerva accounts`` — sign in to Google and Spotify from the terminal, sign out, and prove that
playback works on a device (H188, H601).

* ``nerva accounts connect <service>`` opens the provider's page in this computer's browser. With
  the hub on this computer the browser returns to the hub. With the hub elsewhere it returns to a
  listener on this computer's loopback, on the port the owner's app names, for one sign-in and at
  most ten minutes; the listener hands the code to the hub, which alone redeems it.
* ``--no-browser`` is for a computer without one, over SSH: it prints the address to open anywhere
  and takes the address that browser ended on.
* ``nerva accounts test-spotify`` plays on a device the owner names, pauses it, and can disconnect
  the account and check that a play is refused then. Every step asks before it makes a sound.
"""

from __future__ import annotations

import argparse
import hmac
import http.server
import json
import os
import threading
import time
import webbrowser
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from agents.core.archive_safe import atomic_write

SERVICES = ("gmail", "calendar", "spotify")
STATUS = "/api/oauth/status"
CALLBACK = "/api/oauth/callback"
CHECK = "/api/oauth/spotify/check"
WAIT = 600
STATES = {"not_connected": "not connected", "connected": "connected", "expired": "expired: connect again",
          "revoked": "ended by the provider: connect again", "unreadable": "cannot be read: disconnect, then connect again"}


def register_parser(verbs) -> None:
    accounts = verbs.add_parser("accounts", help="sign in to Google and Spotify, sign out, test playback (admin)")
    actions = accounts.add_subparsers(dest="accounts_action", required=True, metavar="action")
    listed = actions.add_parser("list", help="which accounts are connected")
    listed.add_argument("--json", action="store_true")
    connect = actions.add_parser("connect", help="sign in through this computer's browser")
    connect.add_argument("service", choices=SERVICES)
    connect.add_argument("--no-browser", action="store_true",
                         help="print the address, and paste the one the browser ends on (over SSH)")
    connect.add_argument("--port", type=_port, default=None,
                         help="with the hub on another computer: the port of the return address your app names")
    leave = actions.add_parser("disconnect", help="sign out: the stored sign-in goes, and Google is asked to end it")
    leave.add_argument("service", choices=SERVICES)
    leave.add_argument("--json", action="store_true")
    test = actions.add_parser("test-spotify", help="play on a device, pause it, and check that a disconnect holds")
    test.add_argument("--device", default=None, metavar="ID", help="the device; without it you choose from a list")
    test.add_argument("--play", default=None, metavar="WORDS", help="what to play (default: Clair de Lune)")
    test.add_argument("--out", type=Path, default=None, metavar="FILE", help="write the result as JSON")


def _port(text: str) -> int:
    if not text.isascii() or not text.isdigit() or not 1 <= int(text) <= 65535:
        raise argparse.ArgumentTypeError("1 to 65535")
    return int(text)


def _clean(text, limit: int = 300) -> str:
    return "".join(ch if ch.isprintable() else " " for ch in str(text or ""))[:limit]


def run(ns: argparse.Namespace, ctx) -> int:
    return {"list": _list, "connect": _connect, "disconnect": _disconnect, "test-spotify": _test_spotify}[
        ns.accounts_action](ns, ctx, ctx.client())


def _rows(client) -> dict:
    reply = client.get(STATUS)
    return {name: row for name, row in reply.items() if name in SERVICES and isinstance(row, dict)} if isinstance(reply, dict) else {}


def _list(ns, ctx, client) -> int:
    from .nerva import EXIT_OK

    rows = _rows(client)
    if ns.json:
        ctx.dump(rows)
        return EXIT_OK
    for name, row in rows.items():
        said = STATES.get(row.get("state"), "not known")
        if row.get("missing_permission"):
            said = "signed in, without the permission for this: connect again and leave every box ticked"
        elif row.get("state") == "not_connected" and row.get("needs"):
            said = f"not connected; set {', '.join(row['needs'])} first"
        ctx.say(f"{name:<10}{_clean(said)}")
    return EXIT_OK


# ── connect ──────────────────────────────────────────────────────────────────


class _Return(http.server.BaseHTTPRequestHandler):
    """Takes the browser's return on loopback. Anything without the expected state is answered
    400 and ends nothing."""

    timeout = 5                   # a connection a browser opens early and never uses
    got: dict = {}
    done = threading.Event()
    expected = ""

    def do_GET(self):  # noqa: N802 - http.server API
        parts = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(parts.query).items() if k in ("code", "state", "error")}
        mine = type(self)
        good = parts.path == CALLBACK and hmac.compare_digest(query.get("state", "").encode(), mine.expected.encode())
        self.send_response(200 if good else 400)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(b"<!doctype html><meta charset='utf-8'><title>Nerva</title><p>"
                         + (b"Received. Return to the terminal; you can close this tab.</p>" if good
                            else b"This is not the sign-in the terminal waits for.</p>"))
        if good and not mine.done.is_set():
            mine.got = query
            mine.done.set()

    def log_message(self, *args):  # the address holds a code: never logged
        return


class _Listener(http.server.HTTPServer):
    # On Windows a reused address would share the port with the program that has it.
    allow_reuse_address = os.name != "nt"


def _state_of(address: str) -> str:
    return parse_qs(urlsplit(address).query).get("state", [""])[0]


def _connect(ns, ctx, client) -> int:
    from .client import is_loopback_url
    from .nerva import EXIT_FAILED, EXIT_USAGE

    if ns.no_browser and ns.port:
        ctx.err.write("--port is for a browser on this computer; leave out --no-browser or --port\n")
        return EXIT_USAGE
    path = f"/api/oauth/{ns.service}/connect"
    if ns.no_browser:
        start = client.post(path, {"finish": "client"})
        ctx.say("Open this address in a browser, on any computer:")
        ctx.say(start["url"])
        ctx.say("Approve there. The browser ends on an address it may not be able to open: copy that whole address.")
        back = _typed(ctx, "Paste it here: ")
        query = {k: v[0] for k, v in parse_qs(urlsplit(back).query).items() if k in ("code", "state", "error")}
        if not query.get("state"):
            ctx.err.write("that is not the address the browser ended on; nothing was signed in\n")
            return EXIT_FAILED
        return _hand_over(ctx, client, start, query)
    if is_loopback_url(str(getattr(client, "base_url", ""))) and ns.port is None:
        start = client.post(path, {})
        _open(ctx, start)
        return _wait_for_the_hub(ctx, client, ns.service, start)
    port = ns.port or urlsplit(str((_rows(client).get(ns.service) or {}).get("redirect_uri") or "")).port or 80
    handler = type("Return", (_Return,), {"got": {}, "done": threading.Event(), "expected": ""})
    try:
        server = _Listener(("127.0.0.1", port), handler)
    except OSError as exc:
        ctx.err.write(f"the browser has to return to 127.0.0.1:{port} here, and that port cannot be opened "
                      f"({_clean(exc.strerror or exc)}): close the program that uses it, name another port of your app "
                      "with --port, or use --no-browser\n")
        return EXIT_FAILED
    try:
        start = client.post(path, {"finish": "client", "port": port})
        handler.expected = _state_of(start["url"])
        server.timeout = 1
        threading.Thread(target=_serve, args=(server, handler), daemon=True).start()
        _open(ctx, start)
        if not handler.done.wait(WAIT):
            ctx.err.write("the browser did not return within ten minutes; nothing was signed in\n")
            return EXIT_FAILED
    finally:
        handler.done.set()
        server.server_close()
    return _hand_over(ctx, client, start, handler.got)


def _serve(server, handler) -> None:
    while not handler.done.is_set():
        try:
            server.handle_request()
        except (OSError, ValueError):
            return


def _open(ctx, start: dict) -> None:
    ctx.say(f"Sign in on the {_clean(start.get('provider'), 40)} page. Your browser opens this address:")
    ctx.say(start["url"])
    with suppress(Exception):          # the address is printed above
        webbrowser.open(start["url"])


def _hand_over(ctx, client, start: dict, query: dict) -> int:
    from .client import HubError
    from .nerva import EXIT_FAILED, EXIT_OK

    body = {"state": query.get("state", ""), "binding": start["binding"], "code": query.get("code", ""),
            "error": query.get("error", "")[:200]}
    try:
        done = client.post(CALLBACK, body)
    except HubError as exc:
        if exc.status != 400:
            raise
        ctx.err.write(f"not signed in: {_clean(exc.reason)}\n")
        return EXIT_FAILED
    _connected(ctx, " and ".join(done.get("connected") or ()), done.get("missing") or ())
    return EXIT_OK


def _connected(ctx, names: str, missing=()) -> None:
    ctx.say(f"Connected: {_clean(names)}.")
    if missing:
        ctx.say(f"No permission for {_clean(' and '.join(missing))}: connect again and leave every box ticked.")


def _wait_for_the_hub(ctx, client, service: str, start: dict) -> int:
    """The browser returns to the hub, so the hub is asked how it went."""
    from .nerva import EXIT_FAILED, EXIT_OK

    until = time.monotonic() + WAIT
    while time.monotonic() < until:
        now = (_rows(client).get(service) or {}).get("sign_in")
        if not now:
            ctx.err.write("the hub was restarted, and this sign-in ended with it: run the command again\n")
            return EXIT_FAILED
        if now.get("id") != start["id"]:
            ctx.err.write("another sign-in to this account was started; this one was given up\n")
            return EXIT_FAILED
        if now.get("state") == "connected":
            _connected(ctx, now.get("said"))
            return EXIT_OK
        if now.get("state") == "failed":
            ctx.err.write(f"not signed in: {_clean(now.get('said'))}\n")
            return EXIT_FAILED
        if now.get("state") == "expired":
            break
        time.sleep(1)
    ctx.err.write("the sign-in ended before it was finished: ten minutes passed, or the account was disconnected "
                  "or its app changed; nothing was signed in\n")
    return EXIT_FAILED


def _typed(ctx, question: str) -> str:
    ctx.out.write(question)
    ctx.out.flush()
    return (ctx.inp.readline(8192) or "").strip()


# ── disconnect ───────────────────────────────────────────────────────────────


def _disconnect(ns, ctx, client) -> int:
    from .nerva import EXIT_OK

    done = client.post(f"/api/oauth/{ns.service}/disconnect", {})
    if ns.json:
        ctx.dump(done)
        return EXIT_OK
    _left(ctx, ns.service, done)
    return EXIT_OK


def _left(ctx, service: str, done: dict) -> None:
    if not done.get("was_connected"):
        ctx.say("No sign-in was stored here.")
    else:
        ctx.say(f"Disconnected: {_clean(' and '.join(done.get('services') or ()))}. The stored sign-in is deleted.")
        if done.get("ended_at_provider"):
            ctx.say("Google ended it too.")
        elif service == "spotify":
            ctx.say("Spotify has no way for an app to end it there: remove the app at https://www.spotify.com/account/apps")
        else:
            ctx.say("Google did not confirm that it ended: remove the app at https://myaccount.google.com/connections")
    if done.get("env_still_set"):
        ctx.say(f"It comes back at the next start of the hub while {_clean(', '.join(done['env_still_set']))} is set there.")


# ── the playback check ───────────────────────────────────────────────────────


def _yes(ctx, question: str) -> bool:
    return _typed(ctx, f"{question} [y/N] ").lower() in ("y", "yes")


def _step(client, step: str, **more) -> dict:
    return client.post(CHECK, {"step": step, **more}, timeout=90.0)


def _test_spotify(ns, ctx, client) -> int:
    from .nerva import EXIT_FAILED, EXIT_OK

    listed = _step(client, "devices")
    if not listed.get("ok"):
        ctx.err.write(f"{_clean(listed.get('why'))}\n")
        return EXIT_FAILED
    device = _choose(ctx, listed.get("devices") or [], ns.device)
    if device is None:
        return EXIT_FAILED
    ctx.say(f"This plays sound on {_clean(device['name'])} ({_clean(device['type'])}). What your account plays now stops.")
    if not _yes(ctx, "Go on?"):
        ctx.say("Nothing was played.")
        return EXIT_FAILED
    result = {"checked_at": datetime.now(UTC).isoformat(timespec="seconds"), "device_type": _clean(device["type"], 40),
              "play_confirmed": False, "heard": None, "pause_confirmed": False, "silent": None,
              "refused_after_disconnect": None}
    here = {"device_id": device["id"]}
    played = _step(client, "play", **here, **({"words": ns.play} if ns.play else {}))
    if played.get("ok"):
        ctx.say(f"Spotify reports that it plays there: {_clean(played.get('track'))}")
        result["play_confirmed"] = True
        try:
            result["heard"] = _yes(ctx, "Do you hear it?")
        except KeyboardInterrupt:
            _step(client, "pause", **here)          # the check does not leave its music on
            raise
    else:
        ctx.err.write(f"not played: {_clean(played.get('why'))}\n")
    if played.get("ok") or played.get("may_play"):
        paused = _step(client, "pause", **here)
        if paused.get("ok"):
            ctx.say("Spotify reports that it is paused.")
            result["pause_confirmed"], result["silent"] = True, _yes(ctx, "Is it silent?")
        else:
            ctx.err.write(f"not paused: {_clean(paused.get('why'))}\n")
    if _yes(ctx, "Disconnect Spotify now and check that a play is refused? You sign in again afterwards."):
        _left(ctx, "spotify", client.post("/api/oauth/spotify/disconnect", {}))
        refused = _step(client, "refused")
        result["refused_after_disconnect"] = bool(refused.get("ok"))
        ctx.say("A play is refused now, and nothing was sent to Spotify." if refused.get("ok")
                else f"NOT refused: {_clean(refused.get('why') or 'a request still left for Spotify')}")
    good = (result["play_confirmed"] and result["heard"] and result["pause_confirmed"] and result["silent"]
            and result["refused_after_disconnect"] is not False)
    result["passed"] = bool(good)
    if ns.out is not None:
        with atomic_write(ns.out) as fh:
            fh.write((json.dumps(result, indent=2) + "\n").encode("utf-8"))
        ctx.say(f"Written to {ns.out}")
    ctx.say("Passed." if good else "Not passed.")
    if good and result["refused_after_disconnect"] is None:
        ctx.say("The disconnect was not checked.")
    return EXIT_OK if good else EXIT_FAILED


def _choose(ctx, devices: list[dict], wanted: str | None) -> dict | None:
    if wanted is not None:
        found = next((row for row in devices if row["id"] == wanted), None)
        if found is None:
            ctx.err.write("Spotify does not list that device now; open Spotify on it, then try again\n")
        return found
    if not devices:
        ctx.err.write("Spotify lists no device: open Spotify on a phone or computer, then try again\n")
        return None
    for number, row in enumerate(devices, 1):
        ctx.say(f"  {number}  {_clean(row['name'])} ({_clean(row['type'])}){', active' if row.get('active') else ''}")
    answer = _typed(ctx, "Which device? ")
    if not answer.isascii() or not answer.isdigit() or not 1 <= int(answer) <= len(devices):
        ctx.err.write("that is not one of the numbers above\n")
        return None
    return devices[int(answer) - 1]
