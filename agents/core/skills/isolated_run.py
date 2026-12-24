"""H342 — run a skill's own script in a closed container, with the values the owner set for it.

A skill's ``main.py`` runs inside the hub and gets its setup values as ``context["skill_env"]``
(:mod:`.skill_secrets`). A Python script the skill ships under ``scripts/`` runs here instead:
in the Docker sandbox, with no network and a read-only filesystem, over exactly the files the
owner approved.

* **Which script.** A ``.py`` file under ``scripts/`` of an installed skill whose files, as they
  are on disk when it starts, are the ones loaded and either ship with Nerva or have the owner's
  approval (or signature). An edit, a withdrawn approval, a switched-off or a held skill refuses.
* **Who decides, each time.** The model's ``skill_run`` tool is gated: every call is an approval
  card that names the skill, the script, its arguments, the variables and the files it is given,
  and the fingerprint of the skill's files; when any of these is different at the run, the card no
  longer counts. The owner's own run (``POST /api/skills/scripts/{name}/run``) names the
  fingerprint the owner looked at, and crosses the Action Kernel.
* **What it is given.** The values stored for this install of the skill, as its environment, and
  the credential files it declares, in ``$NERVA_SKILL_CREDENTIALS`` (also ``$HERMES_HOME``, where a
  Hermes skill looks). Both go to the container over stdin: never on a command line, never in the
  hub's environment, and the files only to a memory filesystem that ends with the run. A variable
  set only in the hub's own environment was not set for this skill, so it is not handed over; when
  the skill requires it the run refuses and says so.
* **What comes back.** At most :data:`MAX_OUTPUT` bytes of each stream, with those values (four
  characters or more) and the strings of the credential files and of a JSON value
  (:data:`MIN_PIECE` characters or more) replaced by ``[REDACTED]`` before anything is cut or returned.
  That catches what a script prints by mistake (:func:`.skill_secrets.written_forms`); a script
  written to disguise a value can, which is why the owner approves the script itself.
* **No other way to run.** Without the Docker sandbox it refuses; it never runs on the host.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from agents.core.capability_manifests import RollbackContract

from . import skill_secrets

logger = logging.getLogger("jarvis.skills.isolated_run")

TOOL = "skill_run"
MAX_ARGS = 32
MAX_ARG_CHARS = 2000
MAX_OUTPUT = 50_000
#: A shorter piece of a credential file is an ordinary word more often than a key.
MIN_PIECE = 8
_SCRIPT = re.compile(r"scripts/(?:[A-Za-z0-9_-][A-Za-z0-9._-]{0,63}/){0,3}[A-Za-z0-9_-][A-Za-z0-9._-]{0,63}\.py\Z")
_PLAIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._ -]*\Z")
_PIECE = re.compile(rb"""[^\s"'`=:,;{}\[\]()<>]{%d,}""" % MIN_PIECE)
_ENVIRONMENT = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/credentials", "LANG": "C.UTF-8",
                "PYTHONDONTWRITEBYTECODE": "1"}

WHY = {
    "unknown_skill": "no installed skill has this name",
    "project_skill": "a project's own skill cannot be given stored values; install it as a skill first",
    "held": "the skill is waiting for the owner's review, in Pending Skills",
    "not_approved": "the owner has not approved the files of this skill; the owner can read and approve them under "
                    "Skill setup, on the Skills page",
    "unknown_script": "the skill has no Python script of this name under scripts/",
    "changed": "the skill's files, or the values and files its script is given, are not the ones that were approved; "
               "ask again",
    "not_named": "the approval card does not say what the script is given or which files it is of",
    "not_shared": "the skill uses the owner's credentials, which are not shared with guests",
    "emergency_stop": "the emergency stop is on",
    "context_backend_unsupported": "a skill's script runs only in the Docker sandbox, and it is not available on this "
                                   "computer",
    "credential_files_too_large": f"the credential files hold more than {skill_secrets.MAX_FILES_BYTES // 1024} KiB "
                                  "together",
    "skill_too_large": "the skill's files are more than a sandboxed run can be given",
}

