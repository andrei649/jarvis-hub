"""An image model on this computer that a test plays (H538): it keeps what it was sent and answers *says*."""
from __future__ import annotations

import base64
import contextlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

MODEL = 'played-vision-model'


@contextlib.contextmanager
def image_model(monkeypatch, says='A red square on a white page.'):
    seen: list[dict] = []
    played = SimpleNamespace(says=says, seen=seen, status=200, before_answer=lambda: None)

    class Answer(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            seen.append(body)
            played.before_answer()
            raw = json.dumps({'choices': [{'message': {'role': 'assistant', 'content': played.says},
                                           'finish_reason': 'stop'}]}).encode()
            self.send_response(played.status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Answer)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    played.address = f'http://127.0.0.1:{server.server_port}'
    for name, value in {'BACKEND': 'custom', 'URL': played.address + '/v1', 'MODEL': MODEL, 'KEY': ''}.items():
        monkeypatch.setenv(f'JARVIS_VLM_{name}', value)
    try:
        yield played
    finally:
        server.shutdown()
        server.server_close()


def sent_pictures(body: dict) -> list[bytes]:
    """The pictures in one request to the model."""
    return [base64.b64decode(part['image_url']['url'].partition(',')[2])
            for message in body['messages'] if isinstance(message['content'], list)
            for part in message['content'] if part['type'] == 'image_url']


def sent_words(body: dict) -> str:
    return ' '.join(part['text'] for message in body['messages'] if isinstance(message['content'], list)
                    for part in message['content'] if part['type'] == 'text')
