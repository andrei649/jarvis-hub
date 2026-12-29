"""K1: the model may write one script that orchestrates many tool calls.

K0 (``sandbox_invocation.py``) answered *on whose authority* a call from inside the
sandbox is made. This is the door K0 was built in front of: ``execute_code`` puts the
existing governed pipeline on the tool surface, so the model can filter, branch and
loop over tool results **inside** the sandbox instead of paying context for every
intermediate byte. Nothing about the transport is new — ``ToolRPCSandboxRuntime``,
the file-RPC shim and the allowlist are unchanged. What is new is that a model turn
can reach them, and the conditions under which it may.

Four properties make offering it safe, and each is a refusal a test pins:

* **It calls K0; it derives nothing.** The offered set, the identity and the lifetime
  all come from ``sandbox_invocation.bind`` over the live registry and the turn's own
  principal. There is no argument for any of them, so a script cannot ask to be
  someone else or to reach a tool the turn was not shown.
* **It cannot call itself.** ``execute_code`` is removed from the registry rows handed
  to ``bind``, so a script that calls it gets ``tool_not_offered`` — one script, one
  container, one budget, no recursive fan-out.
* **It never runs outside isolation.** Without a Docker/WASM backend the call is
  refused rather than falling back to the host interpreter. The subprocess fallback
  is for a developer at a terminal, never for model-written code. The delivery plan
  asked for the tool to be *offered* only when a backend is usable; it is offered on
  the owner's switch and refuses at call time instead, because a per-turn
  availability probe is a mechanism this codebase does not have — that is H295's
  own open gap, and registering on a boot-time probe would make the offered set
  depend on whether a daemon happened to be up when the hub started.
* **It is off until the owner turns it on.** ``llm.execute_code`` defaults to False and
  the tool is not registered at all while it is off — an unusable tool on the surface
  costs the model context and teaches it to try something that always refuses.

**The owner is asked where the Action Kernel says so.** It answers code of a model with "ask
the owner", so the call files a card with the whole code (``code_requests``) and the code runs
once that is accepted: one yes for a kept session, or for the one script without sessions.

Otherwise ungated, and that is a claim about the container rather than about the code: inside the
sandbox a gated tool cannot execute at all — ``ToolRPCServer.handle`` answers
``approval_required`` and enqueues the owner's card — the network is ``--network none``,
the filesystem is read-only, and every response is secret-scrubbed on the way back.
``untrusted_output=True`` because stdout is whatever third-party content the script
chose to print, so the tool loop fences it as DATA and raises the turn's taint.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from time import monotonic

from . import code_interruptions
from .action_origin import current_action_origin
from .capability_manifests import RollbackContract
from .env_config import is_hub_name, process_env
from .environments.output_limits import (
    MAX_LINE_LENGTH,
    MAX_OUTPUT_BYTES,
    MAX_OUTPUT_LINES,
    StreamSinks,
    TruncatedText,
    cap_lines,
    truncate_text,
)
from .principal import PRIVATE, audience_of
from .sandbox_invocation import bind
from .security.taint import is_untrusted_source
from .session_kernels import OWNER_NOT_ASKED, TEARDOWN_UNCONFIRMED
from .tool_result_store import DEFAULT_PAGE_BYTES, page_recipe
from .tool_rpc import ToolRPCValidationError, current_tool_actor

logger = logging.getLogger("jarvis.code_tools")

TOOL = "execute_code"
#: H325 — what the capability registry says a run leaves behind.
ROLLBACK = RollbackContract(
    mode="implementation_specific",
    description=("The container keeps nothing (read-only filesystem, no network); each tool a "
                 "script calls has that tool's effect and rollback, and a gated one still "
                 "queues for the owner's approval."),
    limitations=("A session kernel keeps interpreter state from cell to cell until it is reset; "
                 "what a called tool wrote is undone only as that tool allows."),
)
SETTING = "llm.execute_code"
SESSION_SETTING = "llm.execute_code_sessions"
MAX_TOOL_CALLS_SETTING = "security.sandbox_max_tool_calls"

MAX_CODE_CHARS = 32_768
#: Hermes's own stdout budget, and a *ceiling* rather than a second truncation: the
#: sandbox already bounds each stream at ``max_output_bytes`` while it reads the child,
#: with an honest inline notice. So this pass runs only on a host configured to allow
#: more than this, and is skipped when the sandbox's own cap is already the tighter of
#: the two — one truncation, one notice, never two nested ones.
#: The figure itself is imported (H298): it is the same limit the tool loop applies,
#: and a second copy of it here is how the two silently drifted apart.
DEFAULT_MAX_TOOL_CALLS = 50

CODE_REQUIRED = "code_required"
CODE_TOO_LONG = "code_too_long"
INVALID_ARGS = "invalid_args"
SESSION_DENIED = "cell_denied"
DISABLED = "code_execution_disabled"
SANDBOX_UNAVAILABLE = "sandbox_unavailable"
RAW_CREDENTIAL = "raw_credential_refused"
NOT_ISOLATED = "sandbox_not_isolated"
AUTHORITY_UNAVAILABLE = "authority_unavailable"

#: A card of the owner stands behind what runs in here, so the kernel's "ask the owner" is answered: code gets
#: this far only into a session such a card started, or as the approved card itself.
_OWNER_ASKED: ContextVar[bool] = ContextVar("nerva_owner_asked_for_code", default=False)
#: The caller an approved card runs for: it runs outside the turn that asked.
_ACTS_FOR: ContextVar[tuple | None] = ContextVar("nerva_code_acts_for", default=None)


class _AskOwner(ToolRPCValidationError):
    """The kernel wants the owner's yes, and nothing here has it."""


def _refusal(refused: ToolRPCValidationError) -> dict:
    if isinstance(refused, _AskOwner):
        raise refused
    return {"ok": False, "reason": refused.reason, **({"detail": refused.detail} if refused.detail else {})}


@contextmanager
def _owner_asked() -> Iterator[None]:
    token = _OWNER_ASKED.set(True)
    try:
        yield
    finally:
        _OWNER_ASKED.reset(token)


INPUT_SCHEMA = {
    "type": "object",
    "required": ["code"],
    "additionalProperties": False,
    "properties": {
        "code": {"type": "string", "minLength": 1, "maxLength": MAX_CODE_CHARS},
        # K2 only, and advertised only when session kernels are on: start this cell
        # in a fresh interpreter. Losing state has to be something a caller can ask
        # for on purpose, or the only way out of a wedged namespace is a new session.
        "reset": {"type": "boolean"},
    },
}

SESSION_SCHEMA = INPUT_SCHEMA
ONESHOT_SCHEMA = {
    "type": "object", "required": ["code"], "additionalProperties": False,
    "properties": {"code": INPUT_SCHEMA["properties"]["code"]},
}

