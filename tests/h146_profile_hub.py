"""A whole hub in its own process, for ``test_h146_job_lifecycle.py``.

The parent sends one JSON line per HTTP request and reads one marked JSON line back. The
app, its lifespan, the scheduler and the profile's own data root are the real ones. Only
the wire is replaced: Telegram's requests are answered here, and one browser is connected.
"""

import json
import sys

import httpx

MARK = "@@h146 "


def main() -> None:
    from fastapi.testclient import TestClient

    from agents import web

    wire = {"telegram_status": int(sys.argv[1]), "telegram": []}
    browsers = []

    class Telegram(web.TelegramChannel):
        async def start(self):
            self._running = True

        async def stop(self):
            self._running = False

        async def _post(self, url, **kwargs):
            wire["telegram"].append(kwargs["json"]["text"])
            status = wire["telegram_status"]
            body = {"ok": True, "result": {"message_id": len(wire["telegram"])}} if status == 200 else {"ok": False}
            return httpx.Response(status, json=body, request=httpx.Request("POST", "http://127.0.0.1/"))

    class Browser(web.WebChannel):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            browsers.append(self.clients[self.connect()])

    class Speaker(web.VoiceChannel):
        async def start(self):  # never open this machine's microphone
            self._running = True

    web.TelegramChannel, web.WebChannel, web.VoiceChannel = Telegram, Browser, Speaker
    with TestClient(web.app) as client:
        print(MARK + json.dumps({"ready": True}), flush=True)
        for line in sys.stdin:
            ask = json.loads(line)
            if "telegram_status" in ask:
                wire["telegram_status"] = ask["telegram_status"]
            if "periodic" in ask:
                # The hub's own passes over approved tasks and finished scripts, without
                # waiting out the 15 to 60 seconds between them.
                client.portal.call(web.orch.autonomy.tick)
                client.portal.call(web.orch.jobs.reconcile_scripts)
            if "held" in ask:
                client.portal.call(web.orch.jobs.flush_held)     # waits up to 5 minutes by itself
            if "path" in ask:
                reply = client.request(ask["method"], ask["path"], json=ask.get("body"),
                                       headers={"x-admin-token": "fixture-admin"})
                answer = {"status": reply.status_code, "body": reply.json()}
            else:
                shown = [message["content"] for message in list(browsers[0].queue._queue)
                         if message["type"] == "message"]
                answer = {"telegram": wire["telegram"], "web": shown}
            print(MARK + json.dumps(answer), flush=True)


if __name__ == "__main__":
    main()
