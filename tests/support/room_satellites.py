"""A running hub with room satellites (H534): pairing over HTTP, and the client that ships, in this process."""

from __future__ import annotations

import importlib.util
import socket
import sys
import time
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "room_satellite.py"


def client_program():
    """``scripts/room_satellite.py`` as a module: what the owner copies to the other computer."""
    name = "nerva_room_satellite"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, SCRIPT)
        sys.modules[name] = module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.ANSWER_SECONDS = 20              # an answer that never comes fails a test soon
    return sys.modules[name]


def free_port() -> int:
    with socket.create_server(("127.0.0.1", 0)) as found:
        return found.getsockname()[1]


def until(done, seconds: float = 10.0):
    end = time.monotonic() + seconds
    while not (found := done()):
        assert time.monotonic() < end, "it did not happen in time"
        time.sleep(0.005)
    return found


def open_port(client, headers, port: int, **voice):
    """Consent, as the settings page gives it."""
    answer = client.put("/api/admin/settings/voice", headers=headers, json={
        "values": {"wyoming_enabled": True, "wyoming_port": port, **voice}})
    assert answer.status_code == 200, answer.text


def pair(client, headers, name: str, room: str, *, speaks: bool = True, address: str = "127.0.0.1") -> str:
    answer = client.post("/api/voice/rooms", headers=headers, json={
        "id": name, "room": room, "address": address, "speaks": speaks})
    assert answer.status_code == 200, answer.text
    return answer.json()["key"]


def satellite(folder: Path, port: int, name: str, key: str, *question: str) -> int:
    """Run the shipped client once; its exit code."""
    kept = folder / f"{name}.key"
    kept.write_text(key, encoding="utf-8")
    return client_program().main(["--hub", "127.0.0.1", "--port", str(port), "--name", name,
                                  "--key-file", str(kept), *question])
