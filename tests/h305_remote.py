"""A booted hub whose scripts run on another machine, for ``test_h305_*``.

``fake`` machine: ``ssh`` is a stand-in that runs the string it is given with ``/bin/sh``, and ``docker`` there is one
that starts the container's program as a process of this computer and writes down what it was asked. The real
transport, the real container program and the real approval path are used; it proves nothing about isolation.
``test_h305_real_kernels.py`` boots the same hub against a real SSH server and a real Docker daemon.
"""
from __future__ import annotations

import contextlib
import json
import os
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.test_h066_chat_edit_permission import Model
from tests.test_h302_background_processes import OWNER, USER
from tests.test_h302_background_processes import Hub as ProgramHub

IMAGE = "python@sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76"
MACHINE = "far-box"

SSH = """#!/bin/sh
for said; do :; done
printf '%s\\n' "$said" >>"{ctl}/ssh-log"
[ -e "{ctl}/other-key" ] && {{ echo "Host key verification failed." >&2; exit 255; }}
[ -e "{ctl}/down" ] && {{ echo "ssh: connect to host far.test port 22: No route to host" >&2; exit 255; }}
echo "Welcome to this machine"
exec env -i HOME="{ctl}" PATH="{ctl}/bin:/usr/bin:/bin" /bin/sh -c "$said"
"""

#: The five things the hub asks of Docker. A container is a process group whose /tmp is a folder of its own.
DOCKER = r"""#!{python} -IS
import json, os, pathlib, shutil, signal, subprocess, sys
ctl, argv = pathlib.Path({ctl!r}), sys.argv[1:]
def note(**row):
    with open(ctl / "docker-log", "a") as log:
        log.write(json.dumps(row) + "\n")
def alive(name):
    try:
        pid = int((ctl / "boxes" / name / "pid").read_text())
        state = pathlib.Path("/proc/%d/stat" % pid)
        return pid if state.read_text().rsplit(")", 1)[1].split()[0] not in "ZX" else 0
    except (OSError, ValueError):
        return 0
def here(text, name):
    return text.replace("/tmp/nerva-", str(ctl / "boxes" / name) + "/nerva-")
def gone(name):
    sys.exit(sys.stderr.write("Error response from daemon: No such container: " + name + "\n") and 1)
if (ctl / "refuse").exists():
    sys.exit(sys.stderr.write((ctl / "refuse").read_text()) and 125)
if argv[0] == "run":
    note(run=argv, env=sorted(os.environ))
    name, box = argv[argv.index("--name") + 1], ctl / "boxes" / argv[argv.index("--name") + 1]
    box.mkdir(parents=True)
    child = subprocess.Popen([sys.executable, "-IS", "-c", here(argv[-1], name)], start_new_session=True, env={{"PATH": "/usr/bin:/bin"}},
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    (box / "pid").write_text(str(child.pid))
    print("c0ffee")
elif argv[0] == "exec":
    name, data = argv[2], sys.stdin.read()
    note(exec=argv[:4], stdin=data)
    if not alive(name):
        gone(name)
    sys.exit(subprocess.run([sys.executable, "-IS", "-c", here(argv[-1], name)], input=here(data, name).encode()).returncode)
elif argv[0] == "rm":
    note(rm=argv[-1])
    if (ctl / "keeps").exists():
        sys.exit(sys.stderr.write("Error response from daemon: removal is in progress\n") and 1)
    box = ctl / "boxes" / argv[-1]
    if not box.exists():
        gone(argv[-1])
    if alive(argv[-1]):
        os.killpg(alive(argv[-1]), signal.SIGKILL)
    shutil.rmtree(box)
elif argv[0] == "ps":
    wanted = next(arg for arg in argv if arg.startswith("name="))[7:-1]
    if (ctl / "boxes" / wanted).exists():
        print(wanted)
"""


def call(code, **more):
    return {"name": "execute_code", "arguments": json.dumps({"code": code, **more})}


