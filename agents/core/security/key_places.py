"""Where the key of a data folder's encrypted stores is kept: in a file beside them, or in the computer's keychain (H187).

Every ``SecretStore`` has a random key in ``<its file>.key``, which only the hub's user can read. That is
plain text: a copy of the disk or of the folder has the key together with what it opens. With the keychain in
use ``security/secrets.enc.key`` holds one line that names an item in the keychain, and the key files of the
folder's other stores hold their key encrypted with that one::

    nerva-keychain:v1:<keychain>:<item>
    nerva-wrapped:v1:<keychain>:<item>:<this store's key, encrypted>

So one item opens the whole folder, and one recovery key does. The stores keep their keys, so nothing they
hold is encrypted again. An older Nerva cannot use such a line, and does not put a new key in its place.
The item also has a mark of the folder it was made for: a copy of the folder reads the same item, and only the
folder itself ever takes it out of the keychain.

* **Off until the owner asks** (``nerva secrets keychain on``, or Integrations). Without it the key is stored
  in plain text, and every place that shows its state says so.
* **A key that cannot be reached is never replaced.** A locked keychain makes the stores unreadable
  (``SecretStoreError`` with the reason); a new key would make what they hold unreadable for good.
* **What this protects.** The key on the disk, in copies of it, in the folder's backups and from other users.
  A program that runs as the same user can ask the keychain as Nerva does.
* **A backup has the line, not the key.** On another computer the stores open with the recovery key
  (:func:`recovery_key`, :func:`recover`), or their secrets are typed in again.

The key of the backups (``backup.cipher.key``) stays a file: its owner keeps a copy of it to open them elsewhere.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import logging
import os
import re
import secrets as _random
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

from . import os_keychain
from .os_keychain import KeychainError

logger = logging.getLogger("jarvis.secrets")

MAIN = ("security", "secrets.enc.key")
_LINE = re.compile(r"nerva-(?:keychain|wrapped):v1:(?P<name>[a-z-]{2,32}):(?P<item>[0-9a-f]{16})(?::(?P<token>[!-~]+))?")
#: The key files of the other stores that hold something secret, by name (tests/test_h187_os_keychain.py
#: compares them with every ``SecretStore`` in the code).
OTHERS = frozenset({"cipher.json.key", "nous-auth-cipher.json.key", "gateway-access.enc.key", "vault.keys.key", "secrets.enc.key"})
_OTHERS_END = "-cipher.json.key"
_NOT_LOOKED_INTO = frozenset({"cache", "models", "node_modules", "runtime", ".git"})
#: After a keychain did not answer, how long the next reader is told so without asking it again.
_ASK_AGAIN_SECONDS = 5.0

_lock = threading.RLock()
_known: dict[tuple[str, str], tuple[str, str]] = {}      # (keychain, item): (the key, the mark of its folder)
_failed: dict[tuple[str, str], tuple[float, str]] = {}


def _mark(root: Path) -> str:
    return hashlib.sha256(str(root.resolve()).encode("utf-8", "surrogatepass")).hexdigest()[:16]


def _asked(name: str, item: str) -> tuple[str, str]:
    """The key in the keychain, with its folder's mark, asked for once in this process."""
    where = (name, item)
    with _lock:
        if where in _known:
            return _known[where]
        at, why = _failed.get(where, (0.0, ""))
        if why and time.monotonic() - at < _ASK_AGAIN_SECONDS:
            raise KeychainError(why)
        try:
            key, _dot, mark = os_keychain.get(name, item).partition(".")
        except KeychainError as exc:
            _failed[where] = (time.monotonic(), str(exc))
            raise
        _known[where] = (key, mark)
        _failed.pop(where, None)
        return key, mark


def _cipher(key: str):
    from agents.core.secrets import SecretStore

    cipher = SecretStore.__new__(SecretStore)      # its cipher only: it has no file
    cipher._key_b64 = key.encode("ascii")
    return cipher


def opened(raw: bytes) -> bytes:
    """The key of a store, from what its key file holds."""
    from agents.core.secrets import SecretStoreError

    if not raw.startswith(b"nerva-"):
        return raw
    line = _LINE.fullmatch(raw.decode("ascii", "replace"))
    if line is None:
        raise SecretStoreError("the line in place of the store's key is damaged: put the key file back from a backup")
    try:
        key, _folder = _asked(line["name"], line["item"])
    except KeychainError as exc:
        raise SecretStoreError(f"the key of the stored secrets is kept in the computer's keychain and cannot be read: {exc}. "
                               "`nerva secrets keychain status` shows what to do") from exc
    return _cipher(key)._decrypt(line["token"]).encode("ascii") if line["token"] else key.encode("ascii")


