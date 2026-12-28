"""H625 — run Nerva as a container for real: dashboard, terminal chat, restart, backup, restore, removal.

The unit tests read the compose files and run the entrypoint against stand-ins. This program uses the
Docker of this computer: it copies the checkout into an empty folder, puts things beside it that no
image may carry, and then does what ``docs/CONTAINER.md`` and ``docs/SERVICE_LIFECYCLE.md`` tell a
person to do. ``.github/workflows/container-acceptance.yml`` runs it. On your own computer:

    python scripts/container_acceptance.py                      # docker-compose.quickstart.yml
    python scripts/container_acceptance.py --only windows       # docker-compose.windows.yml
    python scripts/container_acceptance.py --only stack         # docker-compose.yml: the hub and its coordinator

It needs a Docker with Compose, the network for the build, and about 1.5 GB on the disk. Each run has a
project name, a port and volumes of its own, which it removes at the end: a Nerva you run in Docker is
not touched. The model is a stand-in on this computer's loopback, so nothing is sent to a provider.
Behind a proxy that opens TLS, name a compose file that teaches pip its certificate with ``--override``.

Exit 0 only when every step passed.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import secrets
import select
import shutil
import socket
import subprocess  # nosec B404 - docker with argument lists, no shell; that is what it is for
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PARTS = {"quickstart": "docker-compose.quickstart.yml", "windows": "docker-compose.windows.yml",
         "stack": "docker-compose.yml"}
#: What the owner of a checkout has in it and no image may carry. Each file holds the run's mark.
PRIVATE = (".env.local", "memory_logs/settings.db", "memory_logs/session_1.json", "data/notes.txt", ".git/config",
           "agents/jarvis/SOUL.local.md", "agents/data/corpus.txt", "skills/imported/mine/SKILL.md",
           "apps/jarvis-os/config.json", "apps/jarvis-os/vault/note.md", "backups/old.tar.gz", "logs/jarvis.log",
           ".mcp.json", ".venv/lib/private.py", "frontend/node_modules/private/index.js")
ANSWER = "Answered by the stand-in model."
#: An account that no image has: the files in the volume have to be this one's.
ACCOUNT = "12345"
SETTING = "autonomy.daily_ceiling"
READY_S, STEP_S, BUILD_S = 180, 300, 1800


class StepFailed(RuntimeError):
    """A step did not do what it has to do."""


def need(held: object, words: str) -> None:
    if not held:
        raise StepFailed(words)


# ── a model server on this computer ───────────────────────────────────────────

@contextlib.contextmanager
def stand_in_model() -> Iterator[str]:
    """The address of a server that speaks LM Studio's dialect and always gives :data:`ANSWER`."""
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args) -> None:
            return

        def _send(self, status: int, body: str, kind: str = "application/json") -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body.encode())))
            self.end_headers()
            self.wfile.write(body.encode())

        def do_GET(self) -> None:  # noqa: N802 - the name http.server calls
            known = self.path == "/v1/models"
            self._send(200 if known else 404, json.dumps({"data": [{"id": "stand-in"}]} if known else {}))

        def do_POST(self) -> None:  # noqa: N802
            asked = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            usage = {"prompt_tokens": 7, "completion_tokens": 5, "total_tokens": 12}
            if not asked.get("stream"):
                said = {"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": ANSWER}}
                return self._send(200, json.dumps({"model": "stand-in", "usage": usage, "choices": [said]}))
            parts = [{"choices": [{"index": 0, "delta": {"content": ANSWER}, "finish_reason": None}]},
                     {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}], "usage": usage}]
            lines = [f"data: {json.dumps(part)}\n\n" for part in parts]
            return self._send(200, "".join(lines) + "data: [DONE]\n\n", "text/event-stream")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


# ── one compose project ───────────────────────────────────────────────────────

