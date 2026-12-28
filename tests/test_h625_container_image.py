"""H625 — the container people run: what the image carries, where it keeps what is theirs, how it is used.

The live journey (dashboard, terminal chat, logs, restart, backup, restore) needs a Docker and runs in
``.github/workflows/container-acceptance.yml`` through ``scripts/container_acceptance.py``. Here is what
can be held without one: the build context, the image definitions, the shell scripts against stand-ins
that record what they are asked, and the hub's own part.
"""

import json
import os
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath

import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent
DOCKER = REPO / "deploy" / "docker"
COMPOSE = ("docker-compose.quickstart.yml", "docker-compose.windows.yml", "docker-compose.yml")
_CONTAINER_ENTRYPOINT_POSIX = pytest.mark.skipif(
    os.name != "posix",
    reason="windows-lane container-entrypoint: Linux Docker image entrypoint.sh requires POSIX sh/setpriv/usermod",
)


# ── the build context ─────────────────────────────────────────────────────────

def _rules() -> list[tuple[bool, re.Pattern]]:
    """``.dockerignore`` read the way Docker reads it: from the top, ``**`` for any folders, the last match wins."""
    rules = []
    for line in (REPO / ".dockerignore").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        keep, pattern = line.startswith("!"), line.removeprefix("!").strip("/")
        text = "".join({"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}.get(part, re.escape(part))
                       for part in re.split(r"(\*\*/|\*\*|\*|\?)", pattern))
        rules.append((keep, re.compile(text)))
    return rules


def _reaches_the_image(name: str, rules=None) -> bool:
    kept = True
    parts = PurePosixPath(name).parts
    paths = ["/".join(parts[:n]) for n in range(1, len(parts) + 1)]      # a folder takes what is in it along
    for keep, pattern in _rules() if rules is None else rules:
        if any(pattern.fullmatch(path) for path in paths):
            kept = keep
    return kept


PRIVATE = (".env", ".env.local", "apps/jarvis-os/.env", ".git/config", ".git/objects/ab/cd", "memory_logs/settings.db",
           "memory_logs-profiles/work/settings.db", "agents/memory_logs/x.json", "data/notes.txt", "agents/data/corpus.txt",
           "agents/jarvis/SOUL.local.md", "agents/_identity/IDENTITY.local.md", "agents/friday/HEARTBEAT.local.md",
           "skills/imported/mine/SKILL.md", "apps/jarvis-os/config.json", "apps/jarvis-os/vault/note.md", "backups/a.tar.gz.enc",
           "saved/jarvis-backup-20261228T000000_1Z_ab.tar.gz.enc", "saved/backup.cipher.key",
           "x/y/session.db", "x/y/session.db-wal", "logs/jarvis.log", ".mcp.json", ".claude/worktrees/a/.env", "nerva-old.zip",
           ".venv/bin/python", "node_modules/a/index.js", "frontend/node_modules/a/index.js", "agents/core/__pycache__/a.pyc")


def test_the_build_context_never_carries_personal_state():
    rules = _rules()
    assert [name for name in PRIVATE if _reaches_the_image(name, rules)] == []


def test_the_image_gets_every_file_that_git_keeps():
    """An ignore pattern that is too wide would take a part of the program away without a word."""
    names = subprocess.run(["git", "ls-files", "-z"], cwd=REPO, capture_output=True, check=True).stdout.decode("utf-8").split("\0")
    rules = _rules()
    assert [name for name in names if name and not _reaches_the_image(name, rules)] == []


def test_what_git_does_not_keep_an_image_does_not_carry():
    """Each pattern of ``.gitignore`` has its counterpart: a name that matches one matches the other."""
    rules, carried = _rules(), []
    for line in (REPO / ".gitignore").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line[0] in "#!":
            continue
        name = line.strip("/").replace("*", "x") + ("/file" if line.endswith("/") else "")
        places = [name] if "/" in line.rstrip("/") else [name, f"some/folder/{name}"]
        carried += [place for place in places if _reaches_the_image(place, rules)]
    assert carried == []


# ── the image definitions ─────────────────────────────────────────────────────

def _images() -> list[tuple[str, list[str]]]:
    found = [("Dockerfile", (REPO / "Dockerfile").read_text(encoding="utf-8").splitlines())]
    for name in COMPOSE:
        for service, body in yaml.safe_load((REPO / name).read_text(encoding="utf-8"))["services"].items():
            if isinstance(body.get("build"), dict):
                found.append((f"{name}:{service}", body["build"]["dockerfile_inline"].splitlines()))
    return found


def _ours(name: str) -> dict[str, dict]:
    services = yaml.safe_load((REPO / name).read_text(encoding="utf-8"))["services"]
    return {key: body for key, body in services.items() if isinstance(body.get("build"), dict)}


def test_every_image_has_the_nerva_command():
    images = _images()
    assert len(images) == 5
    for name, lines in images:
        link = [line for line in lines if line.startswith("RUN ") and "/usr/local/bin/nerva" in line]
        assert len(link) == 1 and "chmod 755 /app/deploy/docker/nerva.sh" in link[0], name
        assert lines.index("COPY . .") < lines.index(link[0]), name


def _asked(command: list[str], port: str | None) -> str:
    """The address the health check asks, from running its own program against a stand-in for urlopen."""
    program = ("import urllib.request, types\n"
               "def ask(url, timeout=None):\n    print(url)\n    return types.SimpleNamespace(status=200)\n"
               f"urllib.request.urlopen = ask\nexec({command[-1]!r})")
    env = {key: value for key, value in os.environ.items() if key not in ("JARVIS_PORT", "NERVA_PORT")}
    done = subprocess.run([sys.executable, "-c", program], env={**env, **({"JARVIS_PORT": port} if port else {})},
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def test_the_health_check_asks_the_port_the_hub_is_on():
    checks = [_ours(name)[service]["healthcheck"]["test"]
              for name, service in zip(COMPOSE, ("nerva", "nerva", "jarvis"), strict=True)]
    said = (REPO / "Dockerfile").read_text(encoding="utf-8")
    checks.append([re.search(r'CMD python -c "(.+)"$', said, re.M)[1]])
    assert len({check[-1] for check in checks}) == 1              # one program, so one run of it is enough
    assert _asked(checks[0], "18080") == "http://127.0.0.1:18080/readyz"
    assert _asked(checks[0], None) == "http://127.0.0.1:8080/readyz"


@pytest.mark.parametrize("name", COMPOSE)
def test_a_stop_gives_the_hub_longer_than_it_takes_to_finish_and_its_log_has_a_limit(name):
    drain = int(re.search(r'env_int\("JARVIS_SHUTDOWN_TIMEOUT", (\d+)\)', (REPO / "serve.py").read_text(encoding="utf-8"))[1])
    for service, body in _ours(name).items():
        grace = re.fullmatch(r"(\d+)s", str(body.get("stop_grace_period")))
        assert grace and int(grace[1]) > drain, service
        options = body["logging"]["options"]
        assert options["max-size"] and int(options["max-file"]) > 1, service


# ── the shell scripts, against stand-ins that record what they are asked ──────

STUBS = {
    "id": 'case "$*" in "-u"|"-g") echo "$STUB_UID" ;; "-u nerva"|"-g nerva") echo 1000 ;; *) echo 0 ;; esac',
    "stat": 'case "$2" in "%u") echo "$STUB_OWNER" ;; "%g") echo "${STUB_GROUP:-$STUB_OWNER}" ;; *) echo "$STUB_OWNER:$STUB_OWNER" ;; esac',
    "setpriv": 'echo "setpriv $*" >> "$STUB_LOG"; while [ "$1" != "--" ]; do shift; done; shift; STUB_UID=1000 exec "$@"',
    "python": 'printf "%s\\n" "$HOME" "${JARVIS_USER_HOME-unset}" "${NERVA_USER_HOME-unset}" "$*" > "$STUB_SAW"',
    "mkdir": 'echo "mkdir $*" >> "$STUB_LOG"', "chown": 'echo "chown $*" >> "$STUB_LOG"', "groupmod": ":", "usermod": ":",
}


def _call(tmp_path: Path, script: str, *words: str, uid: str = "0", owner: str = "1000", **env: str):
    stubs = tmp_path / "bin"
    stubs.mkdir(exist_ok=True)
    for name, body in STUBS.items():
        (stubs / name).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        (stubs / name).chmod(0o755)
    log, saw, data = tmp_path / "log", tmp_path / "saw", tmp_path / "volume"
    log.write_text("", encoding="utf-8")
    saw.unlink(missing_ok=True)
    data.mkdir(exist_ok=True)
    command = ["sh", str(DOCKER / "entrypoint.sh"), "python", "serve.py"] if script == "entrypoint.sh" else [str(tmp_path / "nerva"), *words]
    if script == "nerva.sh" and not (tmp_path / "nerva").is_symlink():
        (tmp_path / "nerva").symlink_to(DOCKER / "nerva.sh")          # as the image has it
    environ = {"PATH": f"{stubs}:/usr/bin:/bin", "HOME": "/root", "JARVIS_HOME": str(data), "STUB_LOG": str(log),
               "STUB_SAW": str(saw), "STUB_UID": uid, "STUB_OWNER": owner, **env}
    done = subprocess.run(command, env={key: value for key, value in environ.items() if value != "-"},
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    return done, log.read_text(encoding="utf-8"), saw.read_text(encoding="utf-8").splitlines() if saw.exists() else []


@_CONTAINER_ENTRYPOINT_POSIX
@pytest.mark.parametrize("script", ["entrypoint.sh", "nerva.sh"])
@pytest.mark.parametrize("uid", ["0", "1000"])
def test_the_hub_and_the_command_keep_keys_skills_and_own_texts_in_the_volume(tmp_path, script, uid):
    done, _log, saw = _call(tmp_path, script, "status", uid=uid)
    assert done.returncode == 0, done.stderr
    assert saw[:3] == [str(tmp_path / "volume")] * 2 + ["unset"]


@_CONTAINER_ENTRYPOINT_POSIX
@pytest.mark.parametrize("given, home, jarvis, nerva", [
    ({"HOME": "/srv/me"}, "/srv/me", "{data}", "unset"),                                   # the owner's own choice
    ({"HOME": "/"}, "{data}", "{data}", "unset"),                                          # --user with an unknown account
    ({"HOME": "-"}, "{data}", "{data}", "unset"),
    ({"NERVA_USER_HOME": "/data/mine"}, "{data}", "unset", "/data/mine"),                  # never both spellings
    ({"JARVIS_USER_HOME": "/data/mine"}, "{data}", "/data/mine", "unset"),
    ({"NERVA_USER_HOME": ""}, "{data}", "unset", "{data}"),                                # an empty line in .env
    ({"NERVA_USER_HOME": "", "JARVIS_USER_HOME": ""}, "{data}", "unset", "{data}"),
])
def test_a_folder_the_owner_names_is_left_alone(tmp_path, given, home, jarvis, nerva):
    done, _log, saw = _call(tmp_path, "nerva.sh", "status", **given)
    assert done.returncode == 0, done.stderr
    assert saw[:3] == [text.format(data=tmp_path / "volume") for text in (home, jarvis, nerva)]


@_CONTAINER_ENTRYPOINT_POSIX
@pytest.mark.parametrize("owner, account", [("1234", "1234"), ("1000", "1000"), ("0", "1000")])
def test_a_command_typed_through_docker_exec_runs_as_the_owner_of_the_data(tmp_path, owner, account):
    """``docker exec`` enters as root. A volume that is root's has no hub yet: then it is the image's user, never root."""
    done, log, saw = _call(tmp_path, "nerva.sh", "backup", "create", "--label", "two words", owner=owner)
    assert done.returncode == 0, done.stderr
    assert f"--reuid={account} --regid={account}" in log and "--no-new-privs" in log and "--bounding-set=-all" in log
    assert saw[3] == "/app/scripts/nerva.py backup create --label two words"


@_CONTAINER_ENTRYPOINT_POSIX
def test_a_command_in_a_container_started_without_root_changes_no_account(tmp_path):
    done, log, saw = _call(tmp_path, "nerva.sh", "status", uid="1000", owner="1234")
    assert done.returncode == 0 and log == "" and saw[3] == "/app/scripts/nerva.py status"


@_CONTAINER_ENTRYPOINT_POSIX
def test_the_hub_may_write_the_copy_that_a_forget_makes_beside_the_data(tmp_path):
    """The folder lies beside the volume, where only root can make one: without it a forget fails."""
    from agents.core import backup

    beside = backup.pre_forget_dir(tmp_path / "volume")
    _done, log, _saw = _call(tmp_path, "entrypoint.sh", owner="0")
    assert f"mkdir -p {beside}" in log and f"chown -hR 1000:1000 {beside}" in log


# ── the hub's own part ────────────────────────────────────────────────────────

def test_one_volume_for_everything_gets_folders_and_no_second_settings_file(tmp_path, monkeypatch):
    from agents.core import paths

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("JARVIS_USER_HOME", str(tmp_path / "data") + "/")
    monkeypatch.delenv("JARVIS_PROFILE", raising=False)
    assert paths.ensure_user_home() == tmp_path / "data"
    assert sorted(path.name for path in (tmp_path / "data").iterdir()) == ["skills", "souls"]
    # every other installation keeps its folder as it was
    monkeypatch.setenv("JARVIS_HOME", "")
    monkeypatch.setenv("JARVIS_USER_HOME", str(tmp_path / "documents"))
    paths.ensure_user_home()
    assert sorted(path.name for path in (tmp_path / "documents").iterdir()) == [".env", "README.md", "memory", "skills", "souls"]


def test_your_own_skills_and_texts_are_in_the_backup_of_a_container(tmp_path, monkeypatch):
    from agents.core import backup, paths

    data = tmp_path / "data"
    monkeypatch.setenv("JARVIS_HOME", str(data))
    monkeypatch.setenv("JARVIS_USER_HOME", str(data))
    monkeypatch.setenv("HOME", str(data))
    monkeypatch.setenv("USERPROFILE", str(data))
    for name in ("JARVIS_KEY_DIR", "JARVIS_BACKUP_KEY", "JARVIS_SECRET_KEY", "JARVIS_PROFILE"):
        monkeypatch.setenv(name, "")
    paths.ensure_user_home()
    mine = paths.user_souls_dir() / "jarvis" / "SOUL.local.md"
    mine.parent.mkdir(parents=True)
    mine.write_text("You are calm.\n", encoding="utf-8")
    skill = paths.user_skills_dir() / "tea" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: tea\ndescription: makes tea\n---\n", encoding="utf-8")

    made = backup.create_backup()
    key = data / ".config" / "jarvis" / "backup.cipher.key"
    assert key.is_file() and str(key) in made["key_note"]
    new = tmp_path / "new"
    backup.restore_backup(made["archive"], str(new))
    assert (new / "souls/jarvis/SOUL.local.md").read_text(encoding="utf-8") == "You are calm.\n"
    assert (new / "skills/tea/SKILL.md").is_file()
    assert not list(new.rglob("backup.cipher.key"))                   # the key is never in what it opens


def _container(data, monkeypatch):
    for name in ("JARVIS_HOME", "JARVIS_USER_HOME", "HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(data))
    for name in ("JARVIS_KEY_DIR", "JARVIS_BACKUP_KEY", "JARVIS_SECRET_KEY", "JARVIS_AUDIT_KEY", "JARVIS_PROFILE"):
        monkeypatch.setenv(name, "")


def _signed(data):
    from agents.core.security.anchor import IntentLog

    return IntentLog(data / "security" / "intent_log.json")


def test_the_audit_log_still_verifies_after_a_forget_in_a_container(tmp_path, monkeypatch):
    """The key directory is in the volume there. The logs stay after a forget, so what signs them has to stay too."""
    from agents.core import data_purge
    from agents.core.workspace import audit

    data = tmp_path / "data"
    _container(data, monkeypatch)
    _signed(data).record("owner", "started", "a test")
    audit.key_path().write_text("the key of the company's trail", encoding="utf-8")
    kept = next(row for row in data_purge.preview(str(data))["kept"] if row["name"] == ".config")
    assert kept["files"] == 2                                          # what the page says before the button is pressed
    report = data_purge.purge_data(source_root=str(data), backup_first=False)
    assert report["ok"] and _signed(data).verify()["ok"]                # a new process, as after a restart
    assert audit.key_path().read_text(encoding="utf-8") == "the key of the company's trail"


@pytest.mark.parametrize("carried", [False, True], ids=["archive of this version", "archive that carries the key"])
def test_a_backup_of_another_container_does_not_break_the_audit_log_of_this_one(tmp_path, monkeypatch, carried):
    """A restore keeps this computer's log, so it keeps the key of that log. No backup carries one."""
    from agents.core import archive_safe, backup

    other, data = tmp_path / "other", tmp_path / "data"
    _container(other, monkeypatch)
    _signed(other).record("owner", "started", "there")
    if carried:
        monkeypatch.setattr(backup, "_archivable_files", lambda src, setting=None: archive_safe.collect_regular_files(src))
    archive = backup.create_backup(out_dir=str(tmp_path / "saved"))["archive"]
    names: set = set()
    backup.verify_backup(archive, names=names)
    assert ((".config", "jarvis", "intent_log.key") in names) is carried
    key = (other / ".config/jarvis/backup.cipher.key").read_bytes()

    _container(data, monkeypatch)
    _signed(data).record("owner", "started", "here")
    (data / ".config/jarvis/backup.cipher.key").write_bytes(key)        # copied over, as docs/CONTAINER.md says
    assert backup.restore_backup(archive, str(data), force=True)["ok"]
    assert _signed(data).verify() == {"ok": True, "bad_seq": None, "n": 1}


@pytest.fixture
def volume(tmp_path, monkeypatch):
    """A data root whose neighbours this account may not write, as ``/data`` right under ``/``."""
    top = tmp_path / "top"
    root = top / "data"
    root.mkdir(parents=True)
    real = os.access
    monkeypatch.setattr(os, "access", lambda path, mode, **k: False if Path(path) == top and mode & os.W_OK else real(path, mode, **k))
    monkeypatch.setenv("JARVIS_HOME", str(root))
    monkeypatch.setenv("JARVIS_PROFILE", "")
    yield root
    assert [path.name for path in top.iterdir()] == ["data"]              # nothing was written beside it


def test_telegram_can_poll_from_a_container_and_only_one_hub_does(volume):
    """Without a place for this lock the channel refused to start: ``polling_claim_unavailable``."""
    from agents.core.channels.polling_claims import ClaimUnavailable, acquire_telegram_claim

    claim = acquire_telegram_claim("not-a-real-one")
    try:
        with pytest.raises(ClaimUnavailable) as second:
            acquire_telegram_claim("not-a-real-one")
        assert second.value.reason == "busy"
        assert [path.name for path in (volume / ".locks").iterdir()] == ["channel-claims"]
    finally:
        claim.release()


def test_files_are_kept_and_forgotten_in_a_container_and_the_lock_outlives_both(volume):
    from agents.core import backup, data_purge
    from agents.core.artifact_store import BinaryArtifactStore

    BinaryArtifactStore().put(b"%PDF-1.4\n%%EOF")
    lock = volume / ".locks" / "artifacts.lock"
    before = lock.stat()
    assert lock not in backup._archivable_files(volume)[0]
    data_purge.purge_data(source_root=str(volume), backup_first=False)
    assert BinaryArtifactStore().all() == []
    assert (lock.stat().st_ino, lock.stat().st_dev) == (before.st_ino, before.st_dev)


def test_a_data_folder_with_room_beside_it_keeps_its_lock_where_it_was(tmp_path):
    from agents.core import paths

    assert paths.lock_beside(tmp_path / "data", "artifacts.lock") == tmp_path / ".data-artifacts.lock"
    assert paths.lock_beside(tmp_path / "not" / "there" / "data", "x") == tmp_path / "not" / "there" / ".data-x"
    assert not (tmp_path / "data").exists()


def test_a_process_with_room_beside_the_data_takes_the_lock_of_one_without(volume, monkeypatch):
    """A hub that its service manager keeps out of the neighbour folder, and a command in a terminal that may write there."""
    from agents.core import paths

    held = paths.lock_beside(volume, "artifacts.lock")
    held.touch()
    monkeypatch.setattr(os, "access", lambda *_a, **_k: True)
    assert paths.lock_beside(volume, "artifacts.lock") == held


def test_an_update_asked_for_in_a_container_is_refused_with_the_way_that_works(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    from agents import web
    from agents.core import hub_update
    from agents.core.routers import ops

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setenv("JARVIS_ADMIN_TOKEN", "adm-h625")
    monkeypatch.setattr(hub_update, "_container", lambda: ("docker", "/.dockerenv"))
    queued = []
    monkeypatch.setattr(ops, "get_orch", lambda: SimpleNamespace(audit=None, autonomy=SimpleNamespace(
        queue=SimpleNamespace(add=lambda *a, **k: queued.append(a)))))
    reply = TestClient(web.app).post("/api/admin/ops/update/apply", json={}, headers={"X-Admin-Token": "adm-h625"})
    said = reply.json()
    assert reply.status_code == 409 and said["error"] == "container" and queued == []
    assert "it runs in a container" in said["detail"] and "up --build -d" in said["detail"]
    assert "on the computer that runs the container" in said["detail"]


# ── the page and the live check ───────────────────────────────────────────────

def _blocks(name: str) -> str:
    return "\n".join(re.findall(r"```\w*\n(.*?)```", (REPO / name).read_text(encoding="utf-8"), re.S))


def test_the_container_page_covers_each_mode_and_names_only_commands_that_exist():
    from agents.cli import nerva

    page = (REPO / "docs" / "CONTAINER.md").read_text(encoding="utf-8")
    for heading in ("The dashboard", "The terminal", "What stays", "Settings", "The log", "Backup and restore",
                    "Update", "A model on this computer", "Limits for the container", "More programs in the image"):
        assert re.search(rf"^## {heading}", page, re.M), heading
    said = _blocks("docs/CONTAINER.md")
    commands = re.findall(r"exec (?:-T )?nerva nerva ([^\n|]+)", said) + re.findall(r"run --rm nerva nerva ([^\n|]+)", said)
    assert len(commands) >= 6 and any(words.startswith("chat -i") for words in commands)
    parser = nerva.build_parser()
    for words in commands:
        import shlex

        parser.parse_args(shlex.split(words.split("#")[0]))
    for name in re.findall(r"-f (\S+\.yml)", said):
        assert (REPO / name).is_file() or name == "docker-compose.mine.yml", name


def test_the_live_check_runs_for_each_compose_file_and_cannot_pass_without_docker(tmp_path):
    workflow = yaml.safe_load((REPO / ".github/workflows/container-acceptance.yml").read_text(encoding="utf-8"))
    job = workflow["jobs"]["container"]
    runs = " ".join(step.get("run", "") for step in job["steps"])
    assert "scripts/container_acceptance.py --only ${{ matrix.part }}" in runs
    sys.path.insert(0, str(REPO / "scripts"))
    try:
        import container_acceptance as live
    finally:
        sys.path.remove(str(REPO / "scripts"))
    assert set(job["strategy"]["matrix"]["part"]) == set(live.PARTS)
    assert set(live.PARTS.values()) == set(COMPOSE)
    assert all(not _reaches_the_image(name) for name in live.PRIVATE)
    done = subprocess.run([sys.executable, "scripts/container_acceptance.py", "--report", str(tmp_path / "r.json")], cwd=REPO,
                          env={**os.environ, "DOCKER_HOST": "tcp://127.0.0.1:9", "DOCKER_CONTEXT": ""}, capture_output=True, text=True, timeout=120)
    assert done.returncode == 2 and "Nothing was checked" in done.stdout or os.name == "nt"
    assert not (tmp_path / "r.json").exists()
    assert json.dumps(sorted(workflow[True])) == json.dumps(sorted(["pull_request", "schedule", "workflow_dispatch"]))
