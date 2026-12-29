"""A ComfyUI of the shape Nerva talks to, on 127.0.0.1 over a real socket.

It answers ``/upload/image``, ``/prompt``, ``/history/{id}``, ``/view``, ``/queue``, ``/interrupt`` and ``/free`` as
``server.py`` of ComfyUI does (read 2026-12-27): ``/free`` answers with no body, and before the
memory is free. A job draws a PNG: a new picture in one colour, or an edit in which every point of
the uploaded picture is changed. *memory* is where its model goes while a job needs it: an object
with ``take(size) -> bool`` and ``give_back()``. Without room the job ends the way ComfyUI's does.
"""
from __future__ import annotations

import io
import json
import socket
import threading
import uuid
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from PIL import Image, ImageOps


class FakeComfyUI:
    def __init__(self, *, memory=None, needs: int = 0, log: list | None = None):
        self.memory, self.needs = memory, needs
        self.log = [] if log is None else log
        self.uploads: dict[str, bytes] = {}
        self.outputs: dict[str, bytes] = {}
        self.history: dict[str, dict] = {}
        self.running: list[str] = []
        self.prompts: list[dict] = []
        self.finish = threading.Event()         # cleared, a job stays in the queue
        self.finish.set()
        self.lose_answer = False                # the job is taken and the connection breaks
        self.refuse = False                     # the job names a model file that is not there
        self.deaf = False                       # it takes a stop and goes on
        self.answer_after = threading.Event()   # cleared, the number of a job is held back
        self.answer_after.set()
        self.stopped: set[str] = set()
        self.forget_job = False                 # the job goes and leaves no result, as after a restart of ComfyUI
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                return

            def _send(self, code: int, body: bytes = b"", kind: str = "application/json"):
                self.send_response(code)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                url = urlsplit(self.path)
                if url.path == "/queue":
                    rows = [[index, name, {}, {}, []] for index, name in enumerate(outer.running)]
                    return self._send(200, json.dumps({"queue_running": rows[:1], "queue_pending": rows[1:]}).encode())
                if url.path.startswith("/history/"):
                    name = url.path.rsplit("/", 1)[-1]
                    return self._send(200, json.dumps({name: outer.history[name]} if name in outer.history else {}).encode())
                if url.path == "/view":
                    return self._send(200, outer.outputs[parse_qs(url.query)["filename"][0]], "image/png")
                return self._send(404)

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if self.path == "/upload/image":
                    head = f"Content-Type: {self.headers['Content-Type']}\r\n\r\n".encode()
                    parts = {part.get_param("name", header="content-disposition"): part.get_payload(decode=True)
                             for part in BytesParser().parsebytes(head + raw).get_payload()}
                    name = f"nerva-reference ({len(outer.uploads)}).png"
                    outer.uploads[name] = parts["image"]
                    outer.log.append("upload")
                    return self._send(200, json.dumps({"name": name, "subfolder": "", "type": "input"}).encode())
                if self.path == "/interrupt":           # ends whatever runs, or only the job that is named
                    asked = json.loads(raw or b"{}").get("prompt_id")
                    outer.log.append(f"interrupt {asked}")
                    if not outer.deaf and outer.running and asked in (None, outer.running[0]):
                        outer.stopped.add(outer.running[0])
                    return self._send(200, b"", "application/octet-stream")
                if self.path == "/queue":
                    gone = json.loads(raw)["delete"]
                    outer.log.append(f"delete {gone}")
                    outer.stopped.update(name for name in gone if name in outer.running[1:])
                    return self._send(200, b"", "application/octet-stream")
                if self.path == "/prompt" and outer.refuse:
                    outer.log.append("refused")
                    return self._send(400, json.dumps({"error": {"type": "prompt_outputs_failed_validation"},
                                                       "node_errors": {"4": {}}}).encode())
                if self.path == "/prompt":
                    name = str(uuid.uuid4())
                    outer.log.append("prompt")
                    outer.prompts.append(json.loads(raw)["prompt"])
                    outer.running.append(name)
                    threading.Thread(target=outer.run, args=(name, outer.prompts[-1]), daemon=True).start()
                    outer.answer_after.wait(20)
                    if outer.lose_answer:
                        self.close_connection = True
                        return self.connection.shutdown(socket.SHUT_RDWR)
                    return self._send(200, json.dumps({"prompt_id": name, "number": 0, "node_errors": {}}).encode())
                if self.path == "/free":
                    asked = json.loads(raw)
                    outer.log.append("free")
                    if outer.memory is not None and asked.get("unload_models"):
                        outer.memory.give_back()
                    return self._send(200, b"", "application/octet-stream")
                return self._send(404)

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.http.server_port}"

    def run(self, name: str, graph: dict) -> None:
        """One job, start to end."""
        for _ in range(3000):
            if self.finish.wait(0.01) or name in self.stopped:
                break
        if name in self.stopped:
            self.history[name] = {"outputs": {}, "status": {"status_str": "error", "completed": False, "messages": [
                ["execution_interrupted", {"prompt_id": name}]]}}
            self.log.append("stopped")
            return self.running.remove(name)
        if self.forget_job:
            return self.running.remove(name)
        messages = [["execution_start", {"prompt_id": name}]]
        if self.memory is not None and not self.memory.take(self.needs):
            self.log.append("out of memory")
            self.history[name] = {"outputs": {}, "status": {
                "status_str": "error", "completed": False, "messages": [*messages, ["execution_error", {
                    "prompt_id": name, "exception_type": "torch.OutOfMemoryError"}]]}}
        else:
            data, file = io.BytesIO(), f"nerva_{len(self.outputs):05d}_.png"
            if "11" in graph:
                with Image.open(io.BytesIO(self.uploads[graph["11"]["inputs"]["image"]])) as source:
                    ImageOps.invert(source.convert("RGB")).save(data, "PNG")
            else:
                size = graph["5"]["inputs"]
                Image.new("RGB", (size["width"], size["height"]), (10, 40, 200)).save(data, "PNG")
            self.outputs[file] = data.getvalue()
            self.log.append("drawn")
            self.history[name] = {"outputs": {"9": {"images": [{"filename": file, "subfolder": "", "type": "output"}]}},
                                  "status": {"status_str": "success", "completed": True, "messages": messages}}
        self.running.remove(name)

    def close(self) -> None:
        self.finish.set()
        self.http.shutdown()
        self.http.server_close()