class Hub(ProgramHub):
    ctl: Path
    chat = "h305"

    def answers(self, *calls, session=None, who=OWNER) -> list[dict]:
        """What the model read after it made these calls in one turn; the reply of the turn is in ``reply``."""
        self.orch.loop_detector.reset()
        self.model.script = [{"tool_calls": [{"id": f"c{n}", "type": "function", "function": call}]} for n, call in enumerate(calls)]
        seen = len(self.model.requests)
        answer = self.client.post("/chat", headers=who, json={"message": "go on", "session_id": session or self.chat})
        assert answer.status_code == 200, answer.text
        self.reply = answer.json()["reply"]
        read = {m["tool_call_id"]: m["content"] for request in self.model.requests[seen:] for m in request["messages"]
                if m["role"] == "tool" and m["tool_call_id"].startswith("c")}
        said = [json.loads(text[text.index("{"):text.rindex("}") + 1]) for _, text in sorted(read.items())]
        return [row.get("result", row) for row in said]

    def run(self, code, *, session=None, **more) -> dict:
        (answer,) = self.answers(call(code, **more), session=session)
        return answer

    def cards(self, kind="toolrpc.execute_code_run") -> list:
        return [task for task in self.orch.autonomy_queue.list(limit=1000) if task.kind == kind]

    def ask_code(self, code, *, session=None, **more) -> int:
        """The card that a call left behind."""
        before = {task.id for task in self.cards()}
        self.answers(call(code, **more), session=session)
        (card,) = [task.id for task in self.cards() if task.id not in before]
        return card

    def waiting(self) -> list[int]:
        return [row.id for row in self.cards() if row.payload["args"]["conversation"] == self.chat and row.status in ("blocked", "proposed")]

    def approve(self, card) -> dict:
        self.orch.loop_detector.reset()                    # a file's many requests are not one runaway agent
        self.accept(card)
        result = self.orch.autonomy_queue.get(card).result
        return result.get("result", result)

    def begin(self, code="ready = 1", **more) -> dict:
        ran = self.approve(self.ask_code(code, **more))
        assert ran["ok"] is True, ran
        return ran

    def status(self, session=None) -> list[dict]:
        return [row for row in self.orch.session_kernels.status() if row["session_id"] == (session or self.chat)]

    def on_loop(self, function, *args):
        return self.client.portal.call(function, *args)

    def log(self, name="ssh-log") -> list[str]:
        with contextlib.suppress(OSError):
            return (self.ctl / name).read_text(encoding="utf-8").splitlines()
        return []

    def boxes(self) -> list[str]:
        return sorted(path.name for path in (self.ctl / "boxes").glob("*"))


def eventually(check, seconds=20.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if found := check():
            return found
        time.sleep(0.05)
    raise AssertionError("it did not happen in time")


@contextlib.contextmanager
def booted(home: Path, *, row: dict, known_hosts: str, image: str = IMAGE, ssh: str = "ssh", **settings):
    """The hub with *row* declared as the machine :data:`MACHINE` and chosen for scripts."""
    from agents import web
    from agents.core import checkpoint, estop, settings_db
    from agents.core.environments.ssh_transport import SshTransport
    from agents.core.memory import session_index

    before, files = dict(os.environ), home / "files"
    files.mkdir()
    (home / "known_hosts").write_text(known_hosts, encoding="ascii")
    model = Model()
    with pytest.MonkeyPatch.context() as patch:
        for name, value in {
            "JARVIS_HOME": str(home / "data"), "JARVIS_FILE_TOOLS": "1", "JARVIS_FILE_ROOTS": str(files),
            "JARVIS_FILE_WRITE_ROOTS": str(files),
            "JARVIS_ADMIN_TOKEN": OWNER["X-Admin-Token"], "JARVIS_USER_TOKEN": USER["X-User-Token"],
            "JARVIS_LM_STUDIO_URL": model.url, "JARVIS_LLM_WARMUP": "0", "GEMINI_API_KEY": "", "ANTHROPIC_API_KEY": "",
            "JARVIS_ACTION_KERNEL": "1", "JARVIS_TERMINAL_TARGETS": "1", "JARVIS_TERMINAL_SSH_HOST": "1",
            "JARVIS_TERMINAL_SSH_HOSTS": json.dumps({MACHINE: row}),
            "JARVIS_TERMINAL_SSH_KNOWN_HOSTS": str(home / "known_hosts"), "JARVIS_KEY_DIR": str(home / "keys"),
            "H305_CANARY_KEY": "canary-" + "Vb7" * 9,
        }.items():
            patch.setenv(name, value)
        patch.setattr(SshTransport.__init__, "__kwdefaults__", {**SshTransport.__init__.__kwdefaults__, "ssh_path": ssh})
        patch.setattr(settings_db, "DB_PATH", home / "settings.db")
        patch.setattr(checkpoint, "CHECKPOINT_DIR", home / "checkpoints")
        settings_db.init_db(force=True)
        settings_db.put_category("llm", {"tool_loop_enabled": True, "project_dir": str(files), "execute_code": True,
                                         "execute_code_image": image, "execute_code_target": MACHINE, **settings})
        settings_db.put_category("memory", {"session_titles": False})
        patch.setattr(session_index, "index_session", lambda *_a, **_k: None)
        with TestClient(web.app) as client:
            hub = Hub(client, web.orch, files, model)
            hub.new_chat(hub.chat)
            yield hub
            estop.disengage()
    model.stop()
    os.environ.clear()
    os.environ.update(before)


@contextlib.contextmanager
def booted_with_stand_ins(home: Path, **settings):
    from agents.core.sandbox import Sandbox

    ctl = home / "ctl"
    (ctl / "bin").mkdir(parents=True)
    for path, text in ((home / "ssh", SSH.format(ctl=ctl)),
                       (ctl / "bin" / "docker", DOCKER.format(python=sys.executable, ctl=str(ctl)))):
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)
    key = home / "identity"
    key.write_text("the-private-key-stays-here", encoding="ascii")
    row = {"user": "me", "hostname": "far.test", "roots": ["/"], "identity_file": str(key)}
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Sandbox, "_check_docker", lambda self: False)
        patch.setattr(Sandbox, "_check_wasmtime", lambda self: False)
        with booted(home, row=row, known_hosts="far.test ssh-ed25519 AAAAfirst\n", ssh=str(home / "ssh"), **settings) as hub:
            hub.ctl, hub.row = ctl, row
            yield hub
