"""H342 — the values a skill's declared environment variables need, kept per skill.

A SKILL.md may declare ``required_environment_variables`` (also ``setup.collect_secrets``
and the legacy ``prerequisites.env_vars``; :mod:`.frontmatter` merges them). Hermes asks
for the values when the skill is installed and writes them to its global ``.env``. Nerva
keeps them narrower:

* **Where.** In the hub's encrypted secret store (the same ``secrets.enc`` the Integrations
  panel uses, :mod:`agents.core.integration_keys`), under ``integration.skill.<skill>.<NAME>``,
  with the install it was set for beside it (``integration.skillbind.<skill>.<NAME>``). The
  secret broker treats the ``integration.`` prefix as internal (never listed, never resolved
  from a ``{{secret:…}}`` handle) and redacts the values from text it scrubs.
* **Who sees it.** Nobody: :func:`requirements` answers whether a name is set and by whom
  (``skill``: stored here for this install of the skill; ``env``: the hub's own
  environment), never the value or any part of it. For a reserved name (a managed provider
  key, a control or hub name) it says only that the name is reserved, not whether the hub
  has it.
* **Where it goes.** Only to the skill's **own commands** (``Skill.execute``), as the
  read-only ``context["skill_env"]`` (:func:`skill_env`), and to a script of the skill's own
  ``scripts/`` folder that the owner lets run in a closed container, as that run's environment
  (:mod:`.isolated_run`). Never into ``os.environ`` and
  **never into an ``execute_code`` interpreter**: an interpreter runs code the model wrote,
  and the ``skill_view`` that declares names can be the model's own call (G20 review). The
  code tool keeps reading only the hub's environment, as H595 had it. Error text a command
  returns or logs is scrubbed of its values (:func:`scrub`).
* **Which install.** A value is bound to the install it was set for (the install id the
  folder carries, else its path). Another skill that later takes the name does not get it;
  the owner sets it again. Removing a skill for good clears its values (:func:`forget_skill`).
* **Which names.** Only a name the skill itself declares, and only one ``code_env`` lets a
  skill pass.
* **While missing.** :func:`missing` lists the required (not ``optional``, not reserved)
  names that are set nowhere; a skill's runnable commands refuse with :func:`setup_message`.

A SKILL.md may also declare ``required_credential_files`` (an OAuth token, a client secret;
Hermes reads each path under its home and reports a missing one as ``setup_needed``). Nerva
looks for them narrower too (:func:`file_requirements`):

* **Where.** Only in the skill's own folder, ``<data>/security/skill-credentials/<skill>/``
  (:func:`credential_folder`), inside the hub's credential directory. The owner puts the files
  there; the hub never writes, moves or deletes one (removing a skill leaves them).
* **What counts.** A regular, non-empty file, with no link or junction anywhere from
  ``security`` down. The check looks at presence only and opens nothing; the content is read
  (:func:`read_files`) only for one approved run of the skill's own script.
* **Which paths.** A declared path is third-party text. One that could name anything outside
  the skill's folder (absolute, a drive, ``..``, ``.``, a backslash, ``~``, an empty part, a
  part outside ``[A-Za-z0-9._-]``, more than four levels) is refused and never looked up.
* **While missing.** :func:`missing_files` lists the declared files not in place (a refused
  path counts); a skill's runnable commands refuse, and the message names a refused path only
  by count.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import stat
import threading
from collections.abc import Iterable, Mapping
from pathlib import Path
from types import MappingProxyType
from typing import Any
from urllib.parse import quote, quote_plus

from agents.core.env_config import names_secret

logger = logging.getLogger("jarvis.skills.secrets")

PREFIX = "integration.skill."
BIND_PREFIX = "integration.skillbind."
MAX_VALUE = 4096
#: Where a skill's declared credential files are looked for: ``<data>/<these>/<skill>/``.
FILES_DIR = ("security", "skill-credentials")
MAX_FILE_DEPTH = 4
#: What a skill's declared credential files may hold together to be handed to its script.
MAX_FILES_BYTES = 128 * 1024
MAX_SKILL_NAME = 200
#: A name that can also be the folder of the skill's credential files.
_SKILL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_NAME = re.compile(r"[A-Z_][A-Z0-9_]{0,127}\Z")
_FILE_PART = re.compile(r"[A-Za-z0-9._-]{1,128}\Z")
_LOCK = threading.Lock()


class SetupRefused(ValueError):
    """A name this skill does not declare, or one no skill may be handed."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


