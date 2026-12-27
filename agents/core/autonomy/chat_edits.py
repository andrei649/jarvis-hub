"""File edits without asking, in one chat, inside one folder, for a while (H066, H192).

The reference product has a chat command that suspends every approval of a session. That is
excluded here (H489) and nothing in this module is a step toward it. This is one narrow
permission instead: ``file_write`` and ``file_patch`` run without a card

* in ONE chat of the owner's (the same chat, in a turn that a message of the owner's started
  and that is running now) of which the hub KNOWS that everything in it is the owner's own
  typed messages, answers made from those alone, and files of the folder below,
* inside ONE folder the owner named,
* for 15, 30 or 60 minutes from the owner's approval, never past a restart.

It is asked for and given like every other permission: :meth:`ChatEdits.request` files a
``permission.grant`` card whose title says the folder, the chat and the time in full, and
only a person's approval of that card writes the row (``PermissionLedger.apply_grant``).
The owner ends it at any time with a revoke, which needs no approval.

Everything else asks exactly as before, and so does an edit this module is not sure about:
a delete, a command, a message; a file outside the folder, a hidden file, a hard link; a
file that steers a future run (H506) or whose new text carries a code warning (H507); an
edit by a sub-agent, a scheduled job, a turn the hub starts by itself (a ``/loop`` wakeup,
a recurring instruction, ``/bg``) or a program with an API key; the ninth edit in a minute;
and any edit while the approval mode is stricter than when the permission was asked for.

The chat is judged the other way round from a list of bad sources: nothing in it is trusted
until it is vouched for. ``ConversationAgents.other_text`` (``llm/auxiliary_routes.py``) knows
each stored turn that an entrance or a followed model call vouched for; ``turn_other_text``
says the same of what the running turn has read so far and has not stored. A looked-up
result, a tool's answer, the reason of an owner hook, a command's or skill's answer, saved
memory, a project's own files and commits, an attachment, a quote, a delivery, a turn of the
hub's own: none of them is vouched for, and neither is a block added to a prompt later that
says nothing about itself. A chat met half way (after a restart, a copy, an import) is unknown.
All of these ask, and the card says why (:meth:`ChatEdits.why_asks`). It counts what a model
was really given: a web chat sends a model that is not on this computer less than one that is.

Two things the hub cannot see count as the owner's: text that was pasted or piped into a
message, and a file in the named folder, whoever wrote it. The system prompt and the tool
descriptions (the owner's settings, the persona, the hub's own words) are not text in the chat.
Two parts of them come from elsewhere and are marked where ``agent_runtime`` adds them: the
descriptions of an MCP server's tools, and what a project says about itself.

Each edit is still a durable task that crosses the Action Kernel and is written to the audit
log, and the permission is read again at the moment the edit runs: one revoked or ended in
between sends the edit back to the owner.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from agents.core import paths
from agents.core.action_origin import DEFAULT_ACTION_ORIGIN, current_action_origin
from agents.core.approval_outcomes import current_approval_turn
from agents.core.learning.memory_proposals import TRUST_CLEAN, TRUST_UNCLEAN, turn_read_unproven
from agents.core.llm.auxiliary_routes import turn_other_text
from agents.core.permission_ledger import (
    CHAT_EDIT_MINUTES,
    CHAT_EDIT_TOOLS,
    CHAT_EDITS,
    KIND,
    Grant,
    PermissionLedger,
    PermissionRequestError,
    chat_edit_key,
)

logger = logging.getLogger("jarvis.autonomy.chat_edits")

#: How a task this permission let through is marked. Neither word is a person's decision.
DECIDER, DECISION = "session_grant", "session-grant"
#: The web owner, as ``approval_outcomes.open_approval_turn`` writes the principal.
OWNER_KEY = json.dumps(["web-owner"], separators=(",", ":"))
#: Conversations of the OpenAI-compatible API (``openai_api.protocol.session_for``): the owner's
#: own key speaks there as the owner, but a program sends the messages.
_PROGRAM_CHAT = "oai-"
_MODE_RANK = {"auto": 0, "ask": 1, "off": 2}
_MAX_SUGGESTED = 60
_RUN_WAIT_SECONDS = 30.0

#: Why it cannot be asked for, and what to do about it.
REFUSALS = {
    "unavailable": "The permission ledger or the task queue is not running; restart the hub.",
    "file_tools_off": "The file tools are off. Turn them on with JARVIS_FILE_TOOLS and restart the hub.",
    "mode_off": "The approval mode is off, so every action waits for you. Set it to auto or ask first.",
    "chat_unknown": "This chat has no messages yet. Send one, then try again.",
    "chat_outside_text": ("This chat read text from outside (a web page, a message, an attached file), so "
                          "every edit in it asks. Start a new chat."),
    "chat_unproven": ("The hub cannot tell whether this chat holds text from outside: it was continued from a "
                      "job, copied, or begun before the hub last started, or it read such a chat. So every edit "
                      "in it asks. Start a new chat. If that one is refused too, turn off long-term recall in "
                      "prompts."),
    "chat_message": ("A message in this chat is not only text you typed: a quote or a picture was added, someone "
                     "else wrote it, or the hub sent it by itself. So every edit in it asks. Start a new chat."),
    "chat_reply": ("This chat holds an answer that no model made from your messages alone, such as the answer of "
                   "a command or a skill. So every edit in it asks. Start a new chat."),
    "chat_lookup": ("Something was looked up for a message in this chat (the web, news, mail, a calendar), so every "
                    "edit in it asks. Start a new chat, without words such as search, find or email."),
    "chat_tool": ("The answer of a tool other than the file tools was read in this chat, so every edit in it asks. "
                  "Start a new chat."),
    "chat_memory": ("Saved memory was read in this chat, so every edit in it asks. To use this, switch saved "
                    "memory and long-term recall off in prompts, then start a new chat."),
    "chat_project": ("The model was given what a project says about itself in this chat: its AGENTS.md or a file like "
                     "it, its last commits, its commands. So every edit in it asks. To use this, switch off the "
                     "setting \"Read the project's convention files\" (and /verify on-stop, when it is on), then "
                     "start a new chat."),
    "chat_prompt": ("The model was given more than your messages in this chat: an attached file, a loaded skill, the "
                    "description of a skill you added, a personality or instructions of a channel. So every edit in "
                    "it asks. Leave them out or switch them off, then start a new chat."),
    "chat_steer": ("You guided an answer in this chat while it was being written (Steer, or /steer). The chat does "
                   "not keep that guidance, so every edit in it asks. Start a new chat."),
    "chat_tool_text": ("The tools of an MCP server were offered in this chat, and their descriptions are text from "
                       "outside. So every edit in it asks. Switch that server off, then start a new chat."),
    "chat_elsewhere": ("A file or folder outside the folder you named was read in this chat, so every edit in it "
                       "asks. Start a new chat, or name a folder that holds those files too."),
    "chat_of_a_program": ("A program speaks in this chat with an API key, so every edit in it asks. "
                          "Use a chat you started here."),
    "minutes_invalid": "Choose 15, 30 or 60 minutes.",
    "folder_invalid": "Give the full path of a folder, up to 300 characters.",
    "folder_missing": "That folder does not exist.",
    "folder_outside": "The file tools may not write there. Choose a folder inside the write folders.",
    "folder_private": "That folder is hidden, holds keys, or you denied it. Choose another one.",
    "folder_too_wide": "That is your whole home folder or disk. Choose one folder inside it.",
    "folder_is_nerva": "That folder holds Nerva's own files. Edits there always ask.",
    "already_waiting": "A request for this chat is already waiting for your answer.",
    "refused": "The request was refused by the permission rules.",
}


class ChatEditRefused(ValueError):
    """A request that cannot be filed; ``reason`` is a key of :data:`REFUSALS`."""

    def __init__(self, reason: str, detail: str = "") -> None:
        self.reason = reason if reason in REFUSALS else "refused"
        super().__init__(detail or REFUSALS[self.reason])


def _within(path: Path, folder: Path) -> bool:
    return path == folder or folder in path.parents


def _hidden(parts: tuple[str, ...]) -> bool:
    """A dot name anywhere below the folder (``.git``, ``.env``), or a Windows stream name."""
    return any(part.startswith(".") or ":" in part for part in parts)


async def run_permitted(worker: Any, tool: str, task_id: int, decision: str,
                        wait: float = _RUN_WAIT_SECONDS) -> dict | None:
    """Run a call that *decision* let through inside the turn that asked for it, so the
    answer has the result. ``None``: it is waiting for the owner like any other."""
    queue = worker.queue
    task = queue.get(task_id)
    if task is None or task.decision != decision:
        return None
    await worker.tick(limit=1, task_id=task_id)
    end = time.monotonic() + wait
    task = queue.get(task_id)
    while task is not None and task.status == "running" and time.monotonic() < end:
        await asyncio.sleep(0.01)
        task = queue.get(task_id)
    if task is None or task.status in {"blocked", "deferred"}:
        return None
    ran = task.result if isinstance(task.result, Mapping) else {}
    if task.status == "done" and ran.get("status") == "ok":
        return {"ok": True, "tool": tool, "task_id": task_id, "result": ran.get("result")}
    reason = {"approved": "execution_held", "running": "execution_pending"}.get(task.status)
    return {"ok": False, "tool": tool, "task_id": task_id,
            "reason": reason or str(ran.get("reason") or "execution_failed")}


class ChatEdits:
    """Asks for, checks and reports the permission. Holds no state: the ledger does."""

    def __init__(self, orch: Any, file_tools: Any, *, enabled: Callable[[], bool]) -> None:
        self._orch = orch
        self._files = file_tools
        self._enabled = enabled

    # ── what it reads ────────────────────────────────────────────────────

    @property
    def _ledger(self) -> PermissionLedger | None:
        ledger = getattr(self._orch, "permission_ledger", None)
        return ledger if isinstance(ledger, PermissionLedger) else None

    def _mode(self, agent: str | None = None) -> str:
        """The approval mode, read as ``off`` when it cannot be read."""
        try:
            mode = self._orch.autonomy.policy.effective_mode(agent)
        except Exception:
            logger.warning("the approval mode could not be read; edits ask", exc_info=True)
            return "off"
        return mode if mode in _MODE_RANK else "off"

    def _instance(self, session_id: str) -> str | None:
        """The chat's identity now. It changes when a chat is deleted and made again."""
        try:
            snapshot = self._orch.checkpoints.clock_snapshot(session_id)
        except Exception:
            return None
        return snapshot.instance_id if snapshot is not None else None

    def _not_vouched(self, session_id: str, folder: Path | None = None) -> str | None:
        """Why the stored text of this chat may not be the owner's own, or ``None`` when the
        hub vouches for every turn of it. With *folder*, the files its answers were made
        from must lie there."""
        try:
            standing = self._orch.session_trust(session_id)
            turns = self._orch.memory.conversation.sessions.get(session_id)
            if not turns:
                other, files = "unknown", frozenset()      # not in memory: nothing here was checked
            else:
                other, files = self._orch._conversation_tracker().other_text(
                    session_id, [turn.to_dict() for turn in list(turns)])
        except Exception:
            logger.warning("a chat's standing could not be read; its edits ask", exc_info=True)
            return "chat_unproven"
        why = self._why(other, files, folder)
        if standing == TRUST_CLEAN or why not in (None, "chat_unproven"):
            return why                      # the source, when it is known, says what to do about it
        return "chat_outside_text" if standing == TRUST_UNCLEAN else "chat_unproven"

    @staticmethod
    def _why(other: str, files: frozenset[str], folder: Path | None) -> str | None:
        """The key of :data:`REFUSALS` for text that is not the owner's, or ``None``."""
        if other:
            known = f"chat_{other}"
            return known if other != "unknown" and known in REFUSALS else "chat_unproven"
        if folder is not None and not all(name and _within(Path(name), folder) for name in files):
            return "chat_elsewhere"
        return None

    def _turn_not_vouched(self, session_id: str, folder: Path) -> str | None:
        """The same for the turn running now, whose text is not stored yet: what it was given
        before the model ran, and what its tools have answered since."""
        why = self._why(*turn_other_text(session_id), folder)
        if why not in (None, "chat_unproven"):
            return why
        if current_action_origin() != DEFAULT_ACTION_ORIGIN:
            return "chat_outside_text"
        return "chat_unproven" if turn_read_unproven() else why

    async def load(self, session_id: str) -> None:
        """Bring this chat, and each one with the permission, back to memory if it left it
        while it was idle, so that its turns can be checked."""
        try:
            running = self._ledger.chat_edit_grants() if self._ledger is not None else []
            named = {session_id, *((g.terms_dict() or {}).get("session_id") for g in running)}
            for idle in named & set(self._orch.memory.conversation.evicted):
                await self._orch.memory.get_history(idle, 1)
        except Exception:
            logger.debug("an idle chat could not be read again", exc_info=True)

    def _is_empty(self, session_id: str) -> bool:
        """Whether nobody has said anything in this chat yet."""
        try:
            conversation = self._orch.memory.conversation
            return not (conversation.sessions.get(session_id) or session_id in conversation.evicted
                        or self._orch._history_elsewhere(session_id))
        except Exception:
            return False

    def _chat_name(self, session_id: str) -> str:
        from agents.core.subagents import card_safe

        try:
            return card_safe(self._orch.checkpoints.session_title(session_id)["title"])[:80].strip()
        except Exception:
            return ""

    # ── the folder ───────────────────────────────────────────────────────

    def folder(self, raw: object) -> Path:
        """The folder *raw* names, or :class:`ChatEditRefused` with the reason it may not be one."""
        from agents.core.file_tools import FileScopeError

        if not isinstance(raw, str) or not raw.strip() or not raw.isprintable():
            raise ChatEditRefused("folder_invalid")
        try:
            named = Path(raw.strip()).expanduser()
            if not named.is_absolute():
                raise ChatEditRefused("folder_invalid")
            folder = self._files.scope.resolve(str(named))
            if len(str(folder)) > 300 or not str(folder).isprintable():
                raise ChatEditRefused("folder_invalid")
            if not folder.is_dir():
                raise ChatEditRefused("folder_missing")
        except FileScopeError as exc:
            why = {"secret_path": "folder_private", "bad_path": "folder_invalid"}  # nosec B105 - reason codes
            raise ChatEditRefused(why.get(exc.reason, "folder_outside")) from None
        except (OSError, RuntimeError):
            raise ChatEditRefused("folder_missing") from None
        writable = self._files.write_scope
        root = self._files.scope.root_for(folder)
        if root is None or (writable is not None and writable.root_for(folder) is None):
            raise ChatEditRefused("folder_outside")
        if _hidden(folder.relative_to(root).parts) or self._ledger is None or self._ledger.denied_path(folder):
            raise ChatEditRefused("folder_private")
        if folder == Path(folder.anchor) or _within(Path.home().resolve(), folder):
            raise ChatEditRefused("folder_too_wide")
        if self._holds_nerva(folder):
            raise ChatEditRefused("folder_is_nerva")
        return folder

    @staticmethod
    def _holds_nerva(folder: Path) -> bool:
        """Whether *folder* is, holds or lies in the hub's code, data or skills. The default
        workspace lives inside the data folder and is the owner's, not the hub's."""
        if _within(folder, paths.data_path("workspace").resolve()):
            return False
        own = [paths.app_root(), paths.data_path(), paths.user_home()]
        return any(_within(folder, root) or _within(root, folder)
                   for root in (Path(p).resolve() for p in own if p is not None))

    def _suggested(self) -> list[str]:
        """Folders the owner may choose, for the form: the write roots and what is in them."""
        found: list[str] = []
        scope = self._files.write_scope or self._files.scope
        for root in scope.roots:
            try:
                inside = sorted(entry for entry in root.iterdir()
                                if entry.is_dir() and not entry.is_symlink())
            except OSError:
                continue
            for candidate in (root, *inside):
                if len(found) >= _MAX_SUGGESTED:
                    return found
                try:
                    found.append(str(self.folder(str(candidate))))
                except ChatEditRefused:
                    continue
        return list(dict.fromkeys(found))

    # ── asking for it ────────────────────────────────────────────────────

    def refusal(self, session_id: str) -> str | None:
        """Why the permission cannot be asked for in *session_id* now, or ``None``."""
        if self._ledger is None or getattr(self._orch, "autonomy_queue", None) is None:
            return "unavailable"
        if not self._enabled():
            return "file_tools_off"
        if self._mode() == "off":
            return "mode_off"
        if not session_id or self._instance(session_id) is None:
            return "chat_unknown"
        if session_id.startswith(_PROGRAM_CHAT):
            return "chat_of_a_program"
        reason = self._not_vouched(session_id)
        if reason is not None and self._is_empty(session_id):
            return "chat_unknown"
        return reason

    def waiting(self) -> list[Any]:
        """Its cards that are not applied yet, oldest first."""
        tasks = self._orch.autonomy_queue.active_kind_tasks(KIND)
        return [t for t in tasks if isinstance(t.payload, Mapping) and t.payload.get("surface") == CHAT_EDITS]

    def request(self, session_id: str, folder: object, minutes: object) -> int:
        """File the card. Grants nothing."""
        reason = self.refusal(session_id)
        if reason is not None:
            raise ChatEditRefused(reason)
        if type(minutes) is not int or minutes not in CHAT_EDIT_MINUTES:
            raise ChatEditRefused("minutes_invalid")
        chosen = self.folder(folder)
        if (reason := self._not_vouched(session_id, chosen)) is not None:
            raise ChatEditRefused(reason)
        if any(t.payload.get("terms", {}).get("session_id") == session_id for t in self.waiting()):
            raise ChatEditRefused("already_waiting")
        chat = self._chat_name(session_id)
        terms = {
            "session_id": session_id, "session_instance": self._instance(session_id) or "",
            "principal": OWNER_KEY, "folder": str(chosen), "chat": chat, "mode": self._mode(),
            "tools": list(CHAT_EDIT_TOOLS), "minutes": minutes,
        }
        named = f'the chat "{chat}"' if chat else f"the chat {session_id}"
        try:
            return self._ledger.request(
                CHAT_EDITS, chat_edit_key(terms), "session", "owner",
                self._orch.autonomy.govern_enqueue, terms=terms,
                title=(f"Write and patch files in {chosen} without asking, for {minutes} minutes, "
                       f"only in {named}"),
            )
        except PermissionRequestError as exc:
            logger.warning("the file-edit permission was refused: %s", exc.reason)
            raise ChatEditRefused("refused", exc.kernel_detail) from None

    # ── using it ─────────────────────────────────────────────────────────

    def _covers(self, terms: Mapping[str, Any], task: Any) -> Path | None:
        """The file *task* writes, when these terms cover the write; else ``None``."""
        from agents.core.code_guidance import labels as code_labels
        from agents.core.file_tools import patch_new_text

        payload = task.payload
        # Exactly the call: a label (steers a future run, a code warning), a taint mark or a
        # board task's binding is one more key, and such an edit asks.
        if not isinstance(payload, Mapping) or set(payload) != {"tool", "target", "args"}:
            return None
        tool, args = payload["tool"], payload["args"]
        if tool not in terms["tools"] or task.kind != f"toolrpc.{tool}" or not isinstance(args, Mapping):
            return None
        if _MODE_RANK[self._mode(task.agent)] > _MODE_RANK[terms["mode"]]:
            return None
        folder = self.folder(terms["folder"])   # the folder rules may have changed since
        target = self._files.scope.resolve(args.get("path"))
        writable = self._files.write_scope
        if (str(folder) != terms["folder"] or folder not in target.parents
                or _hidden(target.relative_to(folder).parts)
                or (writable is not None and writable.root_for(target) is None)
                or self._ledger.denied_path(target)
                or self._files.classify_mutation(args) is not None):
            return None
        if target.exists() and target.stat().st_nlink > 1:
            return None   # its other name may be outside the folder
        if tool == "file_patch" and code_labels(str(args["path"]), patch_new_text(args), str(target)):
            return None
        return target

    def plain_target(self, task: Any) -> Path | None:
        """H485 — the file *task* changes, links followed, when it is an edit a guardian may
        let through: exactly the call, in a folder a permission like this one could name, and
        none of what :meth:`_covers` leaves to the owner; else ``None``. Read again as the
        edit is about to run."""
        try:
            folder = self.folder(str(self._files.scope.resolve(task.payload["args"].get("path")).parent))
            terms = {"tools": CHAT_EDIT_TOOLS, "mode": "auto", "folder": str(folder)}
            return self._covers(terms, task)
        except Exception as exc:  # noqa: BLE001 — anything unexpected asks
            logger.info("an edit stays with the owner: %s", getattr(exc, "reason", type(exc).__name__))
            return None

    def _running_here(self, turn: Any) -> tuple[Grant, dict] | None:
        """The permission of the chat and person of *turn*, whatever else speaks against it."""
        for grant in self._ledger.chat_edit_grants():
            terms = grant.terms_dict()
            if ((terms["session_id"], terms["session_instance"], terms["principal"])
                    == (turn.session_id, turn.session_instance, turn.principal_key)):
                return grant, terms
        return None

    def why_asks(self) -> str:
        """For the card of an edit proposed in the turn running now: why it asks although
        this chat has the permission, when the reason is text that is not the owner's.
        "" when there is no permission here or the reason is another one."""
        try:
            turn = current_approval_turn()
            found = self._running_here(turn) if turn is not None and self._ledger is not None else None
            if found is None:
                return ""
            folder = Path(found[1]["folder"])
            reason = (self._turn_not_vouched(turn.session_id, folder)
                      or self._not_vouched(turn.session_id, folder))
            return f"asks although this chat may edit files. {REFUSALS[reason]}" if reason else ""
        except Exception:
            logger.warning("why an edit asks could not be read", exc_info=True)
            return ""

    def allow(self, task: Any) -> bool:
        """Whether *task*, just proposed in the turn running now, may run without a card.
        Records the use when it may. Anything unexpected is a no."""
        from agents.core.session_runtime import turn_is_the_hubs_own
        from agents.core.subagents import current_delegation

        turn = current_approval_turn()
        ledger = self._ledger
        if turn is None or ledger is None or current_delegation():
            return False
        # A loop's wakeup, a recurring instruction and /bg run in the same chat under the
        # owner's name and a trusted origin; only this mark tells them from the owner's message.
        if turn_is_the_hubs_own():
            return False
        if {task.origin, current_action_origin()} != {DEFAULT_ACTION_ORIGIN}:
            return False   # the turn read text from outside, or came from there
        found = self._running_here(turn)
        if found is None:
            return False
        grant, terms = found
        target, folder = self._covers(terms, task), Path(terms["folder"])
        if (target is None or self._turn_not_vouched(turn.session_id, folder)
                or self._not_vouched(turn.session_id, folder)):
            return False
        return ledger.record_chat_edit(grant.id, task_id=task.id, task_birth=task.created_at,
                                       target=str(target))

    def still_allowed(self, task: Any) -> bool:
        """Read again as the edit is about to run: the grant it was let through by still
        runs, still covers it, and the chat is still that chat."""
        try:
            if task.decided_by != DECIDER or task.decision != DECISION or self._ledger is None:
                return False
            grant = self._ledger.chat_edit_used(task.id, task.created_at)
            if grant is None:
                return False
            terms = grant.terms_dict()
            return (self._instance(terms["session_id"]) == terms["session_instance"]
                    and self._covers(terms, task) is not None)
        except Exception:
            logger.warning("the file-edit permission could not be read again; the edit asks", exc_info=True)
            return False

    async def run_now(self, worker: Any, tool: str, task_id: int) -> dict | None:
        """Run an edit this permission let through inside the turn that asked for it."""
        return await run_permitted(worker, tool, task_id, DECISION)

    # ── showing it ───────────────────────────────────────────────────────

    def _shown(self, grant: Grant) -> dict[str, Any]:
        terms = grant.terms_dict() or {}
        paused = None
        if _MODE_RANK[self._mode()] > _MODE_RANK[terms["mode"]]:
            paused = "mode_stricter"
        elif self._instance(terms["session_id"]) != terms["session_instance"]:
            paused = "chat_gone"
        else:
            paused = self._not_vouched(terms["session_id"], Path(terms["folder"]))
        return {
            "id": grant.id, "session_id": terms["session_id"], "chat": terms["chat"],
            "folder": terms["folder"], "tools": terms["tools"], "minutes": terms["minutes"],
            "created_at": grant.created_at, "expires_at": grant.expires_at, "paused": paused,
        }

    def state(self, session_id: str = "") -> dict[str, Any]:
        """Every running permission and waiting card, and whether *session_id* may ask."""
        reason = self.refusal(session_id)
        ready = self._ledger is not None and getattr(self._orch, "autonomy_queue", None) is not None
        waiting = [] if not ready else [
            {"task_id": t.id, "status": t.status, "title": t.title,
             **{k: t.payload["terms"][k] for k in ("session_id", "chat", "folder", "minutes", "tools")}}
            for t in self.waiting()]
        return {
            "now": time.time(),
            "active": [self._shown(g) for g in self._ledger.chat_edit_grants()] if ready else [],
            "waiting": waiting,
            "offer": {"available": reason is None, "reason": reason,
                      "message": REFUSALS.get(reason or "", ""),
                      "folders": self._suggested() if reason is None else [],
                      "minutes": list(CHAT_EDIT_MINUTES)},
        }


__all__ = ["DECIDER", "DECISION", "REFUSALS", "ChatEditRefused", "ChatEdits", "run_permitted"]