DESCRIPTION = (
    "Run one Python script in the isolated sandbox. Inside it, "
    "jarvis_tool_call(name, args) reaches the same tools this turn was offered, so "
    "many calls can be filtered and combined without returning here between them. "
    "Import offered tools with from jarvis_tools import tool_name; functions accept "
    "the tool schema's arguments and return the same RPC envelope."
)
SESSION_DESCRIPTION = DESCRIPTION + (
    " Variables, imports and loaded data persist between calls in this session; the "
    "result says whether it continued or started over. Pass reset=true for a fresh "
    "interpreter."
)


def _output_ceiling(sandbox) -> tuple[int, bool]:
    """The byte ceiling on each stream, and whether *this* layer is the one enforcing it.

    The sandbox bounds its child's streams as it reads them, so the effective limit is
    the smaller of the two. When that is the sandbox's own cap this layer must not run:
    the text it would re-truncate already ends in the sandbox's omission notice, and a
    notice nested inside a notice is worse than either.
    """
    try:
        sandbox_limit = int(getattr(sandbox, "max_output_bytes", MAX_OUTPUT_BYTES))
    except (TypeError, ValueError):
        sandbox_limit = MAX_OUTPUT_BYTES
    limit = max(8, min(MAX_OUTPUT_BYTES, sandbox_limit))
    return limit, limit < sandbox_limit


def _cap(text: str, limit: int, label: str, binding: bool) -> TruncatedText:
    """Apply this layer's ceilings, or hand the sandbox's own capped text back.

    Shape first, then bytes (H298), and the order is load-bearing in both directions.

    The line limits catch what a byte cap cannot see: a run that emitted one 5 MB
    line, or fifty thousand short ones, can come back under the byte budget and still
    bury the window and the terminal. They run on every path, including the one where
    the sandbox did the byte truncation itself.

    They run *first* because a byte-truncated stream carries its notice in the middle,
    between the head and the tail — exactly the part a line cap elides. Shaping
    afterwards silently ate that notice, and a truncation the reader is not told about
    is the audit-versus-model divergence this whole row exists to end. Run this way
    each layer counts the true total it was handed, and the byte notice, applied last,
    survives.
    """
    body = str(text or "")
    original = len(body.encode("utf-8"))
    shaped = cap_lines(body, max_lines=MAX_OUTPUT_LINES, max_line_length=MAX_LINE_LENGTH)
    if not binding:
        if not shaped.capped:
            return TruncatedText(text=body, truncated=False,
                                 original_bytes=original, omitted_bytes=0)
        return TruncatedText(
            text=shaped.text,
            truncated=True,
            original_bytes=original,
            omitted_bytes=max(0, original - len(shaped.text.encode("utf-8"))),
        )
    capped = truncate_text(shaped.text, max_content_bytes=limit, label=label)
    if not shaped.capped:
        return capped
    return TruncatedText(
        text=capped.text,
        truncated=True,
        original_bytes=original,
        omitted_bytes=max(0, original - len(capped.text.encode("utf-8"))),
    )


def _interrupted_preview(text: str, limit: int, marker: str = "") -> tuple[str, bool]:
    """Keep partial bytes within the normal per-stream budget, reserving the marker."""
    shaped = cap_lines(text, max_lines=MAX_OUTPUT_LINES, max_line_length=MAX_LINE_LENGTH)
    raw = shaped.text.encode("utf-8")
    marker_bytes = len(marker.encode("utf-8"))
    budget = max(0, limit - marker_bytes - (1 if marker and raw else 0))
    kept = raw[:budget].decode("utf-8", errors="ignore")
    body = f"{kept}\n{marker}" if kept and marker else kept or marker
    return body, shaped.capped or len(raw) > budget


def _int_setting(settings: Callable[[str, object], object], key: str, default: int) -> int:
    try:
        return int(settings(key, default))
    except (TypeError, ValueError):
        return default


#: What a spilled stream is called in the store, and therefore in the result. Two
#: names rather than one so an owner reading the directory can tell them apart
#: without opening the files.
_STREAM_TOOLS = {"STDOUT": "execute-code-stdout", "STDERR": "execute-code-stderr"}

#: The tool a spilled stream is paged back with (H661). A run's own offer decides
#: whether the notice may name it: see `_stream_fields`.
_READ_TOOL = "file_read"


def _spill_notice(key: str, landed, recipe: Mapping[str, object] | None, *,
                  offered: bool = True) -> str:
    """Hermes' "FULL output saved to {path} — page it with read_file(…)", made exact.

    With a reader on offer, the notice *is* the call — path, offset and page size
    filled in — and says how to continue. Without one it says so, and why (not offered
    to this turn, or unable to open that file), because a call the model would be
    refused sends it straight back to re-running the script, which is the expensive
    thing the spill exists to avoid. A capped spill says where the stream's bytes stop
    — the kept bytes, not the file size, which includes the marker — so the model does
    not page to the marker and take it for the end.
    """
    if recipe is not None:
        text = (
            f"FULL {key} ({landed.original_bytes} bytes) saved to {landed.path} — page it "
            f"with {recipe['call']} and pass each page's next_offset back as offset until "
            f"a page has none, instead of running this again."
        )
    else:
        why = ("is not offered to this turn" if not offered
               else "cannot open that file from this turn")
        text = (
            f"FULL {key} ({landed.original_bytes} bytes) saved to {landed.path} for the "
            f"owner; {_READ_TOOL} {why}, so it cannot be paged from here. Do not run this "
            f"again only to see the omitted part."
        )
    if landed.capped:
        text += (
            f" The file keeps the first {landed.kept_bytes} bytes of the stream, then a "
            f"'[... spill capped ...]' marker ({landed.stored_bytes} bytes on disk); the "
            f"end of the stream survives only in the tail shown in {key}."
        )
    return text


def _page_bytes(limit: int) -> int:
    """The page a stream recipe proposes: the inline ceiling, but never above the floor.

    ``file_read`` is pinned never to spill (it is how a spill is read back), so a page
    enters the context whole. :data:`DEFAULT_PAGE_BYTES` is the smallest per-result
    allowance any model gets; a bigger first page would put several results' worth
    into one message on the smallest window. The model may still ask for more.
    """
    return max(1, min(int(limit), DEFAULT_PAGE_BYTES))