#: Runs in the container, where the sandbox starts it in the folder of the skill's files.
_LAUNCHER = """\
import os, runpy, sys
_path = os.path.join(os.getcwd(), *{script!r}.split("/"))
sys.argv = [_path, *{args!r}]
sys.path[:2] = [os.path.dirname(_path)]
runpy.run_path(_path, run_name="__main__")
"""


class RunRefused(ValueError):
    """The script did not start. ``reason`` is a code, ``detail`` says why and what helps."""

    def __init__(self, reason: str, detail: str = ""):
        self.reason = reason
        self.detail = detail or WHY.get(reason, "")
        super().__init__(f"{reason}: {self.detail}" if self.detail else reason)


@dataclass(frozen=True)
class Plan:
    """What one run is given: everything here can be shown, for it holds no value."""

    skill: str
    script: str
    args: tuple[str, ...]
    values: tuple[str, ...]
    credential_files: tuple[str, ...]
    fingerprint: str

    def shown(self) -> dict:
        return {"skill": self.skill, "script": self.script, "args": list(self.args), "values": list(self.values),
                "credential_files": list(self.credential_files), "fingerprint": self.fingerprint}

    def revision(self) -> str:
        """One name for what the owner was shown: the files, the variables and the credential files."""
        told = json.dumps([self.fingerprint, self.values, self.credential_files])
        return hashlib.sha256(told.encode("utf-8")).hexdigest()


def runnable(path: str) -> bool:
    """Whether a skill's file of this path is a script that can run here."""
    return _SCRIPT.fullmatch(path) is not None


def scripts_of(skill: Any) -> list[str]:
    """The scripts of a loaded skill that can be run here, in name order."""
    return sorted(path for path in getattr(skill, "view_files", None) or {} if _SCRIPT.fullmatch(path))


def withheld(skill: Any) -> list[dict]:
    """The declared variables a script is not given, and why. For a reserved name nothing is
    said about whether the hub has it."""
    out = []
    for row in skill_secrets.requirements(skill):
        if row.get("reserved"):
            out.append({"name": row["name"], "why": "reserved_name"})
        elif row["source"] != "skill":
            out.append({"name": row["name"], "why": "only_in_hub_environment" if row["set"] else "not_set",
                        "optional": row["optional"]})
    return out


def _setup_problem(skill: Any) -> str:
    """Why the skill's setup does not let its script run yet, or ""."""
    lacking = [row for row in withheld(skill) if row["why"] != "reserved_name" and not row["optional"]]
    absent = skill_secrets.missing_files(skill)
    if not lacking and not absent:
        return ""
    said = skill_secrets.setup_message(skill.name, [row["name"] for row in lacking], absent)
    in_hub = [row["name"] for row in lacking if row["why"] == "only_in_hub_environment"]
    if in_hub:
        said += (f" {', '.join(in_hub)}: set in the hub's own environment, which an isolated script is not given; "
                 "set it for this skill.")
    return said


def standing_problem(skill: Any) -> RunRefused | None:
    """Why no script of ``skill`` may run now, whatever its setup, or None."""
    from .switches import off_reason, refusal
    from .visibility import readiness

    if skill is None:
        return RunRefused("unknown_skill")
    if getattr(skill, "project", ""):
        return RunRefused("project_skill")
    off = off_reason(skill)
    if off:
        return RunRefused("switched_off", refusal(skill, off))
    ready, why = readiness(skill)
    if ready != "ready":
        return RunRefused("unsupported", f"the skill is {why}")
    if skill.hold or (skill.sandboxed and not skill.owner_vouched):
        return RunRefused("held")
    if not skill.owner_vouched or not skill.source_fingerprint:
        return RunRefused("not_approved")
    return None