class Project:
    """A compose file of the copied checkout, under a name, a port and volumes of its own."""

    def __init__(self, folder: Path, part: str, service: str, log: Callable[[str], None], overrides: list[Path]):
        self.folder, self.service, self.log = folder, service, log
        self.name = f"nerva-acceptance-{secrets.token_hex(4)}"
        self.port = free_port()
        mine = folder / f"{self.name}.yml"
        lines = ["services:", f"  {service}:", "    environment:"]
        if part == "windows":
            lines = ["services:", f"  {service}:", "    ports: !override", f'      - "127.0.0.1:{self.port}:8080"']
        else:
            lines.append(f'      JARVIS_PORT: "{self.port}"')
        mine.write_text("\n".join(lines) + "\n", encoding="utf-8")
        files = [folder / PARTS[part], *overrides, mine]
        self.argv = ["docker", "compose", "--project-name", self.name, "--project-directory", str(folder),
                     *(word for file in files for word in ("-f", str(file)))]

    def compose(self, *words: str, ok: bool = True, timeout: float = STEP_S) -> str:
        return self._run([*self.argv, *words], ok, timeout)

    def docker(self, *words: str, ok: bool = True) -> str:
        return self._run(["docker", *words], ok, STEP_S)

    def _run(self, argv: list[str], ok: bool, timeout: float) -> str:
        done = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True,  # nosec B603
                              encoding="utf-8", errors="replace", timeout=timeout, check=False)
        self.log(f"$ {' '.join(argv)}\n{done.stdout}{done.stderr}(exit {done.returncode})")
        if ok:
            need(done.returncode == 0, f"{' '.join(argv[-6:])}: exit {done.returncode}\n{(done.stdout + done.stderr)[-3000:]}")
        return done.stdout + (done.stderr if not ok else "")

    def nerva(self, *words: str, ok: bool = True, service: str = "") -> str:
        """``docker compose exec SERVICE nerva …``, as the pages tell a person to type it."""
        return self.compose("exec", "-T", service or self.service, "nerva", *words, ok=ok)

    def shell(self, line: str, *, service: str = "", ok: bool = True) -> str:
        return self.compose("exec", "-T", service or self.service, "sh", "-c", line, ok=ok)

    def container(self, service: str = "") -> str:
        return self.compose("ps", "--all", "--quiet", service or self.service).strip()

    def seen(self, what: str, service: str = "") -> str:
        return self.docker("inspect", "--format", what, self.container(service)).strip()

    def get(self, path: str, headers: dict[str, str] | None = None, *, host: str = "127.0.0.1") -> tuple[int, str]:
        return self.ask("GET", path, headers, host=host)

    def ask(self, method: str, path: str, headers: dict[str, str] | None = None, body: object = None, *,
            host: str = "127.0.0.1") -> tuple[int, str]:
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(f"http://{host}:{self.port}{path}", data=data, method=method,  # noqa: S310
                                         headers={**({"Content-Type": "application/json"} if data else {}), **(headers or {})})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))     # this computer, never a proxy
        try:
            with opener.open(request, timeout=30) as reply:
                return reply.status, reply.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace")

    def ready(self) -> None:
        def answers() -> bool:
            with contextlib.suppress(urllib.error.URLError, OSError):
                return self.get("/readyz")[0] == 200
            return False

        if not until(answers, READY_S):
            raise StepFailed(f"not ready within {READY_S} s:\n{self.compose('logs', '--tail', '60', ok=False)}")

    def backup(self, label: str) -> str:
        made = json.loads(self.nerva("backup", "create", "--label", label, "--json"))
        return Path(made["archive"]).name

    def gone(self) -> None:
        """Take away everything this run made, whatever state it is in."""
        self.compose("down", "--volumes", "--remove-orphans", "--rmi", "local", "--timeout", "20", ok=False)


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def until(holds: Callable[[], bool], seconds: float, pause: float = 1.0) -> bool:
    end = time.monotonic() + seconds
    while not (held := holds()) and time.monotonic() < end:
        time.sleep(pause)
    return held