def _line(path: Path) -> re.Match | None:
    try:
        return _LINE.fullmatch(path.read_bytes().strip().decode("ascii", "replace"))
    except OSError:
        return None


def new_key(path: Path) -> bytes:
    """What the new key file *path* is made with: a random key, or, in a data folder whose key is in the
    keychain, that key encrypted with it."""
    from agents.core.paths import data_root
    from agents.core.secrets import SecretStoreError

    key = base64.urlsafe_b64encode(_random.token_bytes(32))
    root = Path(data_root())
    if not _is_ours(path) or not path.is_relative_to(root) or (main := _line(root.joinpath(*MAIN))) is None:
        return key
    try:
        return _wrapped(main["name"], main["item"], key.decode())
    except KeychainError as exc:
        raise SecretStoreError(f"no store can be made while the computer's keychain does not answer: {exc}") from exc


def _wrapped(name: str, item: str, key: str) -> bytes:
    token = _cipher(_asked(name, item)[0])._encrypt(key)
    return f"nerva-wrapped:v1:{name}:{item}:{token}".encode("ascii")


# ── a whole data folder ───────────────────────────────────────────────────────

def _is_ours(path: Path) -> bool:
    return path.name in OTHERS or path.name.endswith(_OTHERS_END)


def _others(root: Path) -> Iterator[Path]:
    main = root.joinpath(*MAIN)
    for folder, folders, files in os.walk(root):
        folders[:] = [name for name in folders if name not in _NOT_LOOKED_INTO]
        for name in files:
            path = Path(folder, name)
            if _is_ours(path) and path != main and not path.is_symlink():
                yield path


def _given() -> bool:
    from agents.core.env_config import env_str

    return bool(env_str("JARVIS_SECRET_KEY"))


def _refuse_given() -> None:
    from agents.core.managed_scope import check_env_write

    check_env_write("JARVIS_SECRET_KEY")         # G1: an administrator who fixes the key fixes its place
    if _given():
        raise KeychainError("NERVA_SECRET_KEY gives the key of the stored secrets, so the hub reads it from nowhere else")


def status(root: Path, *, ask: bool = False) -> dict:
    """Where the key of the folder *root* is: ``place`` is ``environment``, ``keychain``, ``file`` or ``none``
    (nothing is stored yet). ``plain``: it is stored in plain text. ``problem``: why it cannot be read now,
    looked at only with *ask* or when this process has asked before. Never the key."""
    main = root.joinpath(*MAIN)
    line = _line(main)
    out = {"place": "none", "keychain": "", "label": "", "path": str(main), "plain": False, "problem": "",
           "loose": 0, "available": os_keychain.here()}
    if _given():
        return out | {"place": "environment", "plain": True}
    if line is None:
        return out | ({"place": "file", "plain": True} if main.is_file() else {})
    out |= {"place": "keychain", "keychain": line["name"], "label": os_keychain.label(line["name"]),
            "loose": sum(_line(path) is None for path in _others(root))}
    with _lock:
        out["problem"] = _failed.get((line["name"], line["item"]), (0, ""))[1]
    if ask:
        try:
            _asked(line["name"], line["item"])
            out["problem"] = ""
        except KeychainError as exc:
            out["problem"] = str(exc)
    return out


def _locked():
    from ..autonomy.mode import _write_lock

    return _write_lock


def _put_file(path: Path, content: bytes) -> None:
    from ..archive_safe import atomic_write

    with atomic_write(path, mode=0o600) as handle:
        handle.write(content)


def _keys(root: Path) -> dict[Path, bytes]:
    """The key of every store of the folder, the main one first. One that cannot be read stops the change."""
    from agents.core.secrets import SecretStore

    main = root.joinpath(*MAIN)
    SecretStore(main.with_suffix(""))                       # makes the key of a folder that has none yet
    return {path: opened(path.read_bytes().strip()) for path in (main, *_others(root))}


def _checked(path: Path, key: bytes) -> None:
    if opened(path.read_bytes().strip()) != key:
        raise KeychainError(f"{path} was not written as it should be")


def to_keychain(root: Path, name: str = "") -> dict:
    """Move the folder's key into the keychain *name*, or into the first one this computer has. Raises
    :class:`KeychainError` or ``SecretStoreError``, and then every store still opens as before."""
    return _move(root, name)


