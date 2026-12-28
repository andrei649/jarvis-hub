"""Governed execution transport for named terminal targets (GAP-9 + local host).

`targets.py` shipped the whole policy plane — named targets, per-agent/
per-capability authorization, a tamper-evident audit chain — but nothing ever
executed through it: ``TargetRegistry`` had no production consumer and no
transport existed. This module is that transport, deliberately minimal:

- ``HARDLINE`` (``terminal_contract.py``) is screened FIRST — before authorize,
  before any policy or autonomy level, for every backend including docker. A
  hardline hit never reaches the audit chain as a policy decision: there is
  nothing to decide.
- ``authorize`` runs next, so the audit chain records every decision before
  any process can exist; DENY never spawns. APPROVAL_REQUIRED spawns only when
  the caller presents a durable accepted task (``approved_task_id``) that the
  injected ``approval_check`` confirms — the runner never decides approval
  itself.
- ``docker`` executes through the existing ``Sandbox`` engine with a hard
  ``active_backend() == "docker"`` re-check so a docker-target command can
  never silently land on the host. An opted-in machine or manual approval
  additionally crosses the ``terminal.exec`` contract and kernel GRANT.
  Unsupported cwd/timeout options are refused.
- ``local`` executes through ``LocalHostTransport`` only when
  ``JARVIS_TERMINAL_LOCAL_HOST`` is on AND the command parses to a plain argv
  (no shell operators) AND the ``terminal.exec`` contract admits it AND the
  Action Kernel (bound ``authorizer``, kernel flag on) GRANTs it. Any missing
  piece is a named refusal; with the flag off the refusal is byte-identical to
  the pre-transport behaviour.
- ``ssh`` executes through ``SshTransport`` on the same terms as ``local``:
  ``JARVIS_TERMINAL_SSH_HOST`` on, a plain argv, the ``terminal.exec``
  contract (against the roots the operator declared for that remote host) and
  an Action Kernel GRANT. It adds no dependency — OpenSSH is the client — and
  no credential store: the key is a file path the operator names, never a
  secret this process reads.

The runner performs no gating of its own beyond target policy + contract +
kernel: reach it through the gated ``terminal_run`` ToolRPC tool, which carries
the allowlist, ask-tier approval queue, and trusted-execution rail. Its injected
request check verifies the exact task, actor and live policy again after an
awaited kernel decision, immediately before handing off to the transport.
"""

from __future__ import annotations

import os
import secrets
import shlex
import uuid
from collections.abc import Callable
from contextlib import nullcontext
from functools import partial
from typing import Any

from agents.core.env_config import env_flag

from .target_limits import TargetLimits, unsupported
from .targets import ALLOW, APPROVAL_REQUIRED, TargetDecision, TargetRegistry, TerminalTarget
from .terminal_contract import (
    TERMINAL_EXEC_CONTRACT,
    TERMINAL_EXEC_KIND,
    argv_fingerprint,
    hardline_match,
    terminal_exec_payload,
)

_MAX_COMMAND_CHARS = 4000
_MAX_OUTPUT_CHARS = 16_000
_SHELL_PUNCTUATION = frozenset("();<>|&")
LOCAL_HOST_FLAG = "JARVIS_TERMINAL_LOCAL_HOST"
SSH_HOST_FLAG = "JARVIS_TERMINAL_SSH_HOST"


def parse_argv(command: str, *, windows: bool | None = None) -> tuple[list[str] | None, str | None]:
    """Split a command string into an argv; refuse anything that needs a shell.

    Returns ``(argv, None)`` or ``(None, reason)``. Unquoted shell operators
    (``|``, ``;``, ``&&``, ``>``, ``<`` …) become standalone punctuation tokens
    under ``punctuation_chars`` and are refused as ``shell_syntax_unsupported``:
    the local transport never runs a shell, so honouring them is impossible and
    silently passing them as literal arguments would be misleading. Quoted
    operators inside an argument stay literal and pass. On Windows a backslash
    is a path separator, not an escape, so it is preserved literally.
    """
    if windows is None:
        windows = os.name == "nt"
    if windows:
        command = command.replace("\\", "\\\\")
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError:
        return None, "command_unparseable"
    if not tokens:
        return None, "empty_command"
    for token in tokens:
        if all(char in _SHELL_PUNCTUATION for char in token):
            return None, "shell_syntax_unsupported"
        if "`" in token or "$(" in token:
            return None, "shell_syntax_unsupported"
    return tokens, None