def _name_ok(skill: Any) -> bool:
    """Any name the loader registers a skill under. It is only part of a key of the store,
    before a dot and a variable's name (which holds no dot), so two never share a key."""
    return isinstance(skill, str) and 0 < len(skill) <= MAX_SKILL_NAME and skill.isprintable()


def _check(skill: str, name: str) -> None:
    if not _name_ok(skill):
        raise SetupRefused("invalid_skill")
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise SetupRefused("invalid_name")


def _key(skill: str, name: str) -> str:
    _check(skill, name)
    return f"{PREFIX}{skill}.{name}"


def _bind_key(skill: str, name: str) -> str:
    _check(skill, name)
    return f"{BIND_PREFIX}{skill}.{name}"


def _store():
    from agents.core import integration_keys

    return integration_keys._store()


def _store_exists() -> bool:
    from agents.core import integration_keys

    try:
        return integration_keys._store_path().exists()
    except Exception:  # noqa: BLE001 — no data root: nothing stored
        return False


def passable(name: str) -> bool:
    """True when a skill may be handed *name* at all (``code_env``'s rule)."""
    from agents.core.code_env import grantable

    return grantable(name)


def identity(skill: Any) -> str:
    """The install a value is bound to: the folder's install id, else its resolved path."""
    path = getattr(skill, "path", None)
    if not path:
        return "none"
    try:
        from .loader import install_id_of

        # H343: a project's skill was not installed, whatever id a file of the project states.
        install = "" if getattr(skill, "project", "") else install_id_of(Path(path))
    except Exception:  # noqa: BLE001
        install = ""
    if install:
        return f"install:{install}"
    try:
        return f"path:{Path(path).resolve()}"
    except OSError:
        return f"path:{path}"


def declared(skill: Any) -> list[dict]:
    """The skill's normalised declarations (``name``, ``prompt``, ``help``, ``optional`` …)."""
    manifest = getattr(skill, "manifest", None)
    rows = manifest.get("required_environment_variables", []) if isinstance(manifest, Mapping) else []
    return [dict(row) for row in rows if isinstance(row, Mapping) and isinstance(row.get("name"), str)]


def _lookup(skill: Any, name: str) -> tuple[str | None, bool]:
    """``(value bound to this install or None, a value for another install exists)``."""
    skill_name = str(getattr(skill, "name", "") or "")
    if not _store_exists():
        return None, False
    try:
        store = _store()
        value = store.get(_key(skill_name, name))
        bound = store.get(_bind_key(skill_name, name))
    except SetupRefused:
        return None, False
    except Exception:  # noqa: BLE001 — an unreadable store holds nothing usable
        logger.warning("a skill setup value could not be read (skill=%s, name=%s)", skill_name, name)
        return None, False
    if not isinstance(value, str) or not value:
        return None, False
    if bound != identity(skill):
        return None, True
    return value, False


def _in_env(name: str) -> bool:
    from agents.core.env_config import env_str

    return bool(env_str(name).strip())


def requirements(skill: Any) -> list[dict]:
    """Each declared name: what to ask, whether it is set and where. Never a value; for a
    reserved name, not even whether the hub has it."""
    out = []
    for row in declared(skill):
        name = row["name"]
        entry = {"name": name, "prompt": row.get("prompt") or f"Enter value for {name}",
                 "optional": bool(row.get("optional"))}
        for extra in ("help", "required_for"):
            if row.get(extra):
                entry[extra] = str(row[extra])
        if not passable(name):
            entry.update({"reserved": True, "settable": False, "refused": "reserved_name"})
            out.append(entry)
            continue
        value, stale = _lookup(skill, name)
        source = "skill" if value else "env" if _in_env(name) else None
        entry.update({"set": source is not None, "source": source, "settable": True})
        if stale and value is None:
            entry["stale"] = True      # set for an earlier install of this name: set it again
        out.append(entry)
    return out