def plan(skill: Any, script: Any, args: Any = ()) -> Plan:
    """What a run of ``script`` would be given now, or :class:`RunRefused`. Starts nothing and
    reads no credential file."""
    from agents.core.security.credential_scope import KIND_SKILL, allowed

    if not isinstance(args, (list, tuple)) or len(args) > MAX_ARGS or any(
            not isinstance(arg, str) or len(arg) > MAX_ARG_CHARS or "\x00" in arg for arg in args):
        raise RunRefused("bad_args", f"args is a list of at most {MAX_ARGS} texts of at most {MAX_ARG_CHARS} "
                                     "characters each")
    problem = standing_problem(skill)
    if problem is not None:
        raise problem
    # H496: before anything is said of the setup, as Skill.execute has it.
    if (skill.required_env or skill.required_files) and not allowed(KIND_SKILL, skill.name):
        raise RunRefused("not_shared")
    if not isinstance(script, str) or script not in scripts_of(skill):
        raise RunRefused("unknown_script")
    needs = _setup_problem(skill)
    if needs:
        raise RunRefused("setup_needed", needs)
    return Plan(skill=skill.name, script=script, args=tuple(args),
                values=tuple(sorted(skill_secrets.skill_env(skill))),
                credential_files=tuple(skill.required_files), fingerprint=skill.source_fingerprint)


# ── what comes back ──────────────────────────────────────────────────────────