def _chosen(name: str) -> str:
    if name:
        return name
    known = os_keychain.here()
    if found := next((each for each, why in known.items() if not why), ""):
        return found
    raise KeychainError("this computer has no keychain that Nerva can use" + "".join(
        f"; {os_keychain.label(each)}: {why}" for each, why in known.items()))


def _move(root: Path, name: str, *, anew: bool = False) -> dict:
    _refuse_given()
    name = _chosen(name)
    with _locked():
        main = root.joinpath(*MAIN)
        before, keys = _line(main), _keys(root)
        if before is not None and before["name"] == name and not anew:
            item = before["item"]                            # only what was made or put back since then
            keys = {path: key for path, key in keys.items() if (line := _line(path)) is None or line["item"] != item}
        else:
            item, key, mark = _random.token_hex(8), keys[main].decode("ascii"), _mark(root)
            os_keychain.put(name, item, f"{key}.{mark}")
            with _lock:
                _known[(name, item)] = (key, mark)
        old = {(line["name"], line["item"]) for path in keys if (line := _line(path)) is not None} - {(name, item)}
        for path in reversed(keys):                          # the main one last: until then the folder counts as before
            _put_file(path, f"nerva-keychain:v1:{name}:{item}".encode() if path == main else _wrapped(name, item, keys[path].decode()))
            _checked(path, keys[path])
        _drop(_made_for(root, old))
    logger.info("the key of the stored secrets is kept in %s now", os_keychain.label(name))
    return status(root)


def to_files(root: Path) -> dict:
    """Put the folder's keys back into files, in plain text, and take the item out of the keychain."""
    _refuse_given()
    with _locked():
        keys = _keys(root)
        old = {(line["name"], line["item"]) for path in keys if (line := _line(path)) is not None}
        if not old:
            raise KeychainError("the key is in a file already")
        for path in reversed(keys):
            _put_file(path, keys[path])
            _checked(path, keys[path])
        _drop(_made_for(root, old))
    logger.info("the key of the stored secrets is stored in a file again, in plain text")
    return status(root)


def _made_for(root: Path, items: set[tuple[str, str]]) -> set[tuple[str, str]]:
    """Those of *items* that were made for *root*. One made for another folder stays in the keychain: this is a
    copy of that folder, or the folder has moved, and the key may be the only one that opens it."""
    made = set()
    for name, item in items:
        try:
            if _asked(name, item)[1] == _mark(root):
                made.add((name, item))
        except KeychainError as exc:
            logger.warning("an old key was left in the keychain: %s", exc)
    return made


def _drop(items: set[tuple[str, str]]) -> None:
    for name, item in items:
        try:
            os_keychain.forget(name, item)
        except KeychainError as exc:
            logger.warning("an old key was left in the keychain: %s", exc)
        with _lock:
            _known.pop((name, item), None)


def forgetting(root: Path) -> Callable[[], None]:
    """Before the folder *root* is deleted: what takes its key out of the keychain once the folder is gone."""
    line = _line(root.joinpath(*MAIN))
    items = _made_for(root, {(line["name"], line["item"])}) if line is not None else set()
    return lambda: _drop(items)


def recovery_key(root: Path) -> str:
    """The key itself, for its owner to keep somewhere else."""
    if not root.joinpath(*MAIN).is_file():
        raise KeychainError("nothing is stored yet, so there is no key")
    return _keys(root)[root.joinpath(*MAIN)].decode("ascii")


def recover(root: Path, key: str, name: str = "", *, plain: bool = False) -> dict:
    """Open a folder that came from another computer, or whose keychain item is gone, with its recovery *key*:
    into the keychain *name* of this computer, or into files with *plain*. The key is tried first."""
    from agents.core.secrets import SecretStoreError, _looks_like_fernet_key

    main = root.joinpath(*MAIN)
    line, key = _line(main), key.strip()
    if line is None:
        raise KeychainError("the key of this data folder is not in a keychain. Nothing was changed")
    if not _looks_like_fernet_key(key):
        raise KeychainError("this is not a recovery key: it is one line of 44 characters")
    held = [found["token"] for path in _others(root) if (found := _line(path)) is not None and found["token"]]
    with contextlib.suppress(OSError, ValueError):
        held += json.loads(main.with_suffix("").read_text(encoding="utf-8")).values()
    for token in held[:1]:
        try:
            _cipher(key)._decrypt(token)
        except SecretStoreError:
            raise KeychainError("this recovery key does not open this data folder. Nothing was changed") from None
    where = (line["name"], line["item"])
    with _lock:
        _known[where] = (key, "")
        _failed.pop(where, None)
    return to_files(root) if plain else _move(root, name, anew=True)