def missing(skill: Any) -> list[str]:
    """The required (not optional, not reserved) names set nowhere."""
    try:
        return [row["name"] for row in requirements(skill)
                if not row.get("reserved") and not row["optional"] and not row["set"]]
    except Exception:  # noqa: BLE001 — a probe: an unreadable manifest declares nothing
        logger.warning("skill setup state could not be read", exc_info=True)
        return []


def _folder_name_ok(skill_name: Any) -> bool:
    return isinstance(skill_name, str) and bool(_SKILL.fullmatch(skill_name)) and not skill_name.endswith(".")


def credential_folder(skill_name: str) -> Path | None:
    """``<data>/security/skill-credentials/<skill>``: where the owner puts the files the skill
    declares. None for a name that cannot be a folder there."""
    if not _folder_name_ok(skill_name):
        return None
    from agents.core.paths import data_path

    return Path(data_path(*FILES_DIR, skill_name))


def _file_parts(path: Any) -> tuple[str, ...] | None:
    """A declared credential file as its parts under the skill's folder, or None when the
    text could name anything outside it."""
    if not isinstance(path, str):
        return None
    parts = tuple(path.split("/"))
    if len(parts) > MAX_FILE_DEPTH:
        return None
    for part in parts:
        if part in (".", "..") or part.endswith(".") or not _FILE_PART.fullmatch(part):
            return None
    return parts


def _in_place(skill_name: str, parts: tuple[str, ...]) -> bool:
    """A regular, non-empty file at ``<data>/security/skill-credentials/<skill>/<parts>``, with
    no link or junction anywhere from ``security`` down. The file is never opened."""
    from agents.core.paths import data_root

    from .signing import _is_link_like

    chain = (*FILES_DIR, skill_name, *parts)
    try:
        current = Path(data_root())
        for depth, part in enumerate(chain, 1):
            current = current / part
            if _is_link_like(current):          # also what is not there at all
                return False
            info = current.lstat()
            if depth == len(chain):
                return stat.S_ISREG(info.st_mode) and info.st_size > 0
            if not stat.S_ISDIR(info.st_mode):
                return False
    except Exception:  # noqa: BLE001 — a check that cannot run does not pass
        logger.warning("a file a skill declares could not be checked (skill=%s)", skill_name, exc_info=True)
    return False


def declared_files(skill: Any) -> list[dict]:
    """The skill's declared credential files (``path``, ``description``); first path wins."""
    manifest = getattr(skill, "manifest", None)
    rows = manifest.get("required_credential_files") if isinstance(manifest, Mapping) else None
    out, seen = [], set()
    for row in rows if isinstance(rows, (list, tuple)) else ():
        path = row.get("path") if isinstance(row, Mapping) else None
        if isinstance(path, str) and path and path not in seen:
            seen.add(path)
            out.append(dict(row))
    return out


def file_requirements(skill: Any) -> list[dict]:
    """Each declared credential file: whether it is in place and, for a path that is never
    looked up, why (``unsafe_path``; ``invalid_skill`` when the skill's name cannot be a
    folder). Never a file's content."""
    skill_name = str(getattr(skill, "name", "") or "")
    folder_ok = _folder_name_ok(skill_name)
    out = []
    for row in declared_files(skill):
        entry: dict = {"path": row["path"]}
        if row.get("description"):
            entry["description"] = str(row["description"])
        parts = _file_parts(row["path"])
        if not folder_ok:
            entry.update({"present": False, "refused": "invalid_skill"})
        elif parts is None:
            entry.update({"present": False, "refused": "unsafe_path"})
        else:
            entry["present"] = _in_place(skill_name, parts)
        out.append(entry)
    return out


def missing_files(skill: Any) -> list[str]:
    """The declared credential files not in place; a refused path counts as missing."""
    return [row["path"] for row in file_requirements(skill) if not row["present"]]