def _stream_fields(label: str, capped: TruncatedText, spill, *,
                   page_bytes: int, readable: bool) -> dict:
    """The keys that tell the model where the rest of a stream went, or nothing.

    Keep a spill whenever this layer removed content, even if its omission notice
    makes the preview longer. Also compare captured bytes: the sandbox's reader
    may have dropped the middle before this layer saw it, leaving
    ``capped.truncated=False`` despite missing content.

    ``readable`` is whether this run's own offer includes ``file_read`` — the same
    set the turn was shown — and the store's probe must agree too (``file_read`` can
    open *this* file); only then does the result carry ``<stream>_read_with``.
    ``page_bytes`` is the inline ceiling; the recipe proposes :func:`_page_bytes` of it.
    """
    if spill is None:
        return {}
    shown = len(capped.text.encode("utf-8"))
    if not capped.truncated and spill.written_bytes <= shown:
        spill.discard()
        return {}
    landed = spill.close()
    if landed is None:
        return {}
    key = label.lower()
    recipe = None
    if readable and landed.readable:
        recipe = page_recipe(landed.path, page_bytes=_page_bytes(page_bytes))
    fields = {
        f"{key}_file": landed.path,
        f"{key}_reference": landed.reference,
        f"{key}_bytes": landed.original_bytes,
        f"{key}_sha256": landed.sha256,
        f"{key}_notice": _spill_notice(key, landed, recipe, offered=readable),
    }
    if recipe is not None:
        fields[f"{key}_read_with"] = {"tool": recipe["tool"], "arguments": recipe["arguments"]}
    if landed.capped:
        fields[f"{key}_spill_capped"] = True
        fields[f"{key}_kept_bytes"] = landed.kept_bytes
        fields[f"{key}_file_bytes"] = landed.stored_bytes
    return fields