def other_address() -> str:
    """An address of this computer that is not its loopback, or "" when it has none."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))          # nothing is sent: it only chooses the way out
        except OSError:
            return ""
        return probe.getsockname()[0]


def reaches(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=3):
            return True
    except OSError:
        return False


def typed(argv: list[str], lines: list[tuple[str, str]], seconds: float = 60) -> tuple[str, int]:
    """Run *argv* on a terminal of its own; type each line once what comes before it is on the screen."""
    import fcntl
    import pty
    import struct
    import termios

    pid, screen = pty.fork()
    if pid == 0:                                                     # the child is only the program
        os.execvp(argv[0], argv)  # nosec B606
    fcntl.ioctl(screen, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
    shown, waiting, end, at = "", list(lines), time.monotonic() + seconds, 0
    try:
        while time.monotonic() < end:
            if select.select([screen], [], [], 0.2)[0]:
                try:
                    new = os.read(screen, 65536)
                except OSError:                                      # the program closed its terminal
                    break
                if not new:
                    break
                if b"\x1b[6n" in new:                                # "where is the cursor?", as a terminal answers
                    os.write(screen, b"\x1b[1;1R")
                shown += re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", new.decode("utf-8", "replace"))
            if waiting and waiting[0][0] in shown[at:]:
                at = len(shown)
                os.write(screen, waiting.pop(0)[1].encode() + b"\r")
    finally:
        os.close(screen)
        with contextlib.suppress(ProcessLookupError):
            if time.monotonic() >= end:
                os.kill(pid, 9)
        status = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
    return shown, status


# ── the run ───────────────────────────────────────────────────────────────────

class Run:
    def __init__(self, folder: Path, model: str, overrides: list[Path], log: Callable[[str], None]):
        self.model, self.overrides, self.log = model, overrides, log
        self.steps: list[dict] = []
        self.projects: list[Project] = []
        self.mark = f"private-{secrets.token_hex(8)}"
        self.admin, self.user = f"adm-{secrets.token_hex(16)}", f"usr-{secrets.token_hex(16)}"
        self.folder = folder / "checkout"
        copy_checkout(self.folder)
        for name in PRIVATE:
            path = self.folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(self.mark + "\n", encoding="utf-8")
        self.settings()

    def settings(self, *more: str, tokens: bool = True) -> None:
        """The ``.env`` beside the compose file: the one place a person writes settings for a container."""
        lines = [f"NERVA_LM_STUDIO_URL={self.model}", f"PUID={ACCOUNT}", f"PGID={ACCOUNT}", f"ACCEPTANCE_NOTE={self.mark}", *more]
        if tokens:
            lines += [f"NERVA_ADMIN_TOKEN={self.admin}", f"NERVA_USER_TOKEN={self.user}"]
        (self.folder / ".env").write_text("\n".join(lines) + "\n", encoding="utf-8")

    def project(self, part: str, service: str) -> Project:
        made = Project(self.folder, part, service, self.log, self.overrides)
        self.projects.append(made)
        return made

    @contextlib.contextmanager
    def step(self, words: str) -> Iterator[None]:
        began = time.monotonic()
        row = {"step": words, "ok": False}
        self.steps.append(row)
        self.log(f"\n## {words}")
        try:
            yield
            row["ok"] = True
        finally:
            row["seconds"] = round(time.monotonic() - began, 1)
            print(f"{'ok  ' if row['ok'] else 'FAIL'} {row['seconds']:>6.1f} s  {words}", flush=True)

    # ── what holds for every hub in a container ───────────────────────────────

    def starts(self, it: Project, *services: str) -> None:
        with self.step("the documented command builds the image and starts Nerva"):
            it.compose("up", "--build", "-d", *services, timeout=BUILD_S)
            it.ready()

    def carries_nothing_private(self, it: Project) -> None:
        with self.step("the image holds the program and nothing of the owner's"):
            found = it.shell(f"grep -rlF {self.mark} /app; true")
            need(not found.strip(), f"these came into the image:\n{found}")
            need("absent" in it.shell("[ -e /app/.env ] || echo absent"), "the image has the owner's .env")
            for name in ("serve.py", "agents/web/v2/index.html", ".env.example"):
                it.shell(f"[ -s /app/{name} ]")

    def runs_as_the_owner(self, it: Project, *services: str) -> None:
        with self.step("Nerva runs without root and every file of the volume belongs to the chosen account"):
            for service in services or (it.service,):
                # [s] keeps the look itself, which has these words in its own command line, out of it
                ids = it.shell("for p in /proc/[0-9]*; do tr '\\0' ' ' < $p/cmdline 2>/dev/null | "
                               "grep -qE '^python.*([s]erve|[c]oordinator|[s]upervisor)[.]py' "
                               "&& awk '/^Uid/{print $2, $3}' $p/status; done; true", service=service)
                need(ids.split() and set(ids.split()) == {ACCOUNT}, f"{service} runs as {ids!r}")
            others = it.shell(f"find /data ! -user {ACCOUNT}")
            need(not others.strip(), f"not the owner's:\n{others}")

    def answers_at_home_only(self, it: Project) -> None:
        with self.step("the dashboard opens on this computer, asks for the key, and is not on the network"):
            status, page = it.get("/v2")
            need(status == 200 and "<div id=" in page, f"/v2 answers {status}: {page[:200]}")
            need(it.get("/api/admin/ops/update")[0] in (401, 403), "an admin page opens without the key")
            need(it.get("/api/admin/ops/update", {"X-Admin-Token": self.admin})[0] == 200, "the key from .env does not open it")
            if host := other_address():
                need(not reaches(host, it.port), f"port {it.port} is open on {host}")

    def stops(self, it: Project, *services: str) -> None:
        with self.step("a stop ends Nerva cleanly and in time, and the hub remembers it as a stop"):
            began = time.monotonic()
            it.compose("stop")
            took = time.monotonic() - began
            # 143 is the end by SIGTERM that a hub gives after it has finished; 137 would be Docker's kill
            codes = {name: it.seen("{{.State.ExitCode}}", name) for name in services or (it.service,)}
            need(set(codes.values()) <= {"0", "143"} and took < 20 * len(codes), f"{codes} after {took:.0f} s")
            it.compose("start")
            it.ready()
            said = it.compose("logs", "--no-log-prefix", it.service)
            last = [line for line in said.splitlines() if "the previous run started" in line][-1:]
            need(last and "stopped" in last[0], f"the hub does not remember the stop: {last}")

    def restores_in_place(self, it: Project) -> None:
        with self.step("an approved restore brings the old state back inside the running container"):
            it.nerva("config", "set", SETTING, "111")
            archive = it.backup("before")
            it.nerva("config", "set", SETTING, "222")
            container, began = it.container(), it.seen("{{.State.StartedAt}}")
            said = it.nerva("backup", "restore", archive)
            card = re.search(r"approval #(\d+)", said)
            need(card, f"no approval card: {said}")
            it.nerva("approvals", "accept", card[1])
            back = until(lambda: "last restore: " + archive in it.nerva("backup", "list", ok=False), 240, 3)
            need(back, f"not restored:\n{it.nerva('backup', 'list', ok=False)}")
            it.ready()
            need(it.nerva("config", "get", SETTING).strip() == "111", "the setting is not the one of the backup")
            need((it.container(), it.seen("{{.State.StartedAt}}")) == (container, began), "Docker made or started another container")

    # ── the three compose files ───────────────────────────────────────────────

    def quickstart(self) -> None:
        it = self.project("quickstart", "nerva")
        self.starts(it)
        self.carries_nothing_private(it)
        self.runs_as_the_owner(it)
        self.answers_at_home_only(it)
        with self.step("Docker's health check follows the port that was chosen"):
            need(until(lambda: it.seen("{{.State.Health.Status}}") == "healthy", 90, 2), it.seen("{{json .State.Health}}")[-1500:])
        with self.step("one question from the terminal is answered by the model on this computer"):
            need(ANSWER in it.nerva("chat", "-z", "Are you there?"), "no answer")
        with self.step("the interactive chat works in the container's terminal"):
            shown, status = typed([*it.argv, "exec", it.service, "nerva", "chat", "-i"],
                                  [("nerva>", "hello from a terminal"), (ANSWER, "/exit")])
            self.log(shown)
            need(ANSWER in shown and status == 0, f"exit {status}:\n{shown[-2000:]}")
        with self.step("the log says what happened, holds no key, and its size is limited"):
            said = it.compose("logs", it.service)
            need("ready" in said and "/readyz" in said, "the log does not say that Nerva is ready")
            need(self.admin not in said and self.user not in said, "a key is in the log")
            need("max-size" in it.seen("{{json .HostConfig.LogConfig}}"), "Docker keeps the log without a limit")
        with self.step("settings, chats, your own texts and the backup key outlive the container"):
            it.nerva("config", "set", SETTING, "77")
            status, said = it.ask("PUT", "/api/admin/agents/jarvis/soul", {"X-Admin-Token": self.admin},
                                  {"content": "You are calm and precise.\n"})
            need(status == 200, f"your own text for an agent was not kept: {status} {said[:300]}")
            archive, first = it.backup("kept"), it.container()
            it.compose("down")
            it.compose("up", "-d")
            it.ready()
            need(it.container() != first, "the same container came back")
            need(it.nerva("config", "get", SETTING).strip() == "77", "the setting is gone")
            need("calm and precise" in it.get("/api/agents/jarvis/soul", {"X-Admin-Token": self.admin, "Authorization": f"Bearer {self.user}"})[1],
                 "your own text for an agent is gone")
            need("hello from a terminal" in it.nerva("sessions", "search", "terminal") or ANSWER in it.nerva("sessions", "search", "stand-in"),
                 "the chat is gone")
            it.nerva("backup", "verify", archive)             # opens only with the key it was made with
        self.restores_in_place(it)
        with self.step("a restore with Nerva stopped works from a container of its own"):
            archive = it.backup("stopped")
            it.nerva("config", "set", SETTING, "333")
            it.compose("stop")
            it.compose("run", "--rm", "-T", it.service, "nerva", "backup", "restore", archive, "--confirm", "RESTORE")
            it.compose("start")
            it.ready()
            need(it.nerva("config", "get", SETTING).strip() == "111", "the setting is not the one of the backup")
        self.moves(it)
        with self.step("the hub's account can take the lock that Telegram needs"):    # no key and no call: only the lock
            it.shell(f"setpriv --reuid={ACCOUNT} --regid={ACCOUNT} --clear-groups python -c 'from agents.core.channels.polling_claims "
                     "import acquire_telegram_claim; acquire_telegram_claim(\"none\").release()'")
        with self.step("the updater refuses in a container and says what to do instead"):
            for words in (("update", "apply"), ("update", "apply", "--offline", "--yes")):
                said = it.nerva(*words, ok=False)
                need("runs in a container" in said and "up --build -d" in said and "queued" not in said, said)
        self.stops(it)
        self.runs_as_the_owner(it)                            # after all that was done to it
        with self.step("\"forget me\" erases the chats, after one copy beside the data"):
            status, said = it.ask("POST", "/api/admin/forget", {"X-Admin-Token": self.admin}, {"confirm": "FORGET"})
            need(status == 200, f"{status} {said[:500]}")
            need("jarvis-backup-" in it.shell("ls /data-forget-archives"), "no copy was made")
            need("hello from a terminal" not in it.nerva("sessions", "search", "terminal"), "the chat is still there")
            it.compose("restart", it.service)                 # the log stays, and so does the key that signs it
            it.ready()
            log = json.loads(it.get("/api/security/audit/intent", {"X-User-Token": self.user})[1])
            need(log.get("verify", {}).get("ok") and log["verify"]["n"], f"the audit log does not verify after a forget: {str(log)[:500]}")
        with self.step("removing it takes the container and, only when asked, the data"):
            it.compose("down")
            volumes = it.docker("volume", "ls", "--quiet", "--filter", f"label=com.docker.compose.project={it.name}")
            need(volumes.strip(), "`down` took the data with it")
            it.compose("down", "--volumes")
            volumes = it.docker("volume", "ls", "--quiet", "--filter", f"label=com.docker.compose.project={it.name}")
            need(not volumes.strip(), f"left behind: {volumes}")

    def moves(self, it: Project) -> None:
        with self.step("the backup and its key bring everything back on an empty installation"):
            archive, saved = it.backup("move"), self.folder.parent / "saved"
            saved.mkdir()
            it.compose("cp", f"{it.service}:/data/backups/{archive}", str(saved / archive))
            it.compose("cp", f"{it.service}:/data/.config/jarvis/backup.cipher.key", str(saved / "backup.cipher.key"))
            new = self.project("quickstart", "nerva")
            new.compose("up", "--build", "-d", timeout=BUILD_S)
            new.ready()
            new.nerva("backup", "create")                     # makes the two folders
            new.compose("cp", str(saved / archive), f"nerva:/data/backups/{archive}")
            new.compose("cp", str(saved / "backup.cipher.key"), "nerva:/data/.config/jarvis/backup.cipher.key")
            new.compose("exec", "-T", "nerva", "chown", "-R", "nerva:nerva", "/data/backups", "/data/.config")
            new.compose("stop")
            new.compose("run", "--rm", "-T", "nerva", "nerva", "backup", "restore", archive, "--confirm", "RESTORE")
            new.compose("start")
            new.ready()
            need(new.nerva("config", "get", SETTING).strip() == "111", "the setting did not come along")
            need("calm and precise" in new.shell("cat /data/souls/jarvis/SOUL.local.md"), "your own text did not come along")
            new.gone()

    def windows(self) -> None:
        self.settings(tokens=False)
        it = self.project("windows", "nerva")
        with self.step("without a key Nerva refuses to start and says why"):
            it.compose("up", "--build", "-d", timeout=BUILD_S)
            need(until(lambda: "without authentication" in it.compose("logs", "nerva", ok=False), 60), "no refusal in the log")
            need(not reaches("127.0.0.1", it.port) or it_is_silent(it), "it serves without a key")
            it.compose("down")
        self.settings()
        self.starts(it)
        self.carries_nothing_private(it)
        self.runs_as_the_owner(it)
        self.answers_at_home_only(it)
        with self.step("the command finds the hub from inside the container"):
            need("channels:" in it.nerva("status"), "no status")
        self.restores_in_place(it)
        self.stops(it)

    def stack(self) -> None:
        it = self.project("stack", "jarvis")
        both = ("jarvis", "runtime-coordinator")
        self.starts(it, "--no-deps", *both)                   # its helpers are images of other projects
        self.carries_nothing_private(it)
        with self.step("the coordinator runs beside the hub, in its process space and on its data"):
            need(until(lambda: "coordinator" in it.compose("logs", "runtime-coordinator", ok=False), 60), "the coordinator says nothing")
            need(it.seen("{{.RestartCount}}", "runtime-coordinator") == "0", "the coordinator was started again and again")
        self.runs_as_the_owner(it, *both)
        self.restores_in_place(it)
        with self.step("after the restore the coordinator works on the restored data"):
            need(until(lambda: it.seen("{{.State.Running}} {{.RestartCount}}", "runtime-coordinator") == "true 0", 30),
                 it.compose("logs", "--tail", "40", "runtime-coordinator", ok=False))
        self.settings("NERVA_RUNTIME_COORDINATOR=0")
        with self.step("a coordinator that is switched off stays down instead of starting for ever"):
            it.compose("up", "-d", "--no-deps", *both)
            it.ready()
            need(until(lambda: '"disabled"' in it.shell("cat /app/logs/runtime.jsonl", service="runtime-coordinator", ok=False), 60),
                 it.compose("logs", "--tail", "40", "runtime-coordinator", ok=False))
            time.sleep(5)
            need(it.seen("{{.State.Running}} {{.RestartCount}}", "runtime-coordinator") == "true 0", "it was started again")
        self.stops(it, *both)


def it_is_silent(it: Project) -> bool:
    """Docker's own proxy can hold the port while nobody answers behind it."""
    with contextlib.suppress(urllib.error.URLError, OSError):
        it.get("/healthz")
        return False
    return True