def read_files(skill: Any) -> dict[str, bytes]:
    """The content of each declared credential file, for one approved run of the skill's own
    script. :class:`SetupRefused` when one is not in place, or all together are too large."""
    skill_name = str(getattr(skill, "name", "") or "")
    folder = credential_folder(skill_name)
    out: dict[str, bytes] = {}
    left = MAX_FILES_BYTES
    for row in declared_files(skill):
        parts = _file_parts(row["path"])
        if folder is None or parts is None or not _in_place(skill_name, parts):
            raise SetupRefused("credential_file_missing")
        path = folder.joinpath(*parts)
        try:
            handle = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
                             | getattr(os, "O_BINARY", 0))
            with open(handle, "rb") as source:
                opened, named = os.fstat(source.fileno()), path.lstat()
                # What was opened is the file the check saw: neither it nor a folder on the way
                # became a link in between.
                if (not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (named.st_dev, named.st_ino)
                        or not _in_place(skill_name, parts)):
                    raise SetupRefused("credential_file_missing")
                data = source.read(left + 1)
        except OSError:
            raise SetupRefused("credential_file_missing") from None
        if len(data) > left:
            raise SetupRefused("credential_files_too_large")
        left -= len(data)
        out["/".join(parts)] = data
    return out


def setup_message(skill_name: str, names: Iterable[str], files: Iterable[str] = ()) -> str:
    """Why a skill cannot run yet. A credential file is named only when its path is one the
    check looks up; a refused path is third-party text, so it is only counted."""
    listed = ", ".join(names)
    files = list(files)
    shown = [path for path in files if _file_parts(path) is not None] if _folder_name_ok(skill_name) else []
    parts = []
    if listed:
        parts.append(f"missing environment variable(s) {listed}. Set them in Skills → Import → Skill setup "
                     f"(or PUT /api/skills/setup/{skill_name}/<NAME>); the value is stored encrypted and "
                     "handed only to this skill's own commands and scripts.")
    if shown:
        parts.append(f"missing credential file(s) {', '.join(shown)}: put each one, as a regular file (not a "
                     f"link), in security/skill-credentials/{skill_name}/ under the hub's data folder.")
    if len(files) > len(shown):
        parts.append(f"{len(files) - len(shown)} declared credential file path(s) refused: each must be a "
                     "plain relative path inside the skill's own credential folder.")
    said = " ".join(part if not index else part[0].upper() + part[1:] for index, part in enumerate(parts))
    return f"[skill:{skill_name}] needs setup before it can run: {said}"


def _require_declared(skill: Any, name: str) -> None:
    if name not in {row["name"] for row in declared(skill)}:
        raise SetupRefused("not_declared")
    if not passable(name):
        raise SetupRefused("reserved_name")


def set_value(skill: Any, name: str, value: str) -> dict:
    """Store *value* for the declared *name* of this install of *skill* (encrypted)."""
    skill_name = str(getattr(skill, "name", "") or "")
    key, bind = _key(skill_name, name), _bind_key(skill_name, name)
    _require_declared(skill, name)
    value = str(value or "").strip()
    if not value or len(value) > MAX_VALUE or any(ch in value for ch in "\r\n\x00"):
        raise SetupRefused("invalid_value")
    if names_secret(value):                 # H272: the skill would get the name, not what it stands for
        raise SetupRefused("invalid_value")
    with _LOCK:
        store = _store()
        store.set(key, value)
        store.set(bind, identity(skill))
    return {"name": name, "set": True, "source": "skill"}


def clear_value(skill: Any, name: str) -> dict:
    """Forget the stored value of *name* for *skill* (a hub environment value stays)."""
    skill_name = str(getattr(skill, "name", "") or "")
    key, bind = _key(skill_name, name), _bind_key(skill_name, name)
    removed = False
    with _LOCK:
        if _store_exists():
            store = _store()
            removed = bool(store.delete(key))
            store.delete(bind)
    reserved = not passable(name)
    return {"name": name, "removed": removed,
            "set": False if reserved else _in_env(name),
            "source": None if reserved or not _in_env(name) else "env"}