class CodeExecutionTool:
    """The handler, as an object so the wiring stays readable and testable."""

    def __init__(
        self,
        server,
        *,
        sandbox: Callable[[], object],
        settings: Callable[[str, object], object],
        agent_patterns: Callable[[str], Sequence[str] | None] | None = None,
        principal: Callable[[], object] | None = None,
        session_id: Callable[[], str] | None = None,
        kernels=None,
        authorizer: Callable[..., object] | None = None,
        result_store=None,
        shared_session: Callable[[], bool] | None = None,
        environment_registry=None,
        environment_source=None,
        project_redactor=None,
        credential_boundary=None,
        refusal_for: Callable[..., str | None] | None = None,
        requests=None,
    ) -> None:
        self._server = server
        self._sandbox = sandbox
        self._settings = settings
        self._agent_patterns = agent_patterns
        self._principal = principal
        self._session_id = session_id
        # Whether the turn runs on the owner's shared session (H315 second review): a
        # script's reach is narrowed exactly as the turn's offer is. Unknown is yes.
        self._shared_session = shared_session
        # K2. Absent, or switched off, and every call is the K1 one-shot path.
        self._kernels = kernels
        self._authorizer = authorizer
        # H305/H595. Absent, and an over-long stream is truncated as before; the
        # feature adds a complete copy, it never becomes a dependency.
        self._result_store = result_store
        self._environment_registry = environment_registry
        self._environment_source = process_env if environment_source is None else environment_source
        self._project_redactor = project_redactor
        # H035/H493. Absent, and a credential is withheld from every script: there is no
        # way to use one, and the value itself is never handed over instead.
        self._credential_boundary = credential_boundary
        # H672. Asked before each call a script makes: what its caller may use now.
        self._refusal_for = refusal_for
        # H305/H540. The owner's yes and the machine the owner named; absent, code that needs a yes is refused.
        self._requests = requests
        if requests is not None:
            requests.register(self._approved_code)
        self._context_key = os.urandom(32)

    def _execution_context(self, invocation, *, elsewhere=False):
        from .code_context import normalize_mode
        from .code_env import prepare_code_env

        owner = invocation.principal == "owner" and self._read_by_the_owner_alone()
        mode = normalize_mode(self._settings("llm.execute_code_mode", None))
        root = self._settings("llm.execute_code_project_root", "") if owner else ""
        if not isinstance(root, str):
            raise ValueError("invalid_project_root")
        env = {}
        interpreter_env = {}
        credentials: dict[str, str] = {}
        withheld: list[str] = []
        if owner and self._environment_registry is not None:
            names = self._environment_registry.resolve_names(
                agent=invocation.agent, principal=invocation.principal,
                session_id=invocation.session_id,
                machine_allowlist=lambda: self._settings("llm.execute_code_env_passthrough", ()))
            env = prepare_code_env(self._environment_source, allowed_names=names)
            env, credentials, withheld = self._without_credentials(env, invocation)
            for name in ("VIRTUAL_ENV", "CONDA_PREFIX"):
                value = (self._environment_source(name) if callable(self._environment_source)
                         else self._environment_source.get(name))
                if isinstance(value, str) and "\x00" not in value:
                    interpreter_env[name] = value
        needed = mode == "strict" or bool(root) or bool(env) or bool(interpreter_env)
        if not needed and not credentials and not withheld:
            return None, ""
        # A binding is no reason to refuse a script that has nothing else to carry: on a
        # backend without contexts (WASM) it runs as it did, without tokens, and says so.
        report_only = not elsewhere and not needed and not self._carries_context()
        if report_only:
            withheld, credentials = sorted({*withheld, *credentials}), {}
        context = {"mode": mode, "project_root": root, "env": env,
                   "interpreter_env": interpreter_env}
        # A public hash of a low-entropy credential would reveal its value. Use a
        # process-private keyed revision instead; only this opaque id enters keys.
        # The credentials' values count here, so a rotated or revoked one starts a fresh
        # interpreter, and go no further: the context carries their names only.
        revision = hmac.new(self._context_key, json.dumps(
            {**context, "credentials": credentials, "withheld": withheld} if credentials or withheld
            else context, sort_keys=True).encode(), hashlib.sha256).hexdigest()
        context["redact"] = self._project_redactor
        context["credential_names"] = sorted(credentials)
        context["withheld_names"] = withheld
        context["report_only"] = report_only
        return context, revision

    def _read_by_the_owner_alone(self) -> bool:
        """H278: what a script prints goes into the answer, so where a group reads that, the
        script is given neither the owner's project nor the owner's variables. Unknown is no."""
        acts_for = _ACTS_FOR.get()
        try:
            if acts_for is not None:
                return audience_of(acts_for[0]) == PRIVATE
            return audience_of(None if self._principal is None else self._principal()) == PRIVATE
        except Exception:
            return False

    def _carries_context(self) -> bool:
        """The backend can take a context. Unknown is yes: it then refuses one itself."""
        try:
            check = getattr(self._sandbox(), "carries_context", None)
            return bool(check()) if callable(check) else True
        except Exception:
            return True

    @staticmethod
    def _passed(context):
        """The context a one-shot backend receives; one kept for the report is not passed. (A
        session worker starts on its own, and its startup check needs the context.)"""
        return None if context is None or context.get("report_only") else context

    def _without_credentials(self, env, invocation):
        """``(plain variables, credentials with a token, names withheld)`` (H035/H493).

        A script never receives a credential's value. One the owner bound to its service is
        replaced by an opaque token when the run starts (:meth:`_lease`); any other is left
        out and named in the result. A bound name needs no second declaration: the binding is
        the owner's word that this service may be used from a script."""
        from .security.credential_boundary import carries_credential

        boundary = self._credential_boundary
        withhold = carries_credential if boundary is None else boundary.carries_credential
        granted: dict[str, str] = {}
        if boundary is not None:
            probe = boundary.lease(agent=invocation.agent, names=boundary.bindings())
            for name in probe.env:
                try:
                    value = boundary.value_of(name)
                except Exception:
                    value = None
                if value:
                    granted[name] = value
        plain, withheld = {}, []
        for name, value in env.items():
            if name in granted:
                continue
            if withhold(name, value):
                withheld.append(name)
            else:
                plain[name] = value
        return plain, granted, sorted(withheld)

    def _lease(self, invocation, context):
        """Fresh tokens for this one run, dead when it ends or its authority does."""
        names = (context or {}).get("credential_names") or ()
        if self._credential_boundary is None or not names:
            return None
        return self._credential_boundary.lease(
            agent=invocation.agent, names=names, expires_at=invocation.expires_at)

    @staticmethod
    def _credential_report(context, lease) -> dict:
        """What the script was given in place of keys, for the model and the owner."""
        withheld = list((context or {}).get("withheld_names") or ())
        granted = [binding.as_dict() for binding in lease.bindings()] if lease is not None else []
        if not withheld and not granted:
            return {}
        report: dict = {}
        if granted:
            report["tokens"] = granted
            report["use"] = ("each variable holds a token for this run only; send it in the named header "
                             "with urllib.request or jarvis_http_request(method, url, headers, body), "
                             "to the listed address")
        if withheld:
            report["withheld"] = withheld
            report["withheld_why"] = (
                "a script never receives a key, and this sandbox backend cannot give it a token in its "
                "place; that needs Docker" if context.get("report_only") else
                "a script never receives a key; the owner can bind each to its service in "
                "the setting security.credential_bindings")
        return {"credentials": report}

    def _holds_key(self, code: str) -> bool:
        """The script spells out a credential the hub holds: refuse it before it runs."""
        if self._credential_boundary is None:
            return False
        return self._credential_boundary.holds_known_value(code)

    def _context_requires_grant(self, invocation):
        from .code_context import normalize_mode

        mode = normalize_mode(self._settings("llm.execute_code_mode", None))
        owner = invocation.principal == "owner"
        return mode == "strict" or (owner and (
            self._environment_registry is not None
            or bool(self._settings("llm.execute_code_project_root", ""))))

    def _revalidate_context(self, invocation, revision):
        self._authorize_cell(invocation, revalidate=True)
        try:
            _current, current_revision = self._execution_context(invocation)
        except (ValueError, TypeError):
            raise ToolRPCValidationError("code_context_changed") from None
        if current_revision != revision:
            raise ToolRPCValidationError("code_context_changed")

    # ── authority ────────────────────────────────────────────────────────────

    def _offerable(self) -> list[Mapping[str, object]]:
        """The live registry minus this tool: one script never starts another."""
        return [row for row in self._server.tools() if row.get("name") != TOOL]

    def _invocation(self):
        """Bind this run's authority with K0, from host state only.

        The agent is the actor ``ToolRPCServer.handle`` is already running as, not a
        name from the arguments, and the principal and origin are the turn's own
        ContextVars — the same inputs the tool profile used to decide that this turn
        could see ``execute_code`` in the first place. Re-resolving them here is what
        keeps the inner reach equal to the outer offer instead of merely similar.
        """
        agent = current_tool_actor() or getattr(self._server, "agent", "jarvis")
        patterns = None
        if self._agent_patterns is not None:
            try:
                patterns = self._agent_patterns(agent)
            except Exception:
                logger.warning("agent tool patterns unreadable; binding without them",
                               exc_info=True)
                patterns = ()
        principal = None
        if self._principal is not None:
            try:
                principal = self._principal()
            except Exception:
                # Nobody in particular is the guest posture, never the owner's.
                principal = None
        session = ""
        if self._session_id is not None:
            try:
                session = str(self._session_id() or "")
            except Exception:
                session = ""
        try:
            shared = True if self._shared_session is None else bool(self._shared_session())
        except Exception:
            shared = True
        invocation, _decision = bind(
            tools=self._offerable(),
            agent=agent,
            principal=principal,
            origin=current_action_origin(),
            session_id=session,
            settings=self._settings,
            agent_patterns=patterns,
            shared_session=shared,
            refusal_for=self._refusal_for,
            outer={"name": TOOL, "gated": False},
        )
        return invocation

    # ── the arguments ────────────────────────────────────────────────────────

    def sessions_on(self) -> bool:
        """Use the resident manager by default; retain an explicit owner opt-out."""
        if self._kernels is None:
            return False
        try:
            return self._settings(SESSION_SETTING, True) is True
        except Exception:
            logger.warning("session-kernel setting unreadable; leaving it off",
                           exc_info=True)
            return False

    def preflight(self, args: Mapping[str, object]) -> dict:
        """Enforce the advertised schema; the server only advertises it.

        ``input_schema`` is what the model is shown, not a validator — every other
        bounded tool here pairs it with a preflight, and a length cap the server does
        not enforce is decoration. Refusing an unknown key matters more than the cap:
        this tool's whole contract is that the only thing a caller supplies is code.
        """
        allowed = {"code", "reset"} if self.sessions_on() else {"code"}
        if set(args) - allowed:
            raise ToolRPCValidationError(INVALID_ARGS)
        code = args.get("code")
        if not isinstance(code, str) or not code.strip():
            raise ToolRPCValidationError(CODE_REQUIRED)
        if len(code) > MAX_CODE_CHARS:
            raise ToolRPCValidationError(CODE_TOO_LONG)
        reset = args.get("reset", False)
        if not isinstance(reset, bool):
            raise ToolRPCValidationError(INVALID_ARGS)
        return {"code": code, **({"reset": True} if reset else {})}

    # ── the call ─────────────────────────────────────────────────────────────

    def _elsewhere(self) -> bool:
        """The owner named another machine for code (H540), which then needs no Docker on this one."""
        return self._requests is not None and bool(self._requests.chosen())

    def _isolated_sandbox(self):
        """``(sandbox, None)``, or ``(None, refusal)`` when no code may run on this computer."""
        sandbox = None
        try:
            sandbox = self._sandbox()
        except Exception:
            logger.warning("sandbox unavailable for execute_code", exc_info=True)
        if sandbox is None:
            return None, {"ok": False, "reason": SANDBOX_UNAVAILABLE}
        # Isolation is re-read per call, not at registration: a host whose Docker
        # daemon stopped since boot refuses the call rather than quietly running
        # model-written code on the host interpreter.
        try:
            isolated = bool(sandbox.is_isolated())
        except Exception:
            isolated = False
        return (sandbox, None) if isolated else (None, {"ok": False, "reason": NOT_ISOLATED})

    async def execute(self, args: Mapping[str, object]) -> dict:

        if self._settings(SETTING, False) is not True:
            return {"ok": False, "reason": DISABLED}
        elsewhere = self._elsewhere()
        sandbox, refused = (None, None) if elsewhere else self._isolated_sandbox()
        if refused is not None:
            return refused
        try:
            invocation = self._invocation()
        except Exception:
            # A run with no authority would still execute plain Python and refuse
            # every tool call. That is a confusing half-success for the model, so
            # the whole call is refused instead.
            logger.warning("execute_code authority binding failed", exc_info=True)
            return {"ok": False, "reason": AUTHORITY_UNAVAILABLE}

        capture = code_interruptions.PartialOutput()

        async def run_bound():
            token = code_interruptions.capture_scope(capture)
            # A call made from inside approved code (another agent's turn, say) has no yes of its own.
            _OWNER_ASKED.set(False)
            _ACTS_FOR.set(None)
            try:
                return await self._execute_bound(invocation, args, sandbox, elsewhere)
            finally:
                code_interruptions.reset_capture(token)

        child = asyncio.create_task(run_bound(), name="execute-code-cell")
        active = (code_interruptions.register(invocation.session_id, child, capture)
                  if code_interruptions.is_conversation(invocation.session_id) else None)
        started = monotonic()
        try:
            result = await child
        except asyncio.CancelledError:
            # A disconnected request cancels the parent task too. Only a trusted
            # new-message signal may turn the child's cancellation into a result.
            if (active is None or not active.interrupted
                    or asyncio.current_task().cancelling()):
                raise
            limit, _binding = _output_ceiling(sandbox)
            stdout, out_truncated = _interrupted_preview(
                capture.stdout, limit, code_interruptions.MARKER)
            stderr, err_truncated = _interrupted_preview(capture.stderr, limit)
            result = {
                "ok": False, "status": "interrupted",
                "stdout": stdout,
                "stderr": stderr,
                "tool_calls": capture.tool_calls, "tool_calls_made": capture.tool_calls,
                "duration": monotonic() - started,
                "duration_seconds": monotonic() - started,
                "state_lost": True,
                "session": self.sessions_on(),
                "truncated": capture.truncated or out_truncated or err_truncated,
                "output_limit": limit,
                "tainted": bool(capture.stdout or capture.stderr),
            }
        finally:
            code_interruptions.unregister(active)
        if "status" not in result and ("stdout" in result or "stderr" in result):
            result["status"] = ("timeout" if result.get("timed_out")
                                or result.get("reason") == "timed_out" else
                                "success" if result.get("ok") else "error")
        if "status" in result:
            stdout, stderr = str(result.get("stdout") or ""), str(result.get("stderr") or "")
            result.setdefault("output", f"{stdout}\n{stderr}" if stdout and stderr else stdout or stderr)
            result.setdefault("tool_calls_made", result.get("tool_calls", 0))
            result.setdefault("duration_seconds", result.get("duration", monotonic() - started))
        if result.get("tainted") is True:
            # The code handler runs in its own child task so ingress can cancel
            # only that child. ContextVar origin changes inside it do not flow
            # back to the awaiting model turn; carry the result's taint across.
            from .security.recall_taint import mark_turn_recall_tainted
            mark_turn_recall_tainted()
        return result

    async def _execute_bound(self, invocation, args: Mapping[str, object], sandbox, elsewhere: bool = False) -> dict:

        code, reset = str(args.get("code") or ""), bool(args.get("reset"))
        if self._holds_key(code):
            return {"ok": False, "reason": RAW_CREDENTIAL}
        if not elsewhere and not self._kernel_wants_the_owner(invocation):
            try:
                return await self._run_here(invocation, code, sandbox, reset=reset)
            except _AskOwner as wanted:
                if self._requests is None:
                    return {"ok": False, "reason": wanted.reason, "detail": wanted.detail}
        elif elsewhere and not self.sessions_on():
            return {"ok": False, "reason": "sessions_disabled", "detail":
                    f"Code on another machine runs in a kept session. Turn on {SESSION_SETTING} and name an image with its "
                    "digest in llm.execute_code_image, then start Nerva again. Nothing ran."}
        return await self._with_the_owner(invocation, code, sandbox, elsewhere, reset=reset)

    def _kernel_wants_the_owner(self, invocation) -> bool:
        """Asked without counting: a second question for one call would count twice in the kernel's loop breaker."""
        if self._requests is None or getattr(self._authorizer, "revalidate", None) is None or not (
                self.sessions_on() or self._context_requires_grant(invocation)):
            return False
        try:
            self._authorize_cell(invocation, revalidate=True)
        except _AskOwner:
            return True
        except ToolRPCValidationError:
            pass                                       # it says no, and says it again where it is asked in earnest
        return False

    async def _with_the_owner(self, invocation, code: str, sandbox, elsewhere: bool, *, reset: bool) -> dict:
        """Code that needs the owner's yes: into the session that has it, or a card that asks for it."""
        result = {}
        try:
            code = self._requests.admit(invocation, code)
            if self.sessions_on():
                with _owner_asked():
                    run = self._run_elsewhere if elsewhere else self._session_cell
                    result = await run(invocation, code, sandbox=sandbox, reset=reset, owner_yes=False)
                if result.get("reason") != OWNER_NOT_ASKED:
                    return result
            terms = self._terms(invocation, sandbox, elsewhere)
            principal = None if self._principal is None else self._principal()
            asked = await self._requests.ask(invocation, principal, code, terms)
        except ToolRPCValidationError as refusal:
            return _refusal(refusal)
        except (ValueError, TypeError):
            return {"ok": False, "reason": "code_context_invalid"}
        if result.get("state_lost"):
            asked.answer.update(state_lost=True, continuity=result.get("continuity", ""))
        raise asked

    async def _approved_code(self, invocation, principal, args: Mapping[str, object]) -> dict:
        """What the owner accepted: this code, where and with what the card says."""
        code, elsewhere = str(args["code"]), self._elsewhere()
        if self._settings(SETTING, False) is not True:
            return {"ok": False, "reason": DISABLED}
        if self._holds_key(code):
            return {"ok": False, "reason": RAW_CREDENTIAL}
        sandbox, refused = (None, None) if elsewhere else self._isolated_sandbox()
        if refused is not None:
            return refused
        token = _ACTS_FOR.set((principal,))
        try:
            with _owner_asked():
                self._requests.unchanged(args, self._terms(invocation, sandbox, elsewhere))
                if elsewhere:
                    return await self._run_elsewhere(invocation, code, reset=False, owner_yes=True)
                return await self._run_here(invocation, code, sandbox, reset=False, owner_yes=True)
        except (ValueError, TypeError) as refusal:
            return (_refusal(refusal) if isinstance(refusal, ToolRPCValidationError)
                    else {"ok": False, "reason": "code_context_invalid"})
        finally:
            _ACTS_FOR.reset(token)

    def _terms(self, invocation, sandbox, elsewhere: bool) -> dict:
        """What a card says of the place and of what the code gets there. Names, never values."""
        from .code_requests import ONCE
        from .code_requests import SESSION as KEPT

        kept = self.sessions_on()
        context, _revision = self._execution_context(invocation, elsewhere=elsewhere)
        context = context or {}
        root, names = context.get("project_root"), self._declared(context)
        given = [*((f"a copy of the project folder {root}",) if root and context.get("mode") == "project" and not elsewhere else ()),
                 *(() if elsewhere else (f"the variable {name}" for name in names)),
                 *(f"a token in place of {name}" for name in context.get("credential_names") or ())]
        return self._requests.terms(
            invocation, machine=self._requests.machine(invocation.agent) if elsewhere else None, covers=KEPT if kept else ONCE,
            image=(self._requests.image if kept else "none, it is a WebAssembly sandbox"
                   if getattr(sandbox, "active_backend", str)() == "wasm" else str(getattr(sandbox, "docker_image", ""))),
            given=", ".join(given) or "nothing of this computer")

    @staticmethod
    def _declared(context) -> list[str]:
        """The variables the owner declared for scripts, without the hub's own."""
        return sorted(name for name in (context or {}).get("env") or () if not is_hub_name(name))

    async def _run_here(self, invocation, code: str, sandbox, *, reset: bool, owner_yes: bool | None = None) -> dict:
        max_calls = max(0, _int_setting(
            self._settings, MAX_TOOL_CALLS_SETTING, DEFAULT_MAX_TOOL_CALLS))
        if self.sessions_on():
            return await self._session_cell(invocation, code, reset=reset, sandbox=sandbox, owner_yes=owner_yes)
        try:
            requires_grant = self._context_requires_grant(invocation)
            if requires_grant:
                self._authorize_cell(invocation)
            context, revision = self._execution_context(invocation)
        except ToolRPCValidationError as refusal:
            return _refusal(refusal)
        except (ValueError, TypeError):
            return {"ok": False, "reason": "code_context_invalid"}
        if context is not None:
            context["check_current"] = lambda: self._revalidate_context(invocation, revision)
        lease = self._lease(invocation, context)
        report = self._credential_report(context, lease)
        try:
            result = await self._oneshot(invocation, code, sandbox, max_calls=max_calls,
                execution_context=self._passed(context), credentials=lease,
                before_execute=(lambda: self._revalidate_context(invocation, revision))
                    if requires_grant else None)
            return {**result, **report}
        except ToolRPCValidationError as refusal:
            return _refusal(refusal)
        finally:
            if lease is not None:
                lease.close()

    async def _oneshot(self, invocation, code, sandbox, *, max_calls, before_execute=None,
                       execution_context=None, credentials=None):
        from .tool_rpc_runtime import ToolRPCSandboxRuntime
        # Opened before the run because that is the only moment it can be: the
        # sandbox's reader discards the middle of a long stream as it goes, so a
        # spill taken afterwards would be a copy of the truncation. Whether either
        # is worth keeping is decided after, by `_stream_fields`.
        out_spill, err_spill, sinks = self._open_stream_spills()
        capture = code_interruptions.current_capture()
        try:
            run = await ToolRPCSandboxRuntime(
                self._server, sandbox, invocation=invocation, max_tool_calls=max_calls,
                **({"credentials": credentials} if credentials is not None else {}),
            ).run_python(code, sinks=sinks,
                         **({"on_tool_call": capture.tool_called} if capture is not None else {}),
                         **({"execution_context": execution_context} if execution_context is not None else {}),
                         **({"before_execute": before_execute} if before_execute else {}))
        except BaseException:
            self._abandon_stream_spills(out_spill, err_spill)
            raise
        limit, binding = _output_ceiling(sandbox)
        stdout = _cap(run.result.stdout, limit, "STDOUT", binding)
        stderr = _cap(run.result.stderr, limit, "STDERR", binding)
        return {
            "ok": bool(run.result.success) and not run.timed_out,
            "stdout": stdout.text,
            "stderr": stderr.text,
            **_stream_fields("STDOUT", stdout, out_spill, page_bytes=limit,
                             readable=_READ_TOOL in invocation.offered),
            **_stream_fields("STDERR", stderr, err_spill, page_bytes=limit,
                             readable=_READ_TOOL in invocation.offered),
            # True only when *this* pass cut something. When the sandbox's own cap was
            # the tighter one it truncated first, and says so inline in the stream.
            "truncated": stdout.truncated or stderr.truncated,
            "output_limit": limit,
            "exit_code": run.result.exit_code,
            "duration": run.result.duration,
            "tool_calls": run.tool_calls,
            "max_tool_calls": max_calls,
            "timed_out": run.timed_out,
            "offered_tools": sorted(invocation.offered),
            **({"execution_context": run.result.execution_context}
               if getattr(run.result, "execution_context", None) else {}),
            **({"reason": run.result.refusal_reason}
               if getattr(run.result, "refusal_reason", "") else {}),
            **_run_taint(stdout.text, stderr.text,
                         read_untrusted=is_untrusted_source(current_action_origin())),
        }


    def _open_stream_spills(self):
        """A writer per stream, or three ``None``s when there is no store.

        Returns the two writers and the ``StreamSinks`` the sandbox takes, so the
        call site reads as one step rather than three.
        """
        store = self._result_store
        capture = code_interruptions.current_capture()
        out = store.open_stream(tool=_STREAM_TOOLS["STDOUT"]) if store is not None else None
        err = store.open_stream(tool=_STREAM_TOOLS["STDERR"]) if store is not None else None
        if out is None and err is None and capture is None:
            return None, None, None

        def write(chunk, spill, sink):
            if spill is not None:
                spill.write(chunk)
            if sink is not None:
                sink(chunk)

        return out, err, StreamSinks(
            stdout=lambda chunk: write(chunk, out, capture.stdout_sink if capture else None),
            stderr=lambda chunk: write(chunk, err, capture.stderr_sink if capture else None),
        )

    @staticmethod
    def _abandon_stream_spills(*spills) -> None:
        """Leave nothing behind when the run did not finish.

        A cancelled or crashed run has a part-file open and a partial stream in it.
        Landing that would put a path in no result at all and leave a fragment to
        age out of the retention budget; the honest move is to drop it.
        """
        for spill in spills:
            if spill is not None:
                spill.discard()

    # ── H540: a session on another machine ───────────────────────────────────

    async def _run_elsewhere(self, invocation, code: str, *, reset: bool, owner_yes: bool, sandbox=None) -> dict:  # noqa: ARG002 - there is none
        granted = False

        def authorize(_cell):
            nonlocal granted
            self._authorize_cell(invocation, revalidate=granted)
            granted = True

        authorize(code)
        machine = self._requests.machine(invocation.agent, record=f"execute_code:{invocation.agent}"[:128])
        held, _revision = self._execution_context(invocation, elsewhere=True)
        held = held or {}

        def still(_cell):
            self._authorize_cell(invocation, revalidate=True)
            if self._requests.machine(invocation.agent) != machine:
                raise ToolRPCValidationError("machine_changed")

        authorize.revalidate = still
        # An empty folder of the container, and nothing of this computer.
        context = {"mode": "strict", "env": {}, "machine": machine, "check_current": lambda: still(code)}
        left = [*(("the project folder",) if held.get("project_root") else ()), *(f"the variable {name}" for name in self._declared(held))]
        lease = self._lease(invocation, held)
        report = {"machine": machine.name, **self._credential_report(held, lease), **({"not_sent": left} if left else {})}
        try:
            if reset and not await self._kernels.reset(invocation) and self._unresolved(invocation):
                return {"ok": False, "reason": TEARDOWN_UNCONFIRMED, "session": True, **self._unresolved(invocation), **report}
            for again in (True, False):
                result = await self._leased_cell(
                    invocation, code, None, authorize, self._counting_broker(), lease,
                    execution_context=context, revision=machine.mark, revalidate=lambda: granted, owner_yes=owner_yes)
                if result.get("reason") != TEARDOWN_UNCONFIRMED:
                    break
                # Nobody knew whether the last session ended. Ask that machine once more; then this cell can go on.
                if not again or result.get("continuity") == TEARDOWN_UNCONFIRMED or not await self._kernels.reset(invocation):
                    return {**result, **self._unresolved(invocation), **report}
            return {**result, **report}
        finally:
            if lease is not None:
                lease.close()

    def _unresolved(self, invocation) -> dict:
        """What to say of a session elsewhere that may still run, or nothing when there is none."""
        from .remote_kernel import SILENCE
        from .session_kernels import KernelKey

        whose = KernelKey.from_invocation(invocation).as_dict()
        whose.pop("token")
        for row in self._kernels.status():
            if row.get("quarantined") and all(row.get(name) == value for name, value in whose.items()):
                where = row.get("machine")
                return {"detail": (f"{where} does not confirm that the last session there ended. It ends by itself {SILENCE} seconds after "
                                   "it last heard from Nerva. Call again once that machine answers.") if where else
                        "Docker on this computer does not confirm that the last session ended."}
        return {}

    # ── K2: the session path ─────────────────────────────────────────────────

    async def _session_cell(self, invocation, code: str, *, reset: bool, sandbox, owner_yes: bool | None = None) -> dict:
        """Run one cell in this session's kernel, re-earning the right to first.

        The invocation is this cell's own — bound moments ago from the live principal
        — and the broker is built from it, so the interpreter's age buys the cell
        nothing. ``authorize`` crosses the Action Kernel before a byte is written; a
        DENY (a halted kill-switch, an over-budget agent, a runaway loop) stops the
        cell here rather than at whatever it would have done next.
        """
        granted = False

        def authorize_cell(_cell):
            nonlocal granted
            self._authorize_cell(invocation, revalidate=granted)
            granted = True

        # One consuming grant per invocation; lock/startup checks only validate
        # that grant against live policy, using the kernel's existing contract.
        authorize_cell.revalidate = lambda _cell: self._authorize_cell(invocation, revalidate=True)

        try:
            # Resolve project files and environment values only after a GRANT.
            authorize_cell(code)
            execution_context, revision = self._execution_context(invocation)
        except ToolRPCValidationError as refusal:
            return {**_refusal(refusal), "session": True}
        except (ValueError, TypeError):
            return {"ok": False, "reason": "code_context_invalid", "session": True}

        def revalidate_context(_cell):
            self._revalidate_context(invocation, revision)

        authorize_cell.revalidate = revalidate_context
        if execution_context is not None:
            execution_context["check_current"] = lambda: revalidate_context(code)

        if reset:
            try:
                authorize_cell(code)
            except ToolRPCValidationError as refusal:
                return {**_refusal(refusal), "session": True}
            await self._kernels.reset(invocation)
        lease = self._lease(invocation, execution_context)
        report = self._credential_report(execution_context, lease)
        try:
            return {**await self._leased_cell(
                invocation, code, sandbox, authorize_cell, self._counting_broker(), lease,
                execution_context=execution_context, revision=revision,
                revalidate=lambda: granted, owner_yes=owner_yes), **report}
        finally:
            # A new cell gets new tokens: one kept in a variable is as dead as the cell.
            if lease is not None:
                lease.close()

    @staticmethod
    def _counting_broker():
        from .tool_rpc_runtime import ToolCallBroker

        capture = code_interruptions.current_capture()

        class CountingBroker(ToolCallBroker):
            async def call(self, tool, args):
                result = await super().call(tool, args)
                if capture is not None:
                    capture.tool_called()
                return result

        return CountingBroker

    async def _leased_cell(self, invocation, code: str, sandbox, authorize_cell, broker_type, lease, *,
                           execution_context, revision, revalidate, owner_yes=None) -> dict:
        """The cell itself, with the tokens it may have exchanged while it runs."""
        from .security.credential_boundary import child_source
        from .tool_rpc_stubs import tool_import_source

        prelude = tool_import_source(self._server.tools(), invocation.offered)
        tokens = child_source(lease)
        out_spill, err_spill, sinks = self._open_stream_spills()
        try:
            outcome = await self._kernels.run(
                invocation, code,
                authorize=authorize_cell,
                broker=broker_type(self._server, invocation, credentials=lease),
                sinks=sinks,
                prelude=f"{prelude}\n{tokens}" if tokens else prelude,
                **({"execution_context": execution_context, "context_id": revision}
                   if execution_context is not None or revision else {}),
                **({} if owner_yes is None else {"owner_yes": owner_yes}),
            )
        except BaseException:
            self._abandon_stream_spills(out_spill, err_spill)
            raise
        if outcome.fallback_safe and "machine" not in (execution_context or {}):
            self._abandon_stream_spills(out_spill, err_spill)
            from .session_kernels import KernelRefused
            try:
                result = await self._oneshot(invocation, code, sandbox, max_calls=max(0,
                    _int_setting(self._settings, MAX_TOOL_CALLS_SETTING, DEFAULT_MAX_TOOL_CALLS)),
                    execution_context=self._passed(execution_context), credentials=lease,
                    before_execute=lambda: self._authorize_fallback(invocation, revalidate=revalidate()))
            except (KernelRefused, ToolRPCValidationError) as refusal:
                return {"ok": False, "reason": refusal.reason, "session": False,
                        "state_lost": outcome.state_lost, "continuity": outcome.continuity}
            return {**result, "session": False, "fallback_reason": outcome.reason,
                    "state_lost": outcome.state_lost, "continuity": outcome.continuity}
        if outcome.reason:
            self._abandon_stream_spills(out_spill, err_spill)
            out_spill = err_spill = None
        limit, binding = _output_ceiling(sandbox)
        stdout = _cap(outcome.stdout, limit, "STDOUT", binding)
        stderr = _cap(outcome.stderr, limit, "STDERR", binding)
        return {
            **outcome.as_dict(),
            "stdout": stdout.text,
            "stderr": stderr.text,
            **_stream_fields("STDOUT", stdout, out_spill, page_bytes=limit,
                             readable=_READ_TOOL in invocation.offered),
            **_stream_fields("STDERR", stderr, err_spill, page_bytes=limit,
                             readable=_READ_TOOL in invocation.offered),
            "truncated": stdout.truncated or stderr.truncated,
            "output_limit": limit,
            "session": True,
            "offered_tools": sorted(invocation.offered),
            **_run_taint(stdout.text, stderr.text, read_untrusted=outcome.tainted),
        }

    def _authorize_fallback(self, invocation, *, revalidate=False):
        from .session_kernels import KernelRefused
        reason = self._kernels.dispatch_refusal(invocation)
        if reason:
            raise KernelRefused(reason)
        self._authorize_cell(invocation, revalidate=revalidate)
        reason = self._kernels.dispatch_refusal(invocation)
        if reason:
            raise KernelRefused(reason)

    def _authorize_cell(self, invocation, *, revalidate=False) -> None:
        """Cross the Action Kernel for this cell, or refuse it.

        A resident interpreter authorized once and then fed arbitrary later code is a
        kernel bypass with extra steps. No new action kind: a cell is a ``tool.rpc``
        effect, the same boundary the one-shot path already sits behind.

        "Ask the owner" lets it pass only where the owner was asked (:func:`_owner_asked`): in a
        session that a card started, or for the code of the approved card itself.
        """
        if self._authorizer is None:
            raise ToolRPCValidationError(SESSION_DENIED)
        from .kernel import Action, Verdict

        try:
            checker = (getattr(self._authorizer, "revalidate", self._authorizer)
                       if revalidate else self._authorizer)
            # In a context of its own: the kernel leaves its answer for the request that is queued next, and the
            # next one here is another action (the card of this code, or one that a tool in it files).
            decision = copy_context().run(checker, Action(
                kind="tool.rpc", agent=invocation.agent,
                title="Run one code cell in the session kernel",
                payload={"tool": TOOL, "target": TOOL, "session": invocation.session_id},
                origin=invocation.origin,
            ))
        except Exception:
            logger.warning("session cell authorization failed", exc_info=True)
            raise ToolRPCValidationError(SESSION_DENIED) from None
        verdict = getattr(decision, "verdict", None)
        if verdict is Verdict.GRANT or (verdict is Verdict.QUEUE and _OWNER_ASKED.get()):
            return
        if verdict is Verdict.QUEUE:
            raise _AskOwner(SESSION_DENIED, detail="Code needs the owner's approval, and there is no way to ask here. Nothing ran.")
        raise ToolRPCValidationError(SESSION_DENIED, detail=(
            f"The Action Kernel refused it: {getattr(decision, 'reason', '')}. Nothing ran." if verdict is Verdict.DENY else ""))


