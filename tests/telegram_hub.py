"""A booted hub with a bot token, and Telegram's side of the wire, for the media and voice tests (H107, H109).

The hub's own wiring builds the adapter, the gateway and the turn; only Telegram (every request the
adapter makes, uploads and downloads included) and the model are stand-ins.
"""
from __future__ import annotations

import asyncio
import contextlib
import email.parser
import email.policy
import itertools
import json
import struct
import threading
import time

import httpx
import pytest
from fastapi.testclient import TestClient

OWNER, GUEST = 4242, 5151
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de0000000c4944415478"
    "9c63f8cfc0000003010100c9fe92ef0000000049454e44ae426082")
PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"
MP4 = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2" + b"\x00\x00\x00\x08mdat"
GIF = b"GIF89a\x01\x00\x01\x00\x00\x00\x00;"


#: The bot keeps how far it has read, also for the next hub this process boots.
_updates = itertools.count(1)


def _ogg_crc(data: bytes) -> int:
    crc = 0
    for byte in data:
        crc ^= byte << 24
        for _ in range(8):
            crc = ((crc << 1) ^ 0x04C11DB7 if crc & 0x80000000 else crc << 1) & 0xFFFFFFFF
    return crc


def ogg_page(granule: int, number: int, packet: bytes, *, flags: int = 0, serial: int = 7) -> bytes:
    lacing = [255] * (len(packet) // 255) + [len(packet) % 255]
    page = struct.pack("<4sBBqIIIB", b"OggS", 0, flags, granule, serial, number, 0, len(lacing)) + bytes(lacing) + packet
    return page[:22] + struct.pack("<I", _ogg_crc(page)) + page[26:]


def ogg_opus(seconds: float, *, pre_skip: int = 312) -> bytes:
    """A real Ogg/Opus stream of one-frame silence packets, *seconds* long."""
    head = b"OpusHead" + struct.pack("<BBHIhB", 1, 1, pre_skip, 48000, 0, 0)
    pages = [ogg_page(0, 0, head, flags=2), ogg_page(0, 1, b"OpusTags" + struct.pack("<II", 0, 0))]
    total, at, number = int(seconds * 48000) + pre_skip, 0, 2
    while at < total:
        at = min(at + 960 * 50, total)
        pages.append(ogg_page(at, number, b"\xf8\xff\xfe", flags=4 if at >= total else 0))
        number += 1
    return b"".join(pages)


def _form(request) -> tuple[dict, dict]:
    """The fields and the files of one multipart upload: ``{field: (filename, bytes, type)}``."""
    raw = b"Content-Type: " + request.headers["content-type"].encode() + b"\r\n\r\n" + request.content
    fields, files = {}, {}
    for part in email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(raw).iter_parts():
        name = part.get_param("name", header="content-disposition")
        body = part.get_payload(decode=True)
        if part.get_filename() is None:
            fields[name] = body.decode()
        else:
            files[name] = (part.get_filename(), body, part.get_content_type())
    return fields, files


class Telegram:
    """What the bot sent, in order, as ``(method, fields, files)``; *answers* scripts refusals."""

    def __init__(self):
        self.calls, self.updates, self.files, self.answers = [], [], {}, {}
        self.sizes = {}         # what getFile says a file weighs, when it says so
        self.menus = {}         # the command menu of each chat, and the "default" one
        self.changed = threading.Condition()

    async def __call__(self, request):
        if request.url.host in ("localhost", "127.0.0.1"):
            # No model server runs here. Answered as Telegram, the hub would take this for one that
            # was started since, and use it in place of the stand-in model.
            raise httpx.ConnectError("no server runs here", request=request)
        if request.url.path.startswith("/file/"):
            with self.changed:
                self.calls.append(("download", {}, {}))
            body = self.files.get(request.url.path.rsplit("/", 1)[1])
            if body is None:
                return httpx.Response(404)
            # a body that is a stream is read as slowly, and only as far, as the adapter reads it
            return httpx.Response(200, **{"content" if isinstance(body, bytes) else "stream": body})
        method, result = request.url.path.rsplit("/", 1)[1], True
        if method == "getMe":
            result = {"id": 999, "is_bot": True, "username": "nerva_bot"}
        elif method == "getUpdates":
            offset = int(request.url.params.get("offset") or 0)
            with self.changed:
                if self.answers.get(method):
                    status, body = self.answers[method].pop(0)
                    return httpx.Response(status, json={"ok": False, **body})
                result = [u for u in self.updates if u["update_id"] >= offset]
            if not result:
                await asyncio.sleep(0.05)
        elif method == "getFile":
            with self.changed:
                self.calls.append((method, dict(request.url.params), {}))
            result = {"file_path": "voice/" + request.url.params["file_id"]}
            if request.url.params["file_id"] in self.sizes:
                result["file_size"] = self.sizes[request.url.params["file_id"]]
        elif method == "setMyCommands":
            menu = json.loads(request.content)
            with self.changed:
                self.menus[(menu.get("scope") or {}).get("chat_id", "default")] = menu["commands"]
                self.changed.notify_all()
        else:
            multipart = "multipart" in request.headers.get("content-type", "")
            fields, files = _form(request) if multipart else (json.loads(request.content or b"{}"), {})
            with self.changed:
                self.calls.append((method, fields, files))
                self.changed.notify_all()
                scripted = self.answers.get(method)
                if scripted:
                    status, body = scripted.pop(0)
                    return httpx.Response(status, json={"ok": False, **body})
                result = {"message_id": fields.get("message_id") or len(self.calls)}
        return httpx.Response(200, json={"ok": True, "result": result})

    def _arrives(self, message: dict, sender: int, *, as_: str = "message") -> int:
        number = next(_updates)
        self.updates.append({"update_id": number, as_: {
            "message_id": number, "date": int(time.time()), "from": {"id": sender},
            "chat": {"id": sender, "type": "private"}, **message}})
        return len(self.calls)

    def send(self, message: dict, done, *, sender: int = OWNER, wait: float = 20.0, as_: str = "message") -> list:
        """*message* reaches the bot; every call it made until *done* says the answer is complete."""
        with self.changed:
            before = self._arrives(message, sender, as_=as_)
            assert self.changed.wait_for(lambda: done(self.calls[before:]), wait), self.calls[before:]
            return self.calls[before:]


def methods(calls) -> list[str]:
    return [method for method, _fields, _files in calls if method != "sendChatAction"]


def words(calls) -> str:
    return "\n".join(str(fields.get("text", "")) for _method, fields, _files in calls)


@contextlib.contextmanager
def booted(root):
    from agents import web
    from agents.core import settings_db
    from agents.core.channels import telegram as telegram_mod
    from tests.golden_harness import FAKE_MODEL, FakeBackend

    patch, api = pytest.MonkeyPatch(), Telegram()
    patch.setenv("TELEGRAM_BOT_TOKEN", "4242:synthetic")
    patch.setenv("TELEGRAM_ALLOWED_USER_IDS", "")
    patch.setenv("JARVIS_LLM_WARMUP", "0")
    patch.setenv("JARVIS_INBOUND_BATCH_MS", "0")
    patch.setenv("JARVIS_HOME", str(root))
    real, api.model = httpx.AsyncClient, FakeBackend()
    patch.setattr(telegram_mod.httpx, "AsyncClient", lambda *a, **kw: real(transport=httpx.MockTransport(api)))
    rate = settings_db.get_value("channels", "rate_limit")
    settings_db.put_category("autonomy", {"owner_chat_id": str(OWNER)})
    settings_db.put_category("channels", {"rate_limit": 600})       # one hub answers every test of a file
    try:
        with TestClient(web.app) as client:
            router = web.orch.llm_router

            async def detect():
                router._backend, router._backend_name, router._detected_model = api.model, "fake-local", FAKE_MODEL
                router._local_model, router._local_available = FAKE_MODEL, True
                router._ollama_available = router._cloud_available = router._claude_available = False
                # The router outlives a test file. A list another file left as "read, and empty" would make the
                # first message probe the servers again and replace the model put here.
                router._served_models_known = False

            client.portal.call(detect)
            api.orch, api.root, api.client = web.orch, root, client
            api.adapter = web.orch.channels["telegram"]
            for person in (OWNER, GUEST):       # the owner is the one whose chat is the owner chat
                api.adapter._pairing.approve("telegram", str(person))
            yield api
    finally:
        settings_db.put_category("autonomy", {"owner_chat_id": ""})
        settings_db.put_category("channels", {"rate_limit": rate})
        patch.undo()