def forget_skill(skill_name: str, install_id: str | None = None) -> int:
    """A skill was removed for good: drop its stored values. With *install_id*, only the
    values bound to that install (another install of the name keeps its own)."""
    if not _name_ok(skill_name) or not _store_exists():
        return 0
    head, bind_head = f"{PREFIX}{skill_name}.", f"{BIND_PREFIX}{skill_name}."
    dropped = 0
    with _LOCK:
        try:
            store = _store()
            for stored in list(store.names()):
                if not stored.startswith(head) or not _NAME.fullmatch(stored[len(head):]):
                    continue
                name = stored[len(head):]
                if install_id and store.get(bind_head + name) != f"install:{install_id}":
                    continue
                store.delete(stored)
                store.delete(bind_head + name)
                dropped += 1
        except Exception:  # noqa: BLE001 — the binding still keeps a stale value from use
            logger.warning("the setup values of the removed skill %s could not be cleared", skill_name)
    return dropped


def skill_env(skill: Any) -> Mapping[str, str]:
    """The stored values of *skill*'s own declared, passable names, bound to this install
    (read-only), for its in-process commands and its isolated scripts. Empty when none."""
    found = {}
    for row in declared(skill):
        name = row["name"]
        if passable(name):
            value, _stale = _lookup(skill, name)
            if value is not None:
                found[name] = value
    return MappingProxyType(found)


def _forms(value: str) -> set[str]:
    raw = value.encode("utf-8")
    forms = {value, quote(value, safe=""), quote_plus(value)}
    for enc in (base64.b64encode(raw), base64.urlsafe_b64encode(raw)):
        text = enc.decode("ascii")
        forms.update({text, text.rstrip("=")})
    return {f for f in forms if len(f) >= 4}


def _within_base64(raw: bytes) -> set[str]:
    """What *raw* leaves in the base64 of a longer text (``Basic user:key``): the characters
    it alone decides, for each of the three places it can begin at."""
    found = set()
    for before in range(3):
        text = base64.b64encode(b"\0" * before + raw).decode("ascii")
        piece = text[(0, 2, 3)[before]:(before + len(raw)) * 8 // 6]
        if len(piece) >= 8:
            found.update({piece, piece.replace("+", "-").replace("/", "_")})
    return found


def written_forms(value: str) -> set[str]:
    """The ways a program commonly writes *value*: as is, URL-encoded, in JSON or a Python
    string (also with ``/``, ``+``, ``=``, ``&``, ``<`` and ``>`` escaped), in hex and in base64,
    alone or inside a longer text. A program that hides a value on purpose has more ways."""
    raw = value.encode("utf-8")
    texts = {value, json.dumps(value)[1:-1], json.dumps(value, ensure_ascii=False)[1:-1], repr(value)[1:-1]}
    for text in list(texts):
        for escaped in ("", "&<>", "&<>+", "&<>+="):
            once = "".join(f"\\u{ord(ch):04x}" if ch in escaped else ch for ch in text)
            texts |= {once, once.replace("/", "\\/"), once.replace("/", "\\u002f")}
    texts |= {re.sub(r"%[0-9A-F]{2}", lambda m: m.group().lower(), quote(value, safe="")), raw.hex(), raw.hex().upper()}
    return {form for form in texts if len(form) >= 4} | _forms(value) | _within_base64(raw)


def scrub(text: str, values: Iterable[str]) -> str:
    """*text* with each value, as :func:`written_forms` has it, replaced by ``[REDACTED]``."""
    out = str(text)
    forms = {form for value in values if isinstance(value, str) and value for form in written_forms(value)}
    for form in sorted(forms, key=len, reverse=True):
        out = out.replace(form, "[REDACTED]")
    return out


__all__ = ["BIND_PREFIX", "FILES_DIR", "PREFIX", "SetupRefused", "clear_value", "credential_folder", "declared",
           "declared_files", "file_requirements", "forget_skill", "identity", "missing", "missing_files",
           "passable", "read_files", "requirements", "scrub", "set_value", "setup_message", "skill_env",
           "written_forms"]