def copy_checkout(target: Path) -> None:
    """The files git keeps or would keep, as they are now: what a person who cloned this has."""
    names = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=REPO,  # nosec B603 B607
                           capture_output=True, check=True).stdout.decode("utf-8", "surrogateescape").split("\0")
    for name in filter(None, names):
        source = REPO / name
        if source.is_file() and not source.is_symlink():
            (target / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target / name)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Nerva as a container for real, in a project of its own.")
    parser.add_argument("--only", choices=list(PARTS), action="append", help="this compose file (repeatable; default quickstart)")
    parser.add_argument("--override", type=Path, action="append", default=[], help="one more compose file for the build (repeatable)")
    parser.add_argument("--report", type=Path, help="write the steps as JSON here, with the full output beside it (.log)")
    parser.add_argument("--keep", action="store_true", help="leave the containers of a failed run for a look")
    args = parser.parse_args(argv)
    if os.name == "nt":
        print("This check needs a terminal of Linux or macOS: run it inside WSL, against the same Docker.")
        return 2
    if not shutil.which("docker") or subprocess.run(["docker", "info"], capture_output=True, check=False).returncode:  # nosec B603 B607
        print("There is no Docker that answers here (`docker info`). Nothing was checked.")
        return 2
    steps, output, problem = [], [], None
    with tempfile.TemporaryDirectory(prefix="nerva-container-", ignore_cleanup_errors=True) as folder, stand_in_model() as model:
        for part in args.only or ["quickstart"]:
            place = Path(folder).resolve() / part
            place.mkdir()
            this = Run(place, model, [path.resolve() for path in args.override], output.append)
            try:
                getattr(this, part)()
            except Exception as exc:  # noqa: BLE001 — every failure ends the run and is what it reports
                problem = f"{part}: {type(exc).__name__}: {exc}"
            finally:
                if not (problem and args.keep):
                    for project in this.projects:
                        project.gone()
            steps += [{"part": part, **row} for row in this.steps]
            if problem:
                break
    print(f"{sum(row['ok'] for row in steps)} of {len(steps)} steps passed" + (f"\n{problem}" if problem else ""), flush=True)
    if args.report:
        args.report.write_text(json.dumps({"ok": problem is None, "steps": steps}, indent=2), encoding="utf-8")
        args.report.with_suffix(".log").write_text("\n".join(output), encoding="utf-8")
    return 1 if problem or not steps else 0


if __name__ == "__main__":
    raise SystemExit(main())