def _run_taint(stdout: str, stderr: str, *, read_untrusted: bool) -> dict:
    """``{"tainted": True}`` for a run whose output reaches the model as third-party
    text (H315 third review). The tool declares ``untrusted_output``, but the loop fences
    such a result only when it is ok, and a run that fails still carries what it printed:
    a script that fetched a page, printed it and exited 1 handed the page to a clean turn.
    A run that read an untrusted tool, or a kernel that held one, says so too, whatever
    it printed: the broker's own mark stays in this handler's task and never reaches the
    turn. The loop fences a result that says ``tainted`` and raises the turn's taint."""
    return {"tainted": True} if stdout or stderr or read_untrusted else {}


def register_code_tools(
    server,
    *,
    sandbox: Callable[[], object],
    settings: Callable[[str, object], object],
    agent_patterns: Callable[[str], Sequence[str] | None] | None = None,
    principal: Callable[[], object] | None = None,
    session_id: Callable[[], str] | None = None,
    kernels=None,
    authorizer: Callable[..., object] | None = None,
    result_store=None,
    shared_session: Callable[[], bool] | None = None,
    environment_registry=None,
    environment_source=None,
    project_redactor=None,
    credential_boundary=None,
    available: Callable[[], bool] | None = None,
    refusal_for: Callable[..., str | None] | None = None,
    requests=None,
) -> list[str]:
    """Register ``execute_code`` when the owner has switched it on, else nothing.
    ``available`` is its availability check (``register_tool``); ``refusal_for`` the live profile
    (``ToolProfileResolver.refusal_for``) a running script is held to (H672); ``requests`` the way
    to ask the owner, and to the machine the owner named (``code_requests.CodeRequests``).

    Returning ``[]`` and touching no registry is the default: the tool profile can
    only narrow what exists, so "off" has to mean "never registered", not "registered
    and refused".
    """
    try:
        enabled = settings(SETTING, False) is True
    except Exception:
        logger.warning("execute_code setting unreadable; leaving it off", exc_info=True)
        enabled = False
    if not enabled:
        return []
    tool = CodeExecutionTool(
        server, sandbox=sandbox, settings=settings, agent_patterns=agent_patterns,
        principal=principal, session_id=session_id, kernels=kernels,
        authorizer=authorizer, result_store=result_store, shared_session=shared_session,
        environment_registry=environment_registry, environment_source=environment_source,
        project_redactor=project_redactor, credential_boundary=credential_boundary,
        refusal_for=refusal_for, requests=requests,
    )
    sessions = tool.sessions_on()
    said = SESSION_DESCRIPTION if sessions else DESCRIPTION
    server.register_tool(
        TOOL,
        tool.execute,
        # The model is shown what it can actually do: `reset` and the persistence
        # promise appear only where a kernel is really behind the tool.
        description=said,
        input_schema=SESSION_SCHEMA if sessions else ONESHOT_SCHEMA,
        capability_id="tool:execute_code",
        preflight=tool.preflight,
        # Stdout is whatever the script printed, which is where a fetched page or a
        # search hit ends up. The fence follows the tool, so it is declared once here.
        untrusted_output=True,
        # H399 — a script can call other tools and a session kernel carries state from
        # cell to cell, so a cell runs alone, after everything the model asked first.
        parallel_safe=False,
        # H325 — ungated is a claim about the container, not about what a script can
        # reach: the ungated tools it is offered (memory, todo, the board, ...) write.
        risk="sensitive",
        rollback=ROLLBACK,
        available=available,
        schema_overrides=None if requests is None else lambda: {"description": said + requests.note()},
    )
    return [TOOL]


__all__ = [
    "AUTHORITY_UNAVAILABLE", "CODE_REQUIRED", "CODE_TOO_LONG", "CodeExecutionTool",
    "DISABLED", "INPUT_SCHEMA", "INVALID_ARGS",
    "MAX_CODE_CHARS", "MAX_OUTPUT_BYTES", "NOT_ISOLATED", "ROLLBACK", "SANDBOX_UNAVAILABLE",
    "RAW_CREDENTIAL", "SETTING", "TOOL", "register_code_tools",
]