class GovernedTargetRunner:
    """Authorize against the target policy plane, then execute — docker or local host."""

    def __init__(
        self,
        registry: TargetRegistry,
        sandbox,
        *,
        local_transport=None,
        ssh_transport=None,
        authorizer: Callable[..., Any] | None = None,
        approval_check: Callable[[int], bool] | None = None,
        request_check: Callable[[int | None, dict], bool] | None = None,
        smart_approval_check: Callable[[int], bool] | None = None,
        owner_approval_check: Callable[[int], bool] | None = None,
        owner_kernel_check: Callable[..., Any] | None = None,
        consent_approval_check: Callable[[int], bool] | None = None,
        consent_kernel_check: Callable[..., Any] | None = None,
        legacy_kernel_check: Callable[..., Any] | None = None,
        checkpoint_origin_lookup: Callable[[int], tuple[str, str | None] | None] | None = None,
        holds_key: Callable[[str], bool] | None = None,
        processes: Any = None,
        password: Callable[[], str | None] | None = None,
    ) -> None:
        if not isinstance(registry, TargetRegistry):
            raise ValueError("registry must be a TargetRegistry")
        if local_transport is not None and not callable(getattr(local_transport, "run", None)):
            raise TypeError("local_transport must expose an async run(argv, ...)")
        if ssh_transport is not None and not callable(getattr(ssh_transport, "run", None)):
            raise TypeError("ssh_transport must expose an async run(argv, ...)")
        if authorizer is not None and not callable(authorizer):
            raise TypeError("authorizer must be callable")
        if approval_check is not None and not callable(approval_check):
            raise TypeError("approval_check must be callable")
        if request_check is not None and not callable(request_check):
            raise TypeError("request_check must be callable")
        if smart_approval_check is not None and not callable(smart_approval_check):
            raise TypeError("smart_approval_check must be callable")
        if owner_approval_check is not None and not callable(owner_approval_check):
            raise TypeError("owner_approval_check must be callable")
        if owner_kernel_check is not None and not callable(owner_kernel_check):
            raise TypeError("owner_kernel_check must be callable")
        if consent_approval_check is not None and not callable(consent_approval_check):
            raise TypeError("consent_approval_check must be callable")
        if consent_kernel_check is not None and not callable(consent_kernel_check):
            raise TypeError("consent_kernel_check must be callable")
        if legacy_kernel_check is not None and not callable(legacy_kernel_check):
            raise TypeError("legacy_kernel_check must be callable")
        if checkpoint_origin_lookup is not None and not callable(checkpoint_origin_lookup):
            raise TypeError("checkpoint_origin_lookup must be callable")
        self._registry = registry
        self._sandbox = sandbox
        self._local_transport = local_transport
        self._ssh_transport = ssh_transport
        self._authorizer = authorizer
        self._approval_check = approval_check
        self._request_check = request_check
        self._smart_approval_check = smart_approval_check
        self._owner_approval_check = owner_approval_check
        self._owner_kernel_check = owner_kernel_check
        self._consent_approval_check = consent_approval_check
        self._consent_kernel_check = consent_kernel_check
        self._legacy_kernel_check = legacy_kernel_check
        self._checkpoint_origin_lookup = checkpoint_origin_lookup
        self._holds_key = holds_key
        self._processes = processes
        #: H226: the `sudo` password the owner typed for this very command, asked for as it starts.
        self._password = password
        self._target: TerminalTarget | None = None      # as it was when this command came

    async def run(
        self,
        *,
        target: str,
        agent: str,
        command: str,
        capability: str = "terminal.exec",
        correlation_id: str | None = None,
        approved_task_id: int | None = None,
        cwd: str | None = None,
        timeout: int | None = None,
        background_minutes: int | None = None,
        ready_port: int | None = None,
        ready_path: str | None = None,
        background_output_mb: int | None = None,
    ) -> dict:
        target_label = str(target)[:64]
        if not isinstance(command, str) or not command.strip():
            return {"ok": False, "reason": "empty_command", "target": target_label}
        if len(command) > _MAX_COMMAND_CHARS:
            return {"ok": False, "reason": "command_too_long", "target": target_label}

        # Hardline first: a catastrophic command is refused before any policy,
        # autonomy level or approval can be consulted — and before the audit
        # chain records a decision, because there is none to record.
        hardline = hardline_match(command)
        if hardline is not None:
            return {
                "ok": False,
                "reason": f"hardline_denied:{hardline}",
                "target": target_label,
            }

        # H493: a command that spells out a key the hub holds would hand it to the child, on
        # any target. Refused before policy and approval: an approved card does not change it.
        if self._holds_key is not None and self._holds_key(f"{command}\n{cwd or ''}"):
            return {"ok": False, "reason": "raw_credential_refused", "target": target_label}

        request = {"target": target, "command": command}
        if cwd is not None:
            request["cwd"] = cwd
        if timeout is not None:
            request["timeout"] = timeout
        in_background = {key: value for key, value in (("background_minutes", background_minutes), ("ready_port", ready_port),
                                                       ("ready_path", ready_path), ("background_output_mb", background_output_mb))
                         if value is not None}
        request.update(in_background)
        if not self._request_current(approved_task_id, request):
            return {"ok": False, "reason": "terminal_request_changed", "target": target_label}

        # Policy next: the audit chain records the decision before any
        # process exists, and a refusal never spawns one.
        try:
            decision = self._registry.authorize(
                target, agent, capability, correlation_id=correlation_id
            )
        except ValueError as exc:
            return {"ok": False, "reason": f"invalid_request:{exc}"[:200], "target": ""}
        base = {
            "target": decision.target,
            "backend": decision.backend,
            "outcome": decision.outcome,
        }
        permitted = decision.outcome in {APPROVAL_REQUIRED, ALLOW}
        if in_background and permitted and (decision.backend not in ("local", "ssh") or background_minutes is None or timeout is not None
                              or (decision.backend == "ssh" and ready_port is not None)
                              or (ready_path is not None and ready_port is None) or self._processes is None):
            return {"ok": False, "reason": "background_unsupported", **base}
        owner_marked = self._is_owner_approval(approved_task_id)
        consent_marked = self._is_consent_approval(approved_task_id)
        smart_marked = self._is_smart_approval(approved_task_id)
        legacy_manual = (type(approved_task_id) is int and approved_task_id > 0
                         and not (smart_marked or owner_marked or consent_marked)
                         and (decision.backend == "docker"
                              or (decision.backend in {"local", "ssh"}
                                  and self._request_check is not None
                                  and self._legacy_kernel_check is not None)))
        if not permitted:
            return {"ok": False, "reason": decision.reason, **base}
        # H280: the limits in force now hold for all of this command. A change while it is on its way ends it
        # (:meth:`_policy_current`); one that this target cannot hold is no reason to run without it.
        self._target = self._registry.snapshot(decision.target)
        if self._target is None:
            return {"ok": False, "reason": "target_missing", **base}
        limits = self._target.limits
        if (cannot := unsupported(self._target.backend, limits)):
            return {"ok": False, "reason": "limit_unsupported", "detail": f"{cannot} Nothing ran.", **base}
        if owner_marked and consent_marked:
            return {"ok": False, "reason": "mixed_approval_authority", **base}
        if (owner_marked or consent_marked) and self._request_check is None:
            return {"ok": False, "reason": "owner_request_check_unbound" if owner_marked
                    else "consent_request_check_unbound", **base}
        if legacy_manual and self._request_check is None:
            return {"ok": False, "reason": "terminal_request_check_unbound", **base}
        if decision.outcome == APPROVAL_REQUIRED or owner_marked or consent_marked or legacy_manual:
            durable = self._durable_approval(approved_task_id)
            if durable is not None:
                return {"ok": False, "reason": durable, **base}

        if decision.backend == "docker":
            if owner_marked or consent_marked:
                from agents.core.sandbox import Sandbox

                if type(self._sandbox) is not Sandbox:
                    return {"ok": False, "reason": "consent_transport_unsupported" if consent_marked
                            else "owner_transport_unsupported", **base}
            # Never let a docker-target command silently degrade onto the
            # host: the sandbox engine's active backend must actually be
            # docker at execution time.
            active = self._sandbox.active_backend()
            if active != "docker":
                return {
                    "ok": False,
                    "reason": f"docker_backend_unavailable:{active}",
                    **base,
                }
            own_timeout = getattr(self._sandbox, "timeout", None)
            seconds = own_timeout if limits.timeout_s is None else limits.seconds(timeout)
            if smart_marked or owner_marked or consent_marked or legacy_manual:
                # Sandbox executes sh -c in /workspace with its configured
                # timeout. Do not approve options this transport cannot honor.
                if (cwd is not None and cwd != "/workspace") or (
                    timeout is not None and limits.timeout_s is None and timeout != own_timeout
                ):
                    return {"ok": False, "reason": "docker_runtime_options_unsupported", **base}
                legacy_runtime_names = ('timeout', 'docker_image', 'max_memory_mb',
                                        'work_dir', 'allow_subprocess')
                legacy_runtime = (tuple(getattr(self._sandbox, name, None)
                                        for name in legacy_runtime_names)
                                  if legacy_manual else None)
                payload = terminal_exec_payload(
                    target=base["target"], backend="docker", argv=["sh", "-c", command],
                    cwd="/workspace", roots=["/workspace"], timeout=seconds,
                    approved_task_id=approved_task_id, max_timeout=600, limits=limits.shown(),
                )
                verdict = TERMINAL_EXEC_CONTRACT.evaluate(payload)
                if not verdict.admissible:
                    return {"ok": False, "reason": f"contract_denied:{verdict.reason}", **base}
                owner_kernel_rechecks: list[Callable[[], bool]] = []
                consent_kernel_rechecks: list[Callable[[], bool]] = []
                legacy_kernel_rechecks: list[Callable[[], bool]] = []
                kernel_refusal = await self._kernel_grant(
                    decision.agent, payload, request=request,
                    owner_rechecks=owner_kernel_rechecks if owner_marked else None,
                    consent_rechecks=consent_kernel_rechecks if consent_marked else None,
                    legacy_rechecks=legacy_kernel_rechecks if legacy_manual else None,
                )
                if kernel_refusal is not None:
                    return {"ok": False, **kernel_refusal, **base}
                if not self._kernel_live():
                    return {"ok": False, "reason": "action_kernel_disabled", **base}
                if getattr(self._sandbox, 'timeout', None) != own_timeout:
                    return {"ok": False, "reason": "docker_runtime_changed", **base}
                if (legacy_manual and tuple(getattr(self._sandbox, name, None)
                                            for name in legacy_runtime_names) != legacy_runtime):
                    return {"ok": False, "reason": "docker_runtime_changed", **base}
            if not self._request_current(approved_task_id, request):
                return {"ok": False, "reason": "terminal_request_changed", **base}
            active = self._sandbox.active_backend()
            if active != "docker":
                return {"ok": False, "reason": f"docker_backend_unavailable:{active}", **base}
            if consent_marked:
                from .consent_dispatch import ConsentDispatchScope, bind_consent_dispatch

                expected_runtime = (self._sandbox.timeout, self._sandbox.docker_image,
                                    self._sandbox.max_memory_mb, str(self._sandbox.work_dir),
                                    self._sandbox.allow_subprocess)

                def current():
                    return (self._consent_current(approved_task_id, request)
                            and self._policy_current(decision)
                            and len(consent_kernel_rechecks) == 1
                            and consent_kernel_rechecks[0]()
                            and self._kernel_live() and self._sandbox.active_backend() == "docker"
                            and (self._sandbox.timeout, self._sandbox.docker_image,
                                 self._sandbox.max_memory_mb, str(self._sandbox.work_dir),
                                 self._sandbox.allow_subprocess) == expected_runtime)

                scope = ConsentDispatchScope(
                    approved_task_id, "docker", base["target"], ("sh", "-c", command),
                    "/workspace", seconds, self._sandbox, dict(request), current,
                )
                context = bind_consent_dispatch(scope)
            elif owner_marked:
                from .owner_once_dispatch import OwnerOnceDispatchScope, bind_owner_once_dispatch

                expected_runtime = (self._sandbox.timeout, self._sandbox.docker_image,
                                    self._sandbox.max_memory_mb, str(self._sandbox.work_dir),
                                    self._sandbox.allow_subprocess)

                def current():
                    return (self._owner_current(approved_task_id, request)
                            and self._policy_current(decision)
                            and len(owner_kernel_rechecks) == 1
                            and owner_kernel_rechecks[0]()
                            and self._kernel_live() and self._sandbox.active_backend() == "docker"
                            and (self._sandbox.timeout, self._sandbox.docker_image,
                                 self._sandbox.max_memory_mb, str(self._sandbox.work_dir),
                                 self._sandbox.allow_subprocess) == expected_runtime)

                scope = OwnerOnceDispatchScope(
                    approved_task_id, "docker", base["target"], ("sh", "-c", command),
                    "/workspace", seconds, self._sandbox, dict(request), current,
                )
                context = bind_owner_once_dispatch(scope)
            elif legacy_manual:
                from .legacy_terminal_dispatch import (
                    LegacyTerminalDispatchScope,
                    bind_legacy_terminal_dispatch,
                )

                def current():
                    return (self._manual_current(approved_task_id, request)
                            and self._policy_current(decision)
                            and len(legacy_kernel_rechecks) == 1
                            and legacy_kernel_rechecks[0]()
                            and self._kernel_live() and self._sandbox.active_backend() == 'docker'
                            and tuple(getattr(self._sandbox, name, None)
                                      for name in legacy_runtime_names) == legacy_runtime)

                if not current():
                    return {"ok": False, "reason": "legacy_terminal_dispatch_unavailable", **base}
                scope = LegacyTerminalDispatchScope(
                    approved_task_id, 'docker', base['target'], ('sh', '-c', command),
                    '/workspace', seconds, self._sandbox, dict(request), current,
                )
                context = bind_legacy_terminal_dispatch(scope)
            else:
                context = nullcontext()
            with context:
                return {**await self._in_a_container(base["target"], command, limits, seconds), **base}
        if decision.backend == "local":
            if not env_flag(LOCAL_HOST_FLAG):
                return {"ok": False, "reason": "local_transport_not_implemented", **base}
            return await self._run_local(
                base,
                agent=decision.agent,
                command=command,
                approved_task_id=approved_task_id,
                cwd=cwd,
                timeout=timeout,
                request=request,
                owner_marked=owner_marked,
                consent_marked=consent_marked,
                legacy_manual=legacy_manual,
                expected_decision=decision,
                **in_background,
            )
        if decision.backend == "ssh":
            if not env_flag(SSH_HOST_FLAG):
                return {"ok": False, "reason": "ssh_transport_not_implemented", **base}
            return await self._run_ssh(
                base,
                agent=decision.agent,
                command=command,
                approved_task_id=approved_task_id,
                cwd=cwd,
                timeout=timeout,
                request=request,
                owner_marked=owner_marked,
                consent_marked=consent_marked,
                legacy_manual=legacy_manual,
                expected_decision=decision,
                background_minutes=background_minutes,
                background_output_mb=background_output_mb,
            )
        return {"ok": False, "reason": "backend_unknown", **base}

    async def _in_a_container(self, target: str, command: str, limits: TargetLimits, seconds: int) -> dict:
        """What the container answered: the one of this command, or the one that stays (H280)."""
        if limits.session:
            from .docker_session import of

            sessions = of(self._processes)
            if sessions is None:
                return {"ok": False, "reason": "session_unavailable", "detail": "This hub keeps no containers. Nothing ran."}
            result = await sessions.run(self._sandbox, target=target, command=command, limits=limits, seconds=seconds)
            return {**result, **{key: result[key][:_MAX_OUTPUT_CHARS] for key in ("stdout", "stderr") if key in result}}
        own = limits.shown()
        result = await (self._sandbox.execute_shell(command, limits=limits, seconds=seconds) if own else
                        self._sandbox.execute_shell(command))
        ended = {} if not own else (
            {"reason": "timeout", "timeout": seconds} if result.timed_out else
            {"reason": "killed", "detail": "It was killed, most likely because it used all the memory of its container."}
            if result.exit_code == 137 else {})
        return {
            "ok": result.exit_code == 0,
            "exit_code": result.exit_code,
            "stdout": result.stdout[:_MAX_OUTPUT_CHARS],
            "stderr": result.stderr[:_MAX_OUTPUT_CHARS],
            "duration": result.duration,
            **ended,
        }

    def _request_current(self, task_id: int | None, request: dict) -> bool:
        if self._request_check is None:
            return True
        try:
            return self._request_check(task_id, dict(request)) is True
        except Exception:
            return False

    def _is_smart_approval(self, task_id: int | None) -> bool:
        if self._smart_approval_check is None or task_id is None:
            return False
        try:
            return self._smart_approval_check(task_id) is True
        except Exception:
            # A broken classifier cannot downgrade an operation to the
            # legacy Docker path; require the stricter contract/kernel path.
            return True

    def _is_owner_approval(self, task_id: int | None) -> bool:
        if self._owner_approval_check is None or type(task_id) is not int or task_id <= 0:
            return False
        try:
            return self._owner_approval_check(task_id) is True
        except Exception:
            # Unknown owner marker is never permission to use legacy Docker.
            return True

    def _is_consent_approval(self, task_id: int | None) -> bool:
        from agents.core.autonomy.consent_execution import consent_scope_present

        if consent_scope_present():
            return True
        if self._consent_approval_check is None or type(task_id) is not int or task_id <= 0:
            return False
        try:
            return self._consent_approval_check(task_id) is True
        except Exception:
            # A failed marker lookup must not reach the ordinary Docker lane.
            return True

    def _consent_current(self, task_id: int, request: dict) -> bool:
        from agents.core.autonomy.consent_execution import consent_current

        if (not self._is_consent_approval(task_id) or self._is_owner_approval(task_id)
                or self._approval_check is None
                or not self._request_current(task_id, request)
                or not consent_current(task_id)):
            return False
        try:
            return self._approval_check(task_id) is True
        except Exception:
            return False

    def _owner_current(self, task_id: int, request: dict) -> bool:
        if (not self._is_owner_approval(task_id) or self._approval_check is None
                or not self._request_current(task_id, request)):
            return False
        try:
            return self._approval_check(task_id) is True
        except Exception:
            return False

    def _manual_current(self, task_id: int, request: dict) -> bool:
        if (type(task_id) is not int or task_id <= 0 or self._request_check is None
                or self._is_smart_approval(task_id) or self._is_owner_approval(task_id)
                or self._is_consent_approval(task_id)
                or not self._request_current(task_id, request)):
            return False
        return self._durable_approval(task_id) is None

    def _policy_current(self, expected: TargetDecision) -> bool:
        """Audit and recheck the exact target decision at physical dispatch."""
        try:
            current = self._registry.authorize(
                expected.target, expected.agent, expected.capability,
                correlation_id=expected.correlation_id,
            )
        except Exception:
            return False
        return (current == expected and current.outcome in {ALLOW, APPROVAL_REQUIRED}
                and self._registry.snapshot(expected.target) == self._target)

    @staticmethod
    def _kernel_live() -> bool:
        from agents.core.kernel import kernel_enabled

        return kernel_enabled()

    def _durable_approval(self, approved_task_id: int | None) -> str | None:
        """Return a refusal reason unless a durable accepted task is confirmed."""
        if approved_task_id is None:
            return "target_policy_requires_approval"
        if isinstance(approved_task_id, bool) or not isinstance(approved_task_id, int) \
                or approved_task_id <= 0:
            return "target_policy_requires_approval"
        if self._approval_check is None:
            return "approval_check_unbound"
        try:
            confirmed = self._approval_check(approved_task_id) is True
        except Exception:
            confirmed = False
        return None if confirmed else "approval_not_durable"

    async def _run_local(
        self,
        base: dict,
        *,
        agent: str,
        command: str,
        approved_task_id: int | None,
        cwd: str | None,
        timeout: int | None,
        request: dict,
        owner_marked: bool = False,
        consent_marked: bool = False,
        legacy_manual: bool = False,
        expected_decision: TargetDecision | None = None,
        background_minutes: int | None = None,
        ready_port: int | None = None,
        ready_path: str | None = None,
        background_output_mb: int | None = None,
    ) -> dict:
        argv, refusal = parse_argv(command)
        if refusal is not None:
            return {"ok": False, "reason": refusal, **base}
        transport = self._local_transport
        if transport is None:
            from .local_transport import LocalHostTransport

            try:
                transport = LocalHostTransport.from_env()
            except (ValueError, OSError):
                return {"ok": False, "reason": "local_transport_unavailable", **base}
            self._local_transport = transport
        if owner_marked or consent_marked or legacy_manual:
            from .local_transport import LocalHostTransport

            if type(transport) is not LocalHostTransport:
                reason = ("consent_transport_unsupported" if consent_marked else
                          "owner_transport_unsupported" if owner_marked else
                          "legacy_transport_unsupported")
                return {"ok": False, "reason": reason, **base}

        limits = self._target.limits
        bounded = transport.bound_timeout(timeout)
        if bounded is None:
            return {"ok": False, "reason": "invalid_timeout", **base}
        bounded = limits.seconds(bounded)
        background_minutes = limits.minutes(background_minutes)
        workdir = transport.resolve_cwd(cwd)
        if workdir is None:
            return {"ok": False, "reason": "cwd_outside_roots", **base}
        if legacy_manual:
            try:
                root_stat = os.stat(workdir, follow_symlinks=False)
                root_identity = (root_stat.st_dev, root_stat.st_ino)
            except OSError:
                return {"ok": False, "reason": "cwd_missing", **base}

        payload = terminal_exec_payload(
            target=base["target"],
            backend="local",
            argv=argv,
            cwd=str(workdir),
            roots=transport.roots,
            timeout=bounded,
            approved_task_id=approved_task_id,
            max_timeout=transport.max_timeout,
            background_minutes=background_minutes,
            background_output_mb=background_output_mb,
            limits=limits.shown(),
        )
        verdict = TERMINAL_EXEC_CONTRACT.evaluate(payload)
        if not verdict.admissible:
            return {"ok": False, "reason": f"contract_denied:{verdict.reason}", **base}

        owner_kernel_rechecks: list[Callable[[], bool]] = []
        consent_kernel_rechecks: list[Callable[[], bool]] = []
        legacy_kernel_rechecks: list[Callable[[], bool]] = []
        kernel_refusal = await self._kernel_grant(
            agent, payload, request=request,
            owner_rechecks=owner_kernel_rechecks if owner_marked else None,
            consent_rechecks=consent_kernel_rechecks if consent_marked else None,
            legacy_rechecks=legacy_kernel_rechecks if legacy_manual else None,
        )
        if kernel_refusal is not None:
            return {"ok": False, **kernel_refusal, **base}
        background = None
        if background_minutes is not None:
            from .processes import ProcessRefused, port_taken

            try:
                self._processes.room(ready_port)
            except ProcessRefused as refused:
                return {"ok": False, "reason": refused.reason, "detail": str(refused), **base}
            if ready_port is not None and await port_taken(ready_port):
                return {"ok": False, "reason": "port_in_use",
                        "detail": f"Something answers on port {ready_port} already, so this program could not. Nothing ran.", **base}
            keep = partial(self._processes.adopt, command=command, target=base["target"], minutes=background_minutes,
                           task_id=approved_task_id, agent=agent, ready_port=ready_port, ready_path=ready_path,
                           output_mb=background_output_mb)

            async def background(proc, **more):
                record = await keep(proc, **more)
                return {"process_id": record["id"], **{key: record[key] for key in ("status", "pid", "ends_at", "said")}}
        if not self._kernel_live() or not env_flag(LOCAL_HOST_FLAG):
            return {"ok": False, "reason": "terminal_transport_revoked", **base}

        if not self._request_current(approved_task_id, request):
            return {"ok": False, "reason": "terminal_request_changed", **base}

        if consent_marked:
            from .consent_dispatch import ConsentDispatchScope, bind_consent_dispatch

            expected_roots = transport.roots

            def current():
                return (self._consent_current(approved_task_id, request)
                        and expected_decision is not None
                        and self._policy_current(expected_decision)
                        and len(consent_kernel_rechecks) == 1
                        and consent_kernel_rechecks[0]()
                        and self._kernel_live() and env_flag(LOCAL_HOST_FLAG)
                        and transport.roots == expected_roots
                        and transport.resolve_cwd(cwd) == workdir)

            scope = ConsentDispatchScope(
                approved_task_id, "local", base["target"], tuple(argv), str(workdir),
                bounded, transport, dict(request), current,
            )
            context = bind_consent_dispatch(scope)
            checkpoint_current = current
        elif owner_marked:
            from .owner_once_dispatch import OwnerOnceDispatchScope, bind_owner_once_dispatch

            expected_roots = transport.roots

            def current():
                return (self._owner_current(approved_task_id, request)
                        and expected_decision is not None
                        and self._policy_current(expected_decision)
                        and len(owner_kernel_rechecks) == 1
                        and owner_kernel_rechecks[0]()
                        and self._kernel_live() and env_flag(LOCAL_HOST_FLAG)
                        and transport.roots == expected_roots
                        and transport.resolve_cwd(cwd) == workdir)

            scope = OwnerOnceDispatchScope(
                approved_task_id, "local", base["target"], tuple(argv), str(workdir),
                bounded, transport, dict(request), current,
            )
            context = bind_owner_once_dispatch(scope)
            checkpoint_current = current
        elif legacy_manual:
            from .legacy_terminal_dispatch import (
                LegacyTerminalDispatchScope,
                bind_legacy_terminal_dispatch,
            )

            expected_roots = transport.roots
            expected_transport = (transport.default_timeout, transport.max_timeout,
                                  transport.max_output, transport._spawn,
                                  transport._env_source)

            def current():
                try:
                    info = os.stat(workdir, follow_symlinks=False)
                    same_root = (info.st_dev, info.st_ino) == root_identity
                except OSError:
                    same_root = False
                return (self._manual_current(approved_task_id, request)
                        and expected_decision is not None
                        and self._policy_current(expected_decision)
                        and len(legacy_kernel_rechecks) == 1
                        and legacy_kernel_rechecks[0]()
                        and self._kernel_live() and env_flag(LOCAL_HOST_FLAG)
                        and transport.roots == expected_roots
                        and (transport.default_timeout, transport.max_timeout,
                             transport.max_output, transport._spawn,
                             transport._env_source) == expected_transport
                        and transport.resolve_cwd(cwd) == workdir and same_root)

            if not current():
                return {"ok": False, "reason": "legacy_terminal_dispatch_unavailable", **base}
            scope = LegacyTerminalDispatchScope(
                approved_task_id, "local", base["target"], tuple(argv), str(workdir),
                bounded, transport, dict(request), current,
            )
            context = bind_legacy_terminal_dispatch(scope)
            checkpoint_current = current
        else:
            context = nullcontext()
            expected_roots = transport.roots

            def checkpoint_current():
                return (self._request_current(approved_task_id, request)
                        and (approved_task_id is None
                             or self._manual_current(approved_task_id, request))
                        and expected_decision is not None
                        and self._policy_current(expected_decision)
                        and self._kernel_live() and env_flag(LOCAL_HOST_FLAG)
                        and transport.roots == expected_roots
                        and transport.resolve_cwd(cwd) == workdir)

        checkpoint_intent = None
        from .local_transport import LocalHostTransport, TerminalCheckpointIntent, destructive_argv

        if (env_flag("JARVIS_TERMINAL_CHECKPOINTS") and destructive_argv(argv)
                and type(transport) is LocalHostTransport):
            if background is not None:       # what it changed could only be compared once it ended
                return {"ok": False, "reason": "background_unsupported", **base}
            from agents.core.file_checkpoint_history import HISTORY_SUPPORTED, FileCheckpointHistory
            from agents.core.file_tools import FileScope, SnapshotStore

            if not HISTORY_SUPPORTED:
                return {"ok": False, "reason": "terminal_checkpoint_unsupported", **base}
            history = FileCheckpointHistory(SnapshotStore(), FileScope([workdir]))
            source_kind, source_key, checkpoint_current = self._checkpoint_source(
                approved_task_id, checkpoint_current)
            checkpoint_intent = TerminalCheckpointIntent(
                history, tuple(argv), str(workdir), bounded, checkpoint_current,
                source_kind, source_key, base["target"],
            )
        held = {"limits": limits} if limits.watched else {}
        password = (self._password() if callable(self._password) and background is None
                    and type(transport) is LocalHostTransport else None)
        from .sudo_password import answering

        with context, answering(argv, password) as asking:
            if password is not None:
                held["asking"] = asking
            if checkpoint_intent is not None:
                result = await transport.run(argv, cwd=str(workdir), timeout=bounded,
                                             checkpoint_intent=checkpoint_intent, **held)
            elif background is not None:
                try:
                    result = await transport.run(argv, cwd=str(workdir), timeout=bounded, background=background, **held)
                except ProcessRefused as refused:
                    result = {"ok": False, "reason": refused.reason, "detail": str(refused)}
            else:
                result = await transport.run(argv, cwd=str(workdir), timeout=bounded, **held)
        return {**result, **base, "approved_task_id": approved_task_id}

    def _checkpoint_source(self, approved_task_id: int | None, current: Callable[[], bool],
                           ) -> tuple[str, str, Callable[[], bool]]:
        """The turn or task a command's checkpoint belongs to, and *current* with that still holding."""
        still_current = current
        source_kind, source_key = "terminal_invocation", secrets.token_hex(16)
        if approved_task_id is not None and self._checkpoint_origin_lookup is not None:
            try:
                observed = self._checkpoint_origin_lookup(approved_task_id)
            except Exception:
                observed = None
            if (isinstance(observed, tuple) and len(observed) == 2
                    and isinstance(observed[0], str)
                    and 1 <= len(observed[0]) <= 128
                    and observed[0] == observed[0].strip()
                    and not any(ord(char) < 32 or ord(char) == 127
                                for char in observed[0])):
                try:
                    birth = observed[0]
                    turn = None
                    if observed[1] is not None:
                        if not isinstance(observed[1], str):
                            raise ValueError("origin turn is not a string")
                        parsed = uuid.UUID(observed[1])
                        if parsed.version != 4 or str(parsed) != observed[1]:
                            raise ValueError("origin turn is not a canonical UUID v4")
                        turn = observed[1]
                except (ValueError, TypeError):
                    pass
                else:
                    source_kind = "terminal_turn" if turn else "terminal_task"
                    source_key = turn or f"{approved_task_id}:{birth}"

                    def still_current():
                        try:
                            return (current() and
                                    self._checkpoint_origin_lookup(approved_task_id)
                                    == observed)
                        except Exception:
                            return False

        return source_kind, source_key, still_current

    async def _run_ssh(
        self,
        base: dict,
        *,
        agent: str,
        command: str,
        approved_task_id: int | None,
        cwd: str | None,
        timeout: int | None,
        request: dict,
        owner_marked: bool = False,
        consent_marked: bool = False,
        legacy_manual: bool = False,
        expected_decision: TargetDecision | None = None,
        background_minutes: int | None = None,
        background_output_mb: int | None = None,
    ) -> dict:
        """Same gate order as the local host; only the wire at the end differs."""
        argv, refusal = parse_argv(command)
        if refusal is not None:
            return {"ok": False, "reason": refusal, **base}
        transport = self._ssh_transport
        if transport is None:
            from .ssh_transport import SshTransport

            try:
                transport = SshTransport.from_env()
            except (ValueError, OSError):
                return {"ok": False, "reason": "ssh_transport_unavailable", **base}
            self._ssh_transport = transport
        if owner_marked or consent_marked or legacy_manual:
            from .ssh_transport import SshTransport

            if type(transport) is not SshTransport:
                reason = ("consent_transport_unsupported" if consent_marked else
                          "owner_transport_unsupported" if owner_marked else
                          "legacy_transport_unsupported")
                return {"ok": False, "reason": reason, **base}

        host = transport.host_for(base["target"])
        if host is None:
            return {"ok": False, "reason": "ssh_target_not_declared", **base}
        limits = self._target.limits
        bounded = transport.bound_timeout(timeout)
        if bounded is None:
            return {"ok": False, "reason": "invalid_timeout", **base}
        bounded = limits.seconds(bounded)
        background_minutes = limits.minutes(background_minutes)
        workdir = transport.resolve_cwd(host.target, cwd)
        if workdir is None:
            return {"ok": False, "reason": "cwd_outside_roots", **base}

        payload = terminal_exec_payload(
            target=base["target"],
            backend="ssh",
            argv=argv,
            cwd=workdir,
            roots=host.roots,
            timeout=bounded,
            approved_task_id=approved_task_id,
            max_timeout=transport.max_timeout,
            background_minutes=background_minutes,
            background_output_mb=background_output_mb,
            limits=limits.shown(),
        )
        verdict = TERMINAL_EXEC_CONTRACT.evaluate(payload)
        if not verdict.admissible:
            return {"ok": False, "reason": f"contract_denied:{verdict.reason}", **base}

        owner_kernel_rechecks: list[Callable[[], bool]] = []
        consent_kernel_rechecks: list[Callable[[], bool]] = []
        legacy_kernel_rechecks: list[Callable[[], bool]] = []
        kernel_refusal = await self._kernel_grant(
            agent, payload, request=request,
            owner_rechecks=owner_kernel_rechecks if owner_marked else None,
            consent_rechecks=consent_kernel_rechecks if consent_marked else None,
            legacy_rechecks=legacy_kernel_rechecks if legacy_manual else None,
        )
        if kernel_refusal is not None:
            return {"ok": False, **kernel_refusal, **base}
        if not self._kernel_live() or not env_flag(SSH_HOST_FLAG):
            return {"ok": False, "reason": "terminal_transport_revoked", **base}

        if not self._request_current(approved_task_id, request):
            return {"ok": False, "reason": "terminal_request_changed", **base}

        if consent_marked:
            from .consent_dispatch import ConsentDispatchScope, bind_consent_dispatch

            expected_known_hosts = transport._known_hosts
            expected_ssh_path = transport.ssh_path
            expected_connect_timeout = transport.connect_timeout

            def current():
                return (self._consent_current(approved_task_id, request)
                        and expected_decision is not None
                        and self._policy_current(expected_decision)
                        and len(consent_kernel_rechecks) == 1
                        and consent_kernel_rechecks[0]()
                        and self._kernel_live() and env_flag(SSH_HOST_FLAG)
                        and transport.host_for(host.target) == host
                        and transport._known_hosts == expected_known_hosts
                        and transport.ssh_path == expected_ssh_path
                        and transport.connect_timeout == expected_connect_timeout
                        and transport.resolve_cwd(host.target, cwd) == workdir)

            scope = ConsentDispatchScope(
                approved_task_id, "ssh", base["target"], tuple(argv), workdir,
                bounded, transport, dict(request), current,
            )
            context = bind_consent_dispatch(scope)
        elif owner_marked:
            from .owner_once_dispatch import OwnerOnceDispatchScope, bind_owner_once_dispatch

            expected_known_hosts = transport._known_hosts
            expected_ssh_path = transport.ssh_path
            expected_connect_timeout = transport.connect_timeout

            def current():
                return (self._owner_current(approved_task_id, request)
                        and expected_decision is not None
                        and self._policy_current(expected_decision)
                        and len(owner_kernel_rechecks) == 1
                        and owner_kernel_rechecks[0]()
                        and self._kernel_live() and env_flag(SSH_HOST_FLAG)
                        and transport.host_for(host.target) == host
                        and transport._known_hosts == expected_known_hosts
                        and transport.ssh_path == expected_ssh_path
                        and transport.connect_timeout == expected_connect_timeout
                        and transport.resolve_cwd(host.target, cwd) == workdir)

            scope = OwnerOnceDispatchScope(
                approved_task_id, "ssh", base["target"], tuple(argv), workdir,
                bounded, transport, dict(request), current,
            )
            context = bind_owner_once_dispatch(scope)
        elif legacy_manual:
            from .legacy_terminal_dispatch import (
                LegacyTerminalDispatchScope,
                bind_legacy_terminal_dispatch,
            )

            expected_known_hosts = transport._known_hosts
            expected_ssh_path = transport.ssh_path
            expected_connect_timeout = transport.connect_timeout
            expected_transport = (transport.default_timeout, transport.max_timeout,
                                  transport.max_output, transport._spawn)

            def file_identity(path):
                if not path:
                    return None
                try:
                    info = os.stat(path)
                    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
                except OSError:
                    return None

            expected_known_hosts_identity = file_identity(expected_known_hosts)
            expected_identity_file = file_identity(host.identity_file)

            def current():
                return (self._manual_current(approved_task_id, request)
                        and expected_decision is not None
                        and self._policy_current(expected_decision)
                        and len(legacy_kernel_rechecks) == 1
                        and legacy_kernel_rechecks[0]()
                        and self._kernel_live() and env_flag(SSH_HOST_FLAG)
                        and transport.host_for(host.target) == host
                        and transport._known_hosts == expected_known_hosts
                        and file_identity(transport._known_hosts) == expected_known_hosts_identity
                        and file_identity(host.identity_file) == expected_identity_file
                        and transport.ssh_path == expected_ssh_path
                        and transport.connect_timeout == expected_connect_timeout
                        and (transport.default_timeout, transport.max_timeout,
                             transport.max_output, transport._spawn) == expected_transport
                        and transport.resolve_cwd(host.target, cwd) == workdir)

            if not current():
                return {"ok": False, "reason": "legacy_terminal_dispatch_unavailable", **base}
            scope = LegacyTerminalDispatchScope(
                approved_task_id, "ssh", base["target"], tuple(argv), workdir,
                bounded, transport, dict(request), current,
            )
            context = bind_legacy_terminal_dispatch(scope)
        else:
            context = nullcontext()

            def current():
                return (self._request_current(approved_task_id, request)
                        and (approved_task_id is None or self._durable_approval(approved_task_id) is None)
                        and expected_decision is not None
                        and self._policy_current(expected_decision)
                        and self._kernel_live() and env_flag(SSH_HOST_FLAG)
                        and transport.host_for(host.target) == host
                        and transport.resolve_cwd(host.target, cwd) == workdir)

        async def start(words: list[str], folder: str) -> dict:
            """H588: it stays there; the hub follows it and may go."""
            from .processes import ProcessRefused

            try:
                record = await self._processes.start_elsewhere(
                    transport, words, folder, command=command, target=base["target"], minutes=background_minutes,
                    task_id=approved_task_id, agent=agent, output_mb=background_output_mb)
            except ProcessRefused as refused:
                return {"ok": False, "reason": refused.reason, "detail": str(refused)}
            return {"ok": record["began"], "process_id": record["id"], **{key: record[key] for key in ("status", "ends_at", "said")},
                    **({} if record["began"] else {"reason": "start_unconfirmed", "detail": record["said"]})}

        def run():
            return transport.run(argv, target=host.target, cwd=workdir, timeout=bounded,
                                 **({} if background_minutes is None else {"background": start}))

        dispatch = run
        if env_flag("JARVIS_TERMINAL_CHECKPOINTS"):
            from agents.core.file_checkpoint_history import HISTORY_SUPPORTED
            from agents.core.remote_checkpoint import replaces_files, run_kept

            if replaces_files(argv):        # H442: no copy of its files, no command
                if background_minutes is not None:       # what it changed could only be compared once it ended
                    return {"ok": False, "reason": "background_unsupported", "detail": (
                        "Its files are kept before a command that can replace them, and that does not go together with one "
                        "that stays in the background. Nothing ran."), **base}
                from .ssh_transport import SshTransport

                if not HISTORY_SUPPORTED or type(transport) is not SshTransport:
                    return {"ok": False, "reason": "terminal_checkpoint_unsupported", **base}
                kind, key, still_current = self._checkpoint_source(approved_task_id, current)
                dispatch = partial(run_kept, transport, host, argv, workdir, seconds=bounded,
                                   argv_sha256=argv_fingerprint(argv), source=(kind, key),
                                   current=still_current, run=run)
        with context:
            result = await dispatch()
        return {**result, **base, "approved_task_id": approved_task_id}

    async def _kernel_grant(
        self, agent: str, payload: dict, *, request: dict | None = None,
        owner_rechecks: list[Callable[[], bool]] | None = None,
        consent_rechecks: list[Callable[[], bool]] | None = None,
        legacy_rechecks: list[Callable[[], bool]] | None = None,
    ) -> dict | None:
        """Cross the Action Kernel; return a refusal dict unless it GRANTs."""
        from agents.core.action_origin import current_action_origin
        from agents.core.kernel import Action, Capability, Decision, Verdict, kernel_enabled

        if self._authorizer is None:
            return {"reason": "kernel_unavailable"}
        if not kernel_enabled():
            return {"reason": "action_kernel_disabled"}
        action = Action(
            kind=TERMINAL_EXEC_KIND,
            agent=agent,
            title=f"terminal.exec on {payload['target']}",
            payload=dict(payload),
            origin=current_action_origin(),
        )
        approval_check = None
        task_id = payload.get('approved_task_id')
        owner_marked = self._is_owner_approval(task_id)
        consent_marked = self._is_consent_approval(task_id)
        legacy_manual = legacy_rechecks is not None
        if owner_marked and consent_marked:
            return {"reason": "mixed_approval_authority"}
        if legacy_manual and (owner_marked or consent_marked or self._is_smart_approval(task_id)):
            return {"reason": "mixed_approval_authority"}
        if (request is not None and self._request_check is not None
                and (self._is_smart_approval(task_id) or owner_marked or consent_marked
                     or legacy_manual)):
            from copy import deepcopy

            expected = deepcopy(action)
            reviewed_request = dict(request)

            def approval_check(candidate):
                return (candidate == expected and self._request_current(task_id, reviewed_request)
                        and ((owner_marked and self._owner_current(task_id, reviewed_request))
                             or (consent_marked and self._consent_current(task_id, reviewed_request))
                             or (not owner_marked and not consent_marked
                                 and (self._manual_current(task_id, reviewed_request)
                                      if legacy_manual else self._is_smart_approval(task_id)))))

        if owner_marked and (self._owner_kernel_check is None or owner_rechecks is None
                             or approval_check is None):
            return {"reason": "kernel_revalidator_unavailable"}
        if consent_marked and (self._consent_kernel_check is None or consent_rechecks is None
                               or approval_check is None):
            return {"reason": "kernel_revalidator_unavailable"}
        if legacy_manual and (self._legacy_kernel_check is None or approval_check is None):
            return {"reason": "kernel_revalidator_unavailable"}

        capability = Capability(name=TERMINAL_EXEC_KIND)

        try:
            if approval_check is None:
                decision = self._authorizer(action, capability=capability)
            else:
                decision = self._authorizer(action, capability=capability,
                                            approval_check=approval_check)
            if hasattr(decision, "__await__"):
                decision = await decision
        except Exception:
            return {"reason": "kernel_error"}
        if not isinstance(decision, Decision):
            return {"reason": "kernel_error"}
        if decision.verdict is Verdict.DENY:
            return {"reason": "kernel_denied", "detail": str(decision.reason or "")[:200]}
        if decision.verdict is not Verdict.GRANT:
            return {"reason": "kernel_queued", "detail": str(decision.reason or "")[:200]}
        if owner_marked or consent_marked or legacy_manual:
            from copy import deepcopy
            from inspect import isawaitable, iscoroutine

            bound_action = deepcopy(action)
            bound_capability = capability
            bound_approval_check = approval_check
            checker = (self._owner_kernel_check if owner_marked else
                       self._consent_kernel_check if consent_marked else
                       self._legacy_kernel_check)

            def recheck() -> bool:
                try:
                    candidate = deepcopy(bound_action)
                    if bound_approval_check(candidate) is not True:
                        return False
                    if legacy_manual and current_action_origin() != bound_action.origin:
                        return False
                    fresh = checker(candidate, capability=bound_capability,
                                    approval_check=bound_approval_check)
                    if isawaitable(fresh):
                        if iscoroutine(fresh):
                            fresh.close()
                        return False
                    return (type(fresh) is Decision and fresh.verdict is Verdict.GRANT
                            and candidate == bound_action)
                except Exception:
                    return False

            (owner_rechecks if owner_marked else
             consent_rechecks if consent_marked else legacy_rechecks).append(recheck)
        return None


__all__ = ["GovernedTargetRunner", "LOCAL_HOST_FLAG", "SSH_HOST_FLAG", "parse_argv"]