def _leaves(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [leaf for item in value.values() for leaf in _leaves(item)]
    if isinstance(value, list):
        return [leaf for item in value for leaf in _leaves(item)]
    return []


def file_secrets(data: bytes) -> set[str]:
    """The pieces of a credential file that must not be shown: each string of a JSON file,
    else each line and each run of characters in it that could be a key."""
    text = data.decode("utf-8", errors="ignore").lstrip("\ufeff")
    try:
        pieces = _leaves(json.loads(text))
    except (ValueError, RecursionError):
        pieces = text.splitlines() + [m.decode("utf-8", errors="ignore") for m in _PIECE.findall(data)]
    # A key over several lines (PEM) is also shown one line at a time.
    pieces += [line for piece in pieces if "\n" in piece for line in piece.splitlines()]
    return {piece.strip() for piece in pieces if len(piece.strip()) >= MIN_PIECE}


class _Stream:
    """The two ends of a child's stream, each with room beyond what is shown, so that a value
    lying across the cut is still seen whole."""

    def __init__(self, limit: int, reach: int):
        self.limit, self.head_shown = limit, limit // 2
        self._head_max, self._tail_max = self.head_shown + reach, limit - self.head_shown + reach
        self._head, self._tail, self.total = bytearray(), bytearray(), 0

    def write(self, chunk: bytes) -> None:
        self.total += len(chunk)
        take = max(0, self._head_max - len(self._head))
        self._head += chunk[:take]
        self._tail += chunk[take:]
        if len(self._tail) > self._tail_max:
            del self._tail[:len(self._tail) - self._tail_max]

    @staticmethod
    def _covering(data: bytes, cut: int, forms: Sequence[bytes]) -> tuple[int, int] | None:
        for form in forms:
            at = data.find(form, max(0, cut - len(form) + 1), cut + len(form) - 1)
            if at != -1 and at < cut < at + len(form):
                return at, at + len(form)
        return None

    def text(self, forms: Sequence[bytes], label: str) -> tuple[str, bool]:
        """``(what may be shown, whether something was left out)``; ``forms`` longest first."""
        from agents.core.environments.output_limits import render_capped, truncate_text

        def clean(data: bytes) -> bytes:
            # Every form has four bytes or more; a large credential file has tens of thousands of them.
            starts = {data[at:at + 4] for at in range(len(data) - 3)}
            for form in forms:
                if form[:4] in starts and form in data:
                    data = data.replace(form, b"[REDACTED]")
            return data

        head, tail = bytes(self._head), bytes(self._tail)
        if self.total <= len(head) + len(tail):
            whole = truncate_text(clean(head + tail).decode("utf-8", errors="replace"),
                                  max_content_bytes=self.limit, label=label)
            return whole.text, whole.truncated
        end, start = self.head_shown, len(tail) - (self.limit - self.head_shown)
        while (span := self._covering(head, end, forms)) is not None:
            end = span[0]
        while (span := self._covering(tail, start, forms)) is not None:
            start = span[1]
        shown = render_capped(clean(head[:end]), clean(tail[start:]), self.total,
                              max_content_bytes=self.limit, label=label)
        return shown.text, True


def _forms(values: Mapping[str, str], files: Mapping[str, bytes]) -> list[bytes]:
    secrets = {value for value in values.values() if value}
    # A value that is a JSON document (a service account) holds its keys as strings, like a file.
    documents = [value.encode("utf-8") for value in values.values() if value.startswith(("{", "["))]
    for data in (*files.values(), *documents):
        secrets |= file_secrets(data)
    found = {form.encode("utf-8", errors="ignore") for secret in secrets
             for form in skill_secrets.written_forms(secret)}
    return sorted(found, key=len, reverse=True)


# ── the run ──────────────────────────────────────────────────────────────────


def _prepare(loader: Any, skill: Any, asked: Plan):
    """The bytes this run is given, read now (blocking)."""
    from agents.core.sandbox import MAX_TREE_BYTES, MAX_TREE_FILES

    from . import signing

    try:
        snapshot = signing.source_snapshot(skill.path)
    except OSError:
        raise RunRefused("changed") from None
    if snapshot.fingerprint != asked.fingerprint:
        raise RunRefused("changed")
    if not loader.vouches(skill, snapshot):
        raise RunRefused("not_approved")
    if len(snapshot.files) > MAX_TREE_FILES or sum(len(item.content) for item in snapshot.files) > MAX_TREE_BYTES:
        raise RunRefused("skill_too_large")
    try:
        files = skill_secrets.read_files(skill)
    except skill_secrets.SetupRefused as exc:
        if exc.reason == "credential_files_too_large":
            raise RunRefused(exc.reason) from None
        raise RunRefused("setup_needed", _setup_problem(skill)) from None
    values = dict(skill_secrets.skill_env(skill))
    if tuple(sorted(values)) != asked.values:
        raise RunRefused("changed")
    return snapshot, values, files, _forms(values, files)


async def run(loader: Any, asked: Plan, *, sandbox: Any, actor: str = "owner",
              audit: Any = None) -> dict:
    """Run what ``asked`` describes, once, or raise :class:`RunRefused`. The caller has the
    owner's word for this plan; everything it rests on is read again here."""
    from agents.core.environments.output_limits import StreamSinks
    from agents.core.estop import is_engaged

    skills = getattr(loader, "skills", {})
    skill = skills.get(asked.skill)
    if plan(skill, asked.script, asked.args) != asked:
        raise RunRefused("changed")
    if is_engaged():
        raise RunRefused("emergency_stop")
    if sandbox is None or not sandbox.carries_context():
        raise RunRefused("context_backend_unsupported")
    snapshot, values, files, forms = await asyncio.to_thread(_prepare, loader, skill, asked)

    def still_current() -> bool:
        """Asked by the sandbox right before the values leave the hub."""
        now = skills.get(asked.skill)
        if is_engaged():
            raise RunRefused("emergency_stop")
        try:
            same = plan(now, asked.script, asked.args) == asked and loader.vouches(now, snapshot)
        except RunRefused:
            same = False
        if not same or dict(skill_secrets.skill_env(now)) != values:
            raise RunRefused("changed")
        return True

    limit = max(1000, min(MAX_OUTPUT, int(getattr(sandbox, "max_output_bytes", MAX_OUTPUT))))
    reach = max((len(form) for form in forms), default=0)
    out, err = _Stream(limit, reach), _Stream(limit, reach)
    _note_use(loader, asked.skill)
    started = time.monotonic()
    result = await sandbox.execute_python(
        _LAUNCHER.format(script=asked.script, args=list(asked.args)), "skill-script.py",
        sinks=StreamSinks(stdout=out.write, stderr=err.write),
        execution_context={
            "mode": "strict", "env": {**values, **_ENVIRONMENT}, "check_current": still_current,
            # Without compiled copies: Python may prefer one to the source the owner read.
            "tree": {"files": {item.relative_path: item.content for item in snapshot.files
                               if item.kind == "file" and "__pycache__" not in item.relative_path.split("/")},
                     "env": ("NERVA_SKILL_DIR",)},
            "private": {"files": files, "env": ("NERVA_SKILL_CREDENTIALS", "HERMES_HOME")},
        })
    refused = str(getattr(result, "refusal_reason", "") or "")
    (stdout, cut_out), (stderr, cut_err) = await asyncio.to_thread(
        lambda: (out.text(forms, "OUTPUT"), err.text(forms, "ERROR")))
    script = snapshot.read_bytes(asked.script) or b""
    facts = {"skill": asked.skill, "script": asked.script, "script_sha256": hashlib.sha256(script).hexdigest(),
             "fingerprint": asked.fingerprint, "values": list(asked.values),
             "credential_files": list(asked.credential_files), "exit_code": result.exit_code,
             "timed_out": bool(result.timed_out)}
    _record(audit, actor, refused, facts)
    if refused:
        raise RunRefused(refused, WHY.get(refused, "the sandbox did not run the script"))
    if result.timed_out:
        stderr = f"{stderr}\n{result.stderr}".strip()       # the sandbox's own words
    elif not out.total and not err.total and not result.success:
        # It ended before the script said anything: what is left to tell is the sandbox's word.
        stderr = skill_secrets.scrub(result.stderr, values.values())[:2000]
    return {"ok": bool(result.success) and not result.timed_out, "skill": asked.skill, "script": asked.script,
            "exit_code": result.exit_code, "timed_out": bool(result.timed_out), "stdout": stdout, "stderr": stderr,
            "truncated": cut_out or cut_err, "duration": round(time.monotonic() - started, 3),
            "given": {"values": list(asked.values), "credential_files": list(asked.credential_files)}}


def _note_use(loader: Any, name: str) -> None:
    try:
        loader.note_usage(name, "use")
    except Exception:  # noqa: BLE001 — a count
        logger.debug("a use of the skill %s was not counted", name, exc_info=True)


def _record(audit: Any, actor: str, refused: str, facts: dict) -> None:
    """Names, hashes and the outcome; never a value, an argument or what the script printed."""
    logger.info("script %s of skill %s: %s", facts["script"], facts["skill"], refused or f"exit {facts['exit_code']}")
    if not callable(getattr(audit, "record", None)):
        return
    try:
        audit.record(actor=actor, action="skill.script.refused" if refused else "skill.script.run",
                     why=f"{facts['script']} of skill {facts['skill']} in the closed sandbox"
                         + (f": {refused}" if refused else ""),
                     cause="skills.scripts", metadata=facts)
    except Exception:  # noqa: BLE001 — a projection
        logger.warning("a run of a skill's script was not projected to the intent log", exc_info=True)


# ── the model's tool ─────────────────────────────────────────────────────────

DESCRIPTION = (
    "Run one Python script a skill ships under scripts/ in a closed container: no network, read-only files, "
    "and only the setup values and credential files the owner stored for that skill. Every run needs the "
    "owner's approval. The script reads its values from its environment and its files from "
    "$NERVA_SKILL_CREDENTIALS; you never see either. What it prints is returned."
)
INPUT_SCHEMA = {
    "type": "object", "required": ["skill", "script"], "additionalProperties": False,
    "properties": {
        "skill": {"type": "string", "description": "The skill's name, as skills_list gives it."},
        "script": {"type": "string", "description": "The script's path in the skill, such as scripts/report.py."},
        "args": {"type": "array", "items": {"type": "string", "maxLength": MAX_ARG_CHARS}, "maxItems": MAX_ARGS,
                 "description": "Command-line arguments for the script. The owner reads them on the card."},
    },
}
#: What the hub adds to the call, so that the card names it and the run is held to it.
_BOUND = ("values", "credential_files", "fingerprint")
ROLLBACK = RollbackContract(
    mode="implementation_specific",
    description=("The container keeps nothing: no network, a read-only filesystem, and memory that ends with the "
                 "run. The skill's own files and the owner's credential files are copies in it."),
    limitations="What the script printed is in the conversation.",
)


def register_skill_run_tool(server, *, loader: Callable[[], Any], sandbox: Callable[[], Any],
                            audit: Callable[[], Any] = lambda: None) -> str:
    """Expose ``skill_run``: gated, and offered only while the Docker sandbox can take it."""
    from agents.core.tool_rpc import ToolRPCValidationError, checking_a_card, current_tool_actor

    from .tools import _gate

    def planned(args: Mapping[str, Any]) -> Plan:
        name, actor, target = args.get("skill"), current_tool_actor(), loader()
        skill = getattr(target, "skills", {}).get(name) if isinstance(name, str) else None
        # First: of another agent's skill this one is not told whether it is off, held or not set up.
        if skill is not None and target.of_another_agent(skill, actor):
            raise RunRefused("unknown_skill")
        asked = plan(skill, args.get("script"), args.get("args", []))
        if _gate(target, name, actor) is not skill:
            raise RunRefused("unknown_skill")
        return asked

    def preflight(args: dict) -> dict:
        """What the card shows, whole; and, once it is approved, the same again or a refusal."""
        if set(args) - set(INPUT_SCHEMA["properties"]) - set(_BOUND):
            raise ToolRPCValidationError("bad_args")
        try:
            now = planned(args).shown()
        except RunRefused as exc:
            raise ToolRPCValidationError(exc.reason, detail=exc.detail) from None
        absent = [key for key in _BOUND if key not in args]
        if absent and checking_a_card():
            raise ToolRPCValidationError("not_named", detail=f"{WHY['not_named']} (no {', '.join(absent)}); ask again")
        if any(key in args and args[key] != now[key] for key in _BOUND):
            raise ToolRPCValidationError("changed", detail=WHY["changed"])
        return now

    def label(args: dict) -> dict:
        # Everything is in the card's arguments, in full; a title is short.
        what = f"{args['script']} of {args['skill']}"
        if len(what) > 120 or not _PLAIN.fullmatch(args["skill"]):
            what = "a skill's script, named in the request"
        return {"notice": f"{what}, given {len(args['values'])} stored value(s) and "
                          f"{len(args['credential_files'])} credential file(s)"}

    async def handle(args: dict) -> dict:
        asked = Plan(skill=args["skill"], script=args["script"], args=tuple(args["args"]),
                     values=tuple(args["values"]), credential_files=tuple(args["credential_files"]),
                     fingerprint=args["fingerprint"])
        return await run(loader(), asked, sandbox=sandbox(), actor=current_tool_actor() or "agent", audit=audit())

    def usable() -> bool:
        box = sandbox()
        return bool(box is not None and callable(getattr(box, "carries_context", None)) and box.carries_context())

    server.register_tool(TOOL, handle, gated=True, description=DESCRIPTION, input_schema=INPUT_SCHEMA,
                         capability_id=f"tool:{TOOL}", preflight=preflight, classifier=label,
                         untrusted_output=True, risk="sensitive", rollback=ROLLBACK, available=usable)
    return TOOL


__all__ = ["DESCRIPTION", "MAX_ARGS", "MAX_ARG_CHARS", "MAX_OUTPUT", "Plan", "RunRefused", "TOOL", "WHY",
           "file_secrets", "plan", "register_skill_run_tool", "run", "scripts_of", "standing_problem", "withheld"]
