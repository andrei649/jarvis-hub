"""What the tests of connecting a bot share (H017, H101): a Bot API on loopback that knows which
tokens are good and writes down every call, and the real ``nerva`` against an app in this process."""

from __future__ import annotations

import io
import urllib.error
from email.message import Message
from pathlib import Path

from tests.support import telegram_sink

GOOD = "123456789:AAexampleexampleexampleexampleexam1"
OTHER = "123456789:BBexampleexampleexampleexampleexam2"
BAD = "987654321:CCexampleexampleexampleexampleexam3"


class _Handler(telegram_sink._Handler):
    def do_CONNECT(self) -> None:
        sink = self.server.sink
        sink.tunnels.append((self.path, self.headers.get("Proxy-Authorization")))
        if sink.refuse_tunnel:
            self.send_error(sink.refuse_tunnel)
            return
        super().do_CONNECT()

    def _method(self, method: str, body: dict) -> None:
        sink = self.server.sink
        token = self.path.split("/")[1].removeprefix("bot")
        sink.calls.append((method, token))
        if token not in sink.good:
            self._answer(401, {"ok": False, "error_code": 401, "description": "Unauthorized"})
        elif method == "getUpdates" and sink.conflict:
            self._answer(409, {"ok": False, "error_code": 409, "description": "Conflict"})
        elif method == "getUpdates":
            waits = min(1.0, float(body.get("timeout") or 0))
            self._answer(200, {"ok": True, "result": sink.updates(int(body.get("offset") or 0), waits)})
        else:
            super()._method(method, body)


class BotApi(telegram_sink.TelegramSink):
    """:class:`TelegramSink` for bots that are being set up. It is the proxy and Telegram in one:
    a connection that went anywhere else is not here."""

    def __init__(self, folder: Path) -> None:
        super().__init__(folder)
        self._server.RequestHandlerClass = _Handler
        self.good = {GOOD}
        self.conflict = False
        self.refuse_tunnel = 0
        #: (method, token), in the order they came.
        self.calls: list[tuple[str, str]] = []
        #: (host:port asked for, the Proxy-Authorization header).
        self.tunnels: list[tuple[str, str | None]] = []

    @property
    def address(self) -> str:
        return f"127.0.0.1:{self._server.server_address[1]}"

    @property
    def proxy(self) -> str:
        return f"http://{self.address}"

    @property
    def certificate(self) -> str:
        return str(self._certificate)

    def asked(self, method: str) -> list[str]:
        return [token for name, token in list(self.calls) if name == method]


class _Reply(io.BytesIO):
    def __init__(self, response) -> None:
        super().__init__(response.content)
        self.status, self.headers = response.status_code, response.headers


def opener(app_client):
    """``HubClient``'s way to the hub, answered by *app_client* (a TestClient) in this process."""
    def dial(request, timeout=None):
        response = app_client.request(request.get_method(), request.full_url.split("8080", 1)[1], content=request.data,
                                      headers=dict(request.header_items()))
        if response.status_code >= 400:
            raise urllib.error.HTTPError(request.full_url, response.status_code, "refused", Message(), _Reply(response))
        return _Reply(response)
    return dial


def nerva(app_client, *argv: str, typed=(), hidden=(), environ=None) -> tuple[int, str, str]:
    """Run the real command. *hidden* are the answers of the prompts that do not echo (given at
    all, the command believes it has a terminal); *typed* are lines of standard input."""
    from agents.cli.client import HubClient
    from agents.cli.nerva import Context, main

    out, err, left = io.StringIO(), io.StringIO(), list(hidden)
    ctx = Context(environ=dict(environ or {}), out=out, err=err, inp=io.StringIO("".join(f"{line}\n" for line in typed)),
                  client_factory=lambda env: HubClient(admin_token="adm-setup", opener=opener(app_client)),
                  secret_reader=(lambda prompt: left.pop(0)) if hidden else None)
    code = main(list(argv), context=ctx)
    return code, out.getvalue(), err.getvalue()
