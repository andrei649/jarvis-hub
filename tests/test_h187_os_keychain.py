"""H187: the key that opens the stored secrets can be kept in the computer's keychain, and a provider key moves out of
``.env`` into the encrypted store, with neither of them ever written in plain text again.

``secret-tool`` is played by a small program here. The real keychains of the three systems are in
``test_h187_os_keychain_native.py``.
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import stat
import sys
from pathlib import Path

import pytest

from agents.cli.nerva import Context, main
from agents.core.secrets import SecretStore, SecretStoreError
from agents.core.security import key_places, os_keychain
from agents.core.security.os_keychain import KeychainError
from tests.support.rehearsal_hub import rehearsal
from tests.support.telegram_sink import TelegramSink

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="windows-lane os-posix-api: secret-tool is a program of "
                                "Linux, played by a #! script here; the native workflow has the other systems")
KEY = "sk-or-v1-" + "0123456789abcdef" * 4
TOOL = '''#!{python}
import json, os, sys
here = {folder!r}
with open(here + "/argv", "a") as file:
    file.write(json.dumps(sys.argv[1:]) + "\\n")
if os.path.exists(here + "/locked"):
    sys.exit(1)
items = json.load(open(here + "/items")) if os.path.exists(here + "/items") else {{}}
verb, item = sys.argv[1], sys.argv[-1]
if verb == "store":
    items[item] = sys.stdin.read()
    if os.path.exists(here + "/forgetful"):
        items = {{}}
elif verb == "clear":
    items.pop(item, None)
elif item in items:
    sys.stdout.write(items[item])
else:
    sys.exit(1)
json.dump(items, open(here + "/items", "w"))
'''


class Ring:
    """The keyring of one computer, and what its program was asked."""

    def __init__(self, folder: Path) -> None:
        folder.mkdir()
        self.folder = folder
        tool = folder / "secret-tool"
        tool.write_text(TOOL.format(python=sys.executable, folder=str(folder)), encoding="utf-8")
        tool.chmod(0o755)

    @property
    def items(self) -> dict:
        file = self.folder / "items"
        return json.loads(file.read_text()) if file.exists() else {}

    @property
    def argv(self) -> str:
        return (self.folder / "argv").read_text()

    def lock(self, on: bool = True) -> None:
        (self.folder / "locked").touch() if on else (self.folder / "locked").unlink()


def computer(monkeypatch, ring: Ring) -> None:
    """This process starts anew on the computer with *ring*."""
    monkeypatch.setenv("PATH", f"{ring.folder}{os.pathsep}/usr/bin{os.pathsep}/bin")
    monkeypatch.setattr(key_places, "_known", {})
    monkeypatch.setattr(key_places, "_failed", {})


@pytest.fixture
def ring(tmp_path, monkeypatch) -> Ring:
    ring = Ring(tmp_path / "ring")
    computer(monkeypatch, ring)
    return ring


@pytest.fixture
def root(tmp_path, monkeypatch) -> Path:
    """A data folder with three stores that each hold something, and a home of its own."""
    root = tmp_path / "data"
    monkeypatch.setenv("JARVIS_HOME", str(root))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("JARVIS_SECRET_KEY", raising=False)
    for name in ("security/secrets.enc", "providers/cipher.json", "acquisition/request-cipher.json"):
        SecretStore(root / name).set("what", f"held by {name}")
    return root


def held(root: Path, name: str) -> str | None:
    return SecretStore(root / name).get("what")


def everything(*folders: Path) -> str:
    return "".join(path.read_bytes().decode("latin-1") for folder in folders for path in folder.rglob("*") if path.is_file())


def nerva(*argv: str, given: str = "") -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    context = Context(environ=dict(os.environ), out=out, err=err, inp=io.StringIO(given), client_factory=lambda env: None)
    return main(list(argv), context=context), out.getvalue(), err.getvalue()


def test_the_key_moves_into_the_keychain_and_every_store_still_opens(root, ring, monkeypatch):
    plain = [(root / name).read_text() for name in ("security/secrets.enc.key", "providers/cipher.json.key",
                                                    "acquisition/request-cipher.json.key")]
    code, said, _ = nerva("secrets", "keychain", "status")
    assert code == 0 and "is stored in plain text in" in said and "secret-service: the keyring of this desktop session\n" in said
    code, said, _ = nerva("secrets", "keychain", "on")
    assert code == 0 and "is kept in the keyring of this desktop session" in said
    left = everything(root)
    assert not [key for key in plain if key in left]                         # none is on the disk any more
    assert plain[0] not in ring.argv and plain[0] in next(iter(ring.items.values()))  # it went in on standard input
    assert stat.S_IMODE((root / "security/secrets.enc.key").stat().st_mode) == 0o600
    computer(monkeypatch, ring)                                              # another process
    assert [held(root, name) for name in ("security/secrets.enc", "providers/cipher.json", "acquisition/request-cipher.json")] == [
        "held by security/secrets.enc", "held by providers/cipher.json", "held by acquisition/request-cipher.json"]
    # A store that is made later has no plain key either.
    SecretStore(root / "gateway-access.enc").set("what", "held later")
    assert (root / "gateway-access.enc.key").read_text().startswith("nerva-wrapped:v1:secret-service:")
    computer(monkeypatch, ring)
    assert held(root, "gateway-access.enc") == "held later"
    assert len(ring.items) == 1                                              # one item opens all of it


def test_a_locked_keychain_replaces_nothing_and_opens_again_when_it_is_unlocked(root, ring, monkeypatch):
    nerva("secrets", "keychain", "on")
    before = everything(root)
    computer(monkeypatch, ring)
    ring.lock()
    with pytest.raises(SecretStoreError, match="kept in the computer's keychain and cannot be read"):
        SecretStore(root / "security/secrets.enc")
    with pytest.raises(SecretStoreError):
        SecretStore(root / "gateway-access.enc")
    assert not (root / "gateway-access.enc.key").exists() and everything(root) == before
    code, said, _ = nerva("secrets", "keychain", "status")
    assert code == 1 and "It cannot be read now" in said and "recover" in said
    ring.lock(False)
    monkeypatch.setattr(key_places, "_ASK_AGAIN_SECONDS", 0.0)
    assert held(root, "security/secrets.enc") == "held by security/secrets.enc"


def test_a_keychain_that_does_not_give_the_key_back_is_not_used(root, ring):
    (ring.folder / "forgetful").touch()
    before = everything(root)
    code, _, said = nerva("secrets", "keychain", "on")
    assert code == 1 and "did not give the key back" in said
    assert everything(root) == before


@pytest.mark.parametrize("stop", [1, 2, 3])
def test_a_stop_in_the_middle_leaves_every_store_open(root, ring, monkeypatch, stop):
    real, wrote = key_places._put_file, []

    def put(path, content):
        wrote.append(path)
        if len(wrote) == stop:
            raise OSError("the power went out")
        real(path, content)

    monkeypatch.setattr(key_places, "_put_file", put)
    assert nerva("secrets", "keychain", "on")[0] == 1
    computer(monkeypatch, ring)
    names = ("security/secrets.enc", "providers/cipher.json", "acquisition/request-cipher.json")
    assert [held(root, name) for name in names] == [f"held by {name}" for name in names]
    monkeypatch.setattr(key_places, "_put_file", real)
    assert nerva("secrets", "keychain", "on")[0] == 0                        # and it can be done again
    assert [held(root, name) for name in names] == [f"held by {name}" for name in names]
    assert not re.search(r"[A-Za-z0-9_-]{43}=(?![A-Za-z0-9_=-])", "".join(
        (root / f"{name}.key").read_text() for name in names if not (root / f"{name}.key").read_text().startswith("nerva-")))


def test_back_into_a_file_only_when_the_owner_says_that_it_is_plain_text(root, ring):
    nerva("secrets", "keychain", "on")
    code, _, said = nerva("secrets", "keychain", "off")
    assert code == 2 and "stored in plain text" in said and ring.items
    code, said, _ = nerva("secrets", "keychain", "off", "--plain-text")
    assert code == 0 and "is stored in plain text in" in said
    assert ring.items == {} and held(root, "providers/cipher.json") == "held by providers/cipher.json"


def test_a_copy_of_the_folder_never_takes_the_key_of_the_original_away(root, ring, tmp_path, monkeypatch):
    nerva("secrets", "keychain", "on")
    copy = tmp_path / "copy"
    shutil.copytree(root, copy)
    monkeypatch.setenv("JARVIS_HOME", str(copy))
    assert held(copy, "security/secrets.enc") == "held by security/secrets.enc"
    assert nerva("secrets", "keychain", "off", "--plain-text")[0] == 0
    key_places.forgetting(copy)()
    computer(monkeypatch, ring)
    assert len(ring.items) == 1 and held(root, "security/secrets.enc") == "held by security/secrets.enc"
    key_places.forgetting(root)()
    assert ring.items == {}


def test_deleting_a_profile_takes_its_key_out_of_the_keychain(ring, tmp_path, monkeypatch):
    from agents.core import local_profiles, profile_lifecycle

    environ = {"JARVIS_HOME": str(tmp_path / "data")}
    data = Path(local_profiles.create(environ, "studio")["data_root"])
    SecretStore(data / "security" / "secrets.enc").set("what", "x")
    monkeypatch.setenv("JARVIS_HOME", str(data))
    assert nerva("secrets", "keychain", "on")[0] == 0 and len(ring.items) == 1
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "elsewhere"))
    assert profile_lifecycle.delete(environ, "studio")["deleted"] and ring.items == {}


def test_the_recovery_key_opens_the_folder_on_another_computer(root, ring, tmp_path, monkeypatch):
    nerva("secrets", "keychain", "on")
    assert nerva("secrets", "keychain", "recovery-key")[0] == 2              # not into a file by mistake
    code, key, _ = nerva("secrets", "keychain", "recovery-key", "--yes")
    assert code == 0 and key.strip() not in everything(root)
    other = Ring(tmp_path / "other computer")
    computer(monkeypatch, other)
    monkeypatch.setattr(key_places, "_ASK_AGAIN_SECONDS", 0.0)
    code, said, _ = nerva("secrets", "keychain", "status")
    assert code == 1 and "came from another" in said
    before = everything(root)
    code, _, said = nerva("secrets", "keychain", "recover", "--key-stdin", given="A" * 43 + "=\n")
    assert code == 1 and "does not open this data folder" in said and everything(root) == before
    code, said, _ = nerva("secrets", "keychain", "recover", "--key-stdin", given=key)
    assert code == 0 and len(other.items) == 1 and len(ring.items) == 1
    computer(monkeypatch, other)
    assert held(root, "providers/cipher.json") == "held by providers/cipher.json"
    assert key.strip() not in everything(root) and key.strip() not in other.argv


def test_a_provider_key_leaves_env_without_a_plain_copy(root, ring, tmp_path, monkeypatch):
    from agents.core import env_provenance

    env = tmp_path / "home" / "nerva.env"
    env.parent.mkdir()
    env.write_text(f"# mine\nOPENROUTER_API_KEY={KEY}\nNERVA_PORT=8081\n", encoding="utf-8")
    monkeypatch.setattr(env_provenance, "hub_env_files", lambda environ: [(env_provenance.USER_ENV, ".env", env)])
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    nerva("secrets", "keychain", "on")
    assert nerva("secrets", "move")[1] == "OPENROUTER_API_KEY\n"
    code, said, _ = nerva("secrets", "move", "OPENROUTER_API_KEY")
    assert code == 0 and "OPENROUTER_API_KEY: moved out of .env into the encrypted key store" in said and KEY not in said
    assert env.read_text() == "# mine\nNERVA_PORT=8081\n"
    assert KEY not in everything(root, tmp_path / "home", ring.folder)       # and nowhere else
    assert nerva("secrets", "move") == (0, "", ".env has no key that this command can move\n")
    computer(monkeypatch, ring)
    from agents.core import integration_keys

    assert integration_keys.apply_stored() == ["OPENROUTER_API_KEY"] and os.environ["OPENROUTER_API_KEY"] == KEY


@pytest.fixture
def files(tmp_path, monkeypatch):
    """Writes the two ``.env`` files of this hub: the checkout's and the user's."""
    from agents.core import env_provenance

    both = {"checkout": tmp_path / "checkout.env", "user": tmp_path / "user.env"}
    layers = [(env_provenance.REPO_ENV, "the checkout's .env", both["checkout"]), (env_provenance.USER_ENV, "the user's .env", both["user"])]
    monkeypatch.setattr(env_provenance, "hub_env_files", lambda environ: layers)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    def write(**texts: str) -> dict[str, Path]:
        for name, text in texts.items():
            both[name].write_bytes(text.encode())
        return both

    return write


@pytest.mark.parametrize("line", ["export OPENROUTER_API_KEY='{key}'  # {key}\n", "OPENROUTER_API_KEY=older\nOPENROUTER_API_KEY={key}\n",
                                  "# OPENROUTER_API_KEY={key}\nOPENROUTER_API_KEY={key}\n", "OPENROUTER_API_KEY={key}\r\n"])
def test_no_line_of_any_env_file_keeps_the_moved_key(root, ring, files, line):
    env = files(user="A=1\n" + line.format(key=KEY) + "B=2\n", checkout=f"C=3\n#mine since May: {KEY}, paid\n")
    code, said, _ = nerva("secrets", "move", "OPENROUTER_API_KEY")
    assert code == 0 and "moved out of the user's .env" in said
    left = {name: path.read_text(encoding="utf-8") for name, path in env.items()}
    assert KEY not in "".join(left.values()) and left["user"].startswith("A=1\n") and left["user"].endswith("B=2\n")
    assert left["checkout"] == "C=3\n#mine since May: (moved), paid\n"


def test_a_copy_under_another_name_is_named_and_not_called_done(root, ring, files):
    files(user=f"OPENROUTER_API_KEY={KEY}\n", checkout=f"OPENROUTER_API_KEYS=another,{KEY}\n")
    code, said, warned = nerva("secrets", "move", "OPENROUTER_API_KEY")
    assert "OPENROUTER_API_KEY: moved out of" in said
    assert code == 1 and "OPENROUTER_API_KEYS in the checkout's .env still holds the same key in plain text" in warned
    assert KEY not in said + warned


def test_two_names_with_one_key_both_move(root, ring, files):
    env = files(user=f"OPENROUTER_API_KEY={KEY}\nOPENAI_API_KEY={KEY}\n")
    code, _, warned = nerva("secrets", "move", "--all")
    assert code == 0 and "still holds" not in warned and env["user"].read_text() == ""


def test_a_key_that_another_line_refers_to_stays_until_that_line_is_changed(root, ring, files):
    text = f"OPENROUTER_API_KEY={KEY}\nMY_TOOL=${{OPENROUTER_API_KEY:-none}}\n"
    env = files(user=text)
    code, _, said = nerva("secrets", "move", "OPENROUTER_API_KEY")
    assert code == 1 and "MY_TOOL" in said and "Nothing was changed" in said and env["user"].read_text() == text
    from agents.core import integration_keys

    assert integration_keys.apply_stored() == []


def test_a_short_key_does_not_rewrite_the_comments_it_happens_to_be_in(root, ring, files):
    text = "# one option, only for ollama\nHONK=only\n"
    env = files(user=text + "OPENROUTER_API_KEY=on\n", checkout="# ollama is not a key\n")
    assert nerva("secrets", "move", "OPENROUTER_API_KEY")[0] == 0 and env["user"].read_text() == text
    files(user=text + "OPENROUTER_API_KEY=ollama\n")
    code, _, warned = nerva("secrets", "move", "OPENROUTER_API_KEY")
    assert code == 1 and "a comment in the user's .env still holds the same key" in warned and "HONK" not in warned
    assert env["user"].read_text() == text and env["checkout"].read_text() == "# ollama is not a key\n"


def test_a_copy_that_is_quoted_in_another_way_is_named_too(root, ring, files):
    files(user="OPENROUTER_API_KEY=\"a/b+c'd-0123456789\"\nMY_TOOL='a/b+c\\'d-0123456789'\n")
    code, _, warned = nerva("secrets", "move", "OPENROUTER_API_KEY")
    assert code == 1 and "MY_TOOL in the user's .env still holds the same key" in warned


def test_another_key_under_the_same_name_in_the_other_file_is_not_thrown_away(root, ring, files):
    from agents.core import integration_keys

    env = files(checkout=f"OPENROUTER_API_KEY={KEY}\n", user="OPENROUTER_API_KEY=sk-of-another-account\n")
    code, _, said = nerva("secrets", "move", "OPENROUTER_API_KEY")
    assert code == 1 and "the user's .env has another key" in said and "Nothing was changed" in said
    assert "another-account" in env["user"].read_text() and KEY in env["checkout"].read_text()
    assert "sk-of" not in said and integration_keys.apply_stored() == []


def test_the_list_does_not_say_that_env_is_clean_while_a_line_that_cannot_move_has_a_key(root, ring, files):
    files(user=f"OPENROUTER_API_KEYS=another,{KEY}\n")
    assert nerva("secrets", "move") == (0, "", ".env has no key that this command can move\n")


@pytest.mark.timeout(330)
def test_a_running_hub_uses_a_provider_key_that_no_file_holds_in_plain_text(tmp_path, monkeypatch):
    ring = Ring(tmp_path / "ring")
    monkeypatch.setenv("PATH", f"{ring.folder}{os.pathsep}{os.environ['PATH']}")
    with TelegramSink(tmp_path, also="openrouter.ai") as sink, rehearsal(tmp_path, seconds=310) as hub:
        env = hub.data / ".env"
        env.write_text(env.read_text(encoding="utf-8") + sink.settings(token="1:rehearsal")
                       + f"# OPENROUTER_API_KEY={KEY}\nOPENROUTER_API_KEY={KEY}\n",
                       encoding="utf-8")

        def check() -> tuple[str, set]:
            """The check of the provider in Integrations: where the hub has the key from, and what the provider was sent."""
            before = len(sink.others)
            said = hub.json("POST", "/api/admin/integrations/model.openrouter/test", {})
            return said["integration"]["key"]["source"], {auth for _path, auth in sink.others[before:]}

        hub.start()
        state = hub.json("GET", "/api/admin/stored-secrets")
        assert state["key"]["place"] in ("file", "none") and "OPENROUTER_API_KEY" in state["in_plain_text"]
        assert check() == ("env", {f"Bearer {KEY}"})

        # The owner's two choices in Integrations.
        refused, answer = hub.request("PUT", "/api/admin/stored-secrets/key-place", {"place": "file"})
        assert refused == 409 and b"plain text" in answer
        state = hub.json("PUT", "/api/admin/stored-secrets/key-place", {"place": "keychain", "keychain": "secret-service"})
        assert state["key"]["place"] == "keychain" and state["key"]["problem"] == ""
        state = hub.json("POST", "/api/admin/stored-secrets/move", {"name": "OPENROUTER_API_KEY"})
        assert "OPENROUTER_API_KEY" not in state["in_plain_text"] and state["still_in"] == []
        assert check()[0] == "hub"                                            # (no second request within a minute)

        # A restart, and nothing on the disk that opens the store or is the key.
        hub.stop()
        hub.start()
        assert check() == ("hub", {f"Bearer {KEY}"})
        (stored,) = ring.items.values()
        disk = everything(hub.data, tmp_path / "home")
        assert KEY not in disk and stored.partition(".")[0] not in disk
        assert KEY not in ring.argv and stored.partition(".")[0] not in ring.argv
        assert hub.log.read_text(encoding="utf-8", errors="replace").count(KEY) == 0

        # Locked at the start: the hub runs, says so, goes without the key, and makes no other one.
        hub.stop()
        ring.lock()
        hub.start()
        state = hub.json("GET", "/api/admin/stored-secrets")
        assert "locked" in state["key"]["problem"]
        assert check() == (None, set())
        hub.stop()
        ring.lock(False)
        hub.start()
        assert check() == ("hub", {f"Bearer {KEY}"}) and sink.refused_hosts == []


def test_every_store_of_the_data_folder_is_known_to_the_move():
    """A ``SecretStore`` whose key file the move does not know would keep a key in plain text beside the keychain."""
    core = Path(os_keychain.__file__).parents[1]
    names = set()
    for path in core.rglob("*.py"):
        for call in re.finditer(r"SecretStore\((?:path=)?([^\n]*)", path.read_text(encoding="utf-8")):
            names |= {f"{name}.key" for name in re.findall(r'"([\w-]+\.(?:enc|json|keys))"', call[1])}
    assert len(names) > 8
    assert {name for name in names if not key_places._is_ours(Path(name))} == set()
    assert not key_places._is_ours(Path("backup.cipher.key"))                # its owner keeps a copy of that one


def test_the_environment_variable_and_an_unknown_line_are_left_alone(root, ring, monkeypatch):
    file = root / "security/secrets.enc.key"
    plain = file.read_text()
    monkeypatch.setenv("JARVIS_SECRET_KEY", "A" * 43 + "=")
    code, _, said = nerva("secrets", "keychain", "on")
    assert code == 1 and "SECRET_KEY gives the key" in said and file.read_text() == plain
    monkeypatch.delenv("JARVIS_SECRET_KEY")
    for line in ("nerva-keychain:v2:secret-service:0123456789abcdef", "nerva-keychain:v1:secret-service:../../etc"):
        file.write_text(line)
        with pytest.raises(SecretStoreError, match="damaged"):
            SecretStore(root / "security/secrets.enc")
        assert file.read_text() == line
    with pytest.raises(KeychainError, match="does not know|damaged"):
        os_keychain.get("a-new-one", "0123456789abcdef")
