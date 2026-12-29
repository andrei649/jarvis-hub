"""a2a_tasks.py: a peer's task, from the owner's decision to the answer the peer gets (H246).

``a2a.py`` checks who sent a task and keeps it. Here it becomes a card in Approvals (kind ``a2a.task``), so the
owner hears of it where every other request is decided. Then one of these happens:

* **Approved**: an agent reads the task as a guest from outside (:func:`room_peers.guest_turn`): nothing of the
  owner's memory, and of the tools only the ungated ones in ``llm.guest_tools``. Its answer goes to the peer. Tasks
  of one conversation of the peer (``context_id``) go on in one conversation here.
* **Taken** (:meth:`A2ATasks.take`): the owner works on it in a chat of their own, with their own tools and
  approvals. The task stands in that chat as text from outside. Nothing goes to the peer before the owner sends an
  answer (:meth:`A2ATasks.answer`).
* **Refused**, also when the card runs out of time.
* **Cancelled** by the peer that sent it (:meth:`A2ATasks.cancel`): the card is withdrawn, or the agent stops.

The peer asks what became of its tasks (``POST /api/a2a/task/state``). It is also told by itself, signed with the
secret it shares with this hub, when the owner gave an address for that (:meth:`A2ATasks.sweep`). An answer is masked
like every message that leaves the hub. A task that was being answered when the hub stopped has failed, and is
answered again only when the owner says so.
"""
from __future__ import annotations

import asyncio
import contextvars
import hashlib
import json
import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from .a2a import INBOUND_APPROVED, INBOUND_PENDING, INBOUND_REJECTED, A2ARegistry
from .channels.outbound_safety import sanitize_text

logger = logging.getLogger("jarvis.a2a.tasks")

KIND = "a2a.task"
CHANNEL = "a2a"
MAX_ANSWER_CHARS = 16_000
MAX_AT_ONCE = 2
TURN_SECONDS = 900.0
FINAL = frozenset({"done", "failed", "refused", "cancelled"})
#: How often a peer that has an address for it is told, and the pause before the second time (it doubles).
MAX_CALLBACKS = 6
CALLBACK_SECONDS = 30.0

#: Why there is no answer, in words for both sides. The peer learns no more than this.
WHY = {
    "failed": "The agent could not answer.",
    "too_long": "The agent needed too long.",
    "stopped": "The owner stopped it.",
    "hub_ended": "The hub stopped while the agent was answering.",
    "expired": "Nobody decided in time.",
    "expired_held": "It was accepted, but waited too long to start.",
}


class A2ATaskError(ValueError):
    """A step the owner asked for that the task no longer allows; ``reason`` is a fixed word."""

    def __init__(self, reason: str, status: int = 409) -> None:
        super().__init__(reason)
        self.reason, self.status = reason, status


class A2ATasks:
    def __init__(self, orch: Callable[[], Any], registry: Callable[[], A2ARegistry], *,
                 enqueue: Callable[..., int] | None = None, clock: Callable[[], float] = time.time) -> None:
        self._orch, self._registry, self._enqueue, self._clock = orch, registry, enqueue, clock
        self._running: dict[str, asyncio.Task] = {}
        self._slots: asyncio.Semaphore | None = None
        self._looked = False

    def _rows(self) -> A2ARegistry:
        registry = self._registry()
        if not self._looked:                             # what an earlier hub was answering when it ended
            self._looked = True
            for row in registry.list_inbox():
                if (row.get("work") or {}).get("state") == "working":
                    registry.note(row["id"], work=self._over("failed", why="hub_ended"))
        return registry

    def _over(self, state: str, **fields: Any) -> dict:
        return {"state": state, "at": self._clock(), **fields}

    def _row(self, ident: str) -> dict:
        row = self._rows().row(ident)
        if row is None:
            raise A2ATaskError("unknown_task", 404)
        return row

    def _card(self, row: dict) -> Any:
        queue = getattr(self._orch(), "autonomy_queue", None)
        ident = row.get("card")
        return queue.get(ident) if queue is not None and type(ident) is int else None

    # ── it arrives ───────────────────────────────────────────────────────────

    def file(self, ident: str) -> int:
        """Ask the owner about a task that was just accepted. Raises what the approval queue raises when it takes no
        card; the caller then takes the task back out of the inbox."""
        from .autonomy.irreversible import card_title
        from .kernel.budget import one_caller
        from .kernel.unattended import through_door

        row = self._row(ident)
        if self._enqueue is None:
            raise A2ATaskError("approval_queue_unavailable", 503)
        peer, agent = self._registry().peer_name(row["peer_id"]), self._agent(row)
        title = f"{peer} asks {agent}: {' '.join(plain_text(row).split())[:120]}"
        # H676: nobody on this hub asked for it. Each peer is counted by itself.
        with through_door("a2a"), one_caller(f"a2a:{row['peer_id']}"):
            card = self._enqueue("jarvis", KIND, card_title(title),
                                 payload={"inbox_id": ident, "peer_id": row["peer_id"], "agent": agent,
                                          "text": row["view"], "target": f"a2a:{row['peer_id']}"},
                                 risk_tier=3, autonomy_level="ask", origin="inbound")
        self._registry().note(ident, card=card)
        return card

    def _agent(self, row: dict) -> str:
        """The agent the peer named, when there is one of that name here."""
        task = row.get("task")
        named = task.get("agent") if isinstance(task, dict) else None
        agents = getattr(self._orch(), "agents", None) or {}
        return named if isinstance(named, str) and named in agents else "jarvis"

    # ── what became of it ────────────────────────────────────────────────────

    def outcome(self, row: dict) -> dict:
        """``{"state", "text"?, "why"?}``: waiting, working, done, failed, refused or cancelled."""
        work = row.get("work") or {}
        if work.get("state") == "done":
            return {"state": "done", "text": str(work.get("text") or "")}
        if row.get("cancelled"):
            return {"state": "cancelled"}
        if work.get("state") == "failed" and not row.get("taken"):
            return {"state": "failed", "why": WHY.get(work.get("why"), WHY["failed"])}
        if row.get("status") == INBOUND_REJECTED:
            return {"state": "refused"}
        if row.get("status") != INBOUND_PENDING:
            return {"state": "working"}
        card = self._card(row)
        status = str(getattr(getattr(card, "status", ""), "value", getattr(card, "status", "")))
        if status == "expired":
            from .autonomy.queue import approved_before_expiry

            return {"state": "refused", "why": WHY["expired_held" if approved_before_expiry(card) else "expired"]}
        if status in ("rejected", "quarantined", "done"):    # done, and yet undecided here: it was not begun
            return {"state": "refused"}
        return {"state": "failed", "why": WHY["failed"]} if status == "failed" else {"state": "waiting"}

    def inbox(self, status: str | None = None, *, raw: bool = False) -> list[dict]:
        """The inbox as the owner sees it: each row with its outcome, and for a taken one the newest words of its chat."""
        rows = self._rows().list_inbox(status, raw=raw)
        for row in rows:
            row["outcome"] = self.outcome(row)
            if row.get("taken") and row["outcome"]["state"] == "working":
                row["draft"] = self._draft(row["taken"])
        return rows

    def _draft(self, session_id: str) -> str:
        turns = getattr(getattr(self._orch(), "memory", None), "conversation", None)
        held = getattr(turns, "sessions", {}).get(session_id) or []
        said = next((turn.content for turn in reversed(held)
                     if turn.role == "assistant" and turn.agent_id != "commands"), "")
        return sanitize_text(said)[:MAX_ANSWER_CHARS]

    def told(self, peer_id: str, idents: list[str]) -> dict[str, dict]:
        """What the peer hears about its tasks. Another peer's task is as unknown as one that never was."""
        answers = {}
        for ident in idents:
            row = self._rows().row(ident)
            if row is None or row.get("peer_id") != peer_id:
                answers[ident] = {"state": "unknown"}
                continue
            answers[ident] = self.outcome(row)
            if answers[ident]["state"] in FINAL and not row.get("told_at"):
                self._registry().note(ident, told_at=self._clock())
        return answers

    def cancel(self, peer_id: str, idents: list[str]) -> dict[str, dict]:
        """The peer takes its own tasks back. What was answered already stays answered."""
        from .room_peers import withdraw_queued_task

        for ident in idents:
            row = self._rows().row(ident)
            if row is None or row.get("peer_id") != peer_id or self.outcome(row)["state"] not in ("waiting", "working"):
                continue
            if row["status"] == INBOUND_PENDING and self._card(row) is not None:
                withdraw_queued_task(self._orch().autonomy_queue, row["card"], "the one who sent it took it back")
            # Written before the turn ends, so that nothing of it is kept as an answer.
            self._registry().note(ident, cancelled=self._clock(), status=INBOUND_REJECTED, work=None)
            self.stop(ident)
            self._record("a2a_task_cancelled", f"peer={peer_id} task={ident}")
        return self.told(peer_id, idents)

    async def sweep(self, post: Callable[[dict, str, bytes], Any]) -> None:
        """Tell each peer that has an address for it what became of its tasks, once each. ``await post(target, peer id,
        body)`` says whether it arrived; a peer that asked meanwhile knows already."""
        now, targets = self._clock(), self._registry().callbacks()
        for row in self._rows().list_inbox() if targets else ():
            target = targets.get(row["peer_id"])
            tries = row.get("calls", 0)
            if (target is None or row.get("told_at") or row["received_at"] < target["since"] or tries >= MAX_CALLBACKS
                    or row.get("call_next", 0) > now or self.outcome(row)["state"] not in FINAL):
                continue
            body = json.dumps({"tasks": {row["id"]: self.outcome(row)}, "context_id": row.get("context_id")},
                              ensure_ascii=False).encode("utf-8")
            if await post(target, row["peer_id"], body):
                self._registry().note(row["id"], told_at=now)
            else:
                self._registry().note(row["id"], calls=tries + 1, call_next=now + CALLBACK_SECONDS * 2 ** tries)

    # ── approved: an agent answers as a guest ────────────────────────────────

    async def execute(self, task: Any) -> dict:
        """What an approved card does: begin the answer, and leave the queue free for other cards meanwhile."""
        payload = task.payload if isinstance(task.payload, dict) else {}
        ident, text = str(payload.get("inbox_id") or ""), payload.get("text")
        row = self._rows().row(ident)
        if row is None or row.get("peer_id") != payload.get("peer_id") or not isinstance(text, str) or not text.strip():
            return {"ok": False, "status": "refused", "reason": "unknown_task"}
        if not self._registry().peer_allowed(row["peer_id"]):
            return {"ok": False, "status": "refused", "reason": "peer_not_allowed"}
        if row.get("status") != INBOUND_PENDING:
            return {"ok": False, "status": "refused", "reason": "already_decided"}
        session = self.begin(ident, text, str(payload.get("agent") or "jarvis"))
        return {"ok": True, "status": "started", "session_id": session,
                "note": "The agent is answering. Console → A2A inbox shows the answer."}

    def begin(self, ident: str, text: str, agent: str) -> str:
        row = self._row(ident)
        thread = row.get("context_id") or ident
        session = "a2a-" + hashlib.sha256(f"{row['peer_id']}\0{thread}".encode()).hexdigest()[:24]
        self._registry().note(ident, status=INBOUND_APPROVED, decided_at=self._clock(), told_at=None,
                              work=self._over("working", session=session, agent=agent))
        # Nothing of the card or the request that began it belongs to the turn.
        work = contextvars.Context().run(asyncio.get_running_loop().create_task, self._answer(ident, text, agent, session))
        self._running[ident] = work
        work.add_done_callback(lambda _done: self._running.pop(ident, None))
        return session

    async def _answer(self, ident: str, text: str, agent: str, session: str) -> None:
        from .orchestrator import is_failed_turn_reply
        from .room_peers import guest_turn
        from .turn_runtime import nothing_sent

        orch, peer_id = self._orch(), self._row(ident)["peer_id"]
        if self._slots is None:
            self._slots = asyncio.Semaphore(MAX_AT_ONCE)
        try:
            async with self._slots, asyncio.timeout(TURN_SECONDS):
                with guest_turn(CHANNEL, f"a2a:{peer_id}", peer_id, door="a2a"):
                    reply = await orch.handle_input(text, channel=CHANNEL, session_id=session,
                                                    agent_override=agent if agent != "jarvis" else None)
            if not isinstance(reply, str) or nothing_sent(reply) or is_failed_turn_reply(agent, reply):
                work = self._over("failed", why="failed")
            else:
                work = self._over("done", text=sanitize_text(reply)[:MAX_ANSWER_CHARS])
        except asyncio.CancelledError:
            work = self._over("failed", why="stopped")
        except TimeoutError:
            work = self._over("failed", why="too_long")
        except Exception as exc:  # noqa: BLE001 - the peer hears "could not answer", the details stay here
            logger.warning("a peer's task was not answered (type=%s)", type(exc).__name__)
            work = self._over("failed", why="failed")
        self._settle(ident, {**work, "session": session, "agent": agent})

    def _settle(self, ident: str, work: dict) -> None:
        row = self._registry().row(ident)
        if row is None or row.get("cancelled"):
            return
        row = self._registry().note(ident, work=work)
        if row is not None:
            self._record("a2a_task_over", f"peer={row['peer_id']} task={ident} state={work['state']} "
                                          f"chars={len(work.get('text') or '')} by={work.get('by') or work.get('agent')}")

    def stop(self, ident: str) -> bool:
        work = self._running.get(ident)
        return bool(work is not None and work.cancel())

    # ── the owner's own hands ────────────────────────────────────────────────

    async def decide(self, ident: str, approve: bool, *, by: str = "admin") -> dict:
        """The owner's yes or no in the inbox. With a card it is the card that is decided, and the worker begins."""
        row = self._row(ident)
        state = self.outcome(row)["state"]
        if state == "failed" and approve and not row.get("taken"):
            self.begin(ident, str(row["view"]), (row.get("work") or {}).get("agent") or self._agent(row))
        elif row.get("taken") and state == "working" and not approve:
            self._registry().note(ident, status=INBOUND_REJECTED, work=None, decided_at=self._clock())
        elif state != "waiting":
            card = self._card(row)
            raise A2ATaskError("request_expired" if getattr(card, "status", "") == "expired" else "already_decided")
        elif self._card(row) is not None:
            from .autonomy.queue import TaskQueueError, decision_refusal

            try:
                await self._orch().autonomy.apply_decision(row["card"], "accept" if approve else "reject", decided_by=by)
            except TaskQueueError as exc:
                told = decision_refusal(exc)
                raise A2ATaskError(told["reason"] if told else "already_decided") from None
            if not approve:
                self._registry().decide(ident, False)
        else:
            self._registry().decide(ident, approve)
            if approve and self._orch() is not None:
                self.begin(ident, str(row["view"]), self._agent(row))
        return self._row(ident)

    async def take(self, ident: str) -> dict:
        """Put the task into a chat of the owner's, to work on it there. The chat is stored before anything else
        changes: a task whose chat cannot be stored still waits."""
        from .foreign_history import ForeignHistoryRefused
        from .session_import import restore_transcript

        row = self._row(ident)
        if not self._free(row):
            raise A2ATaskError("already_decided")
        store = self._orch().checkpoints
        # The time it came, not the time it is taken: the same task twice is then the same chat.
        came = datetime.fromtimestamp(row["received_at"], UTC).isoformat()
        raw = json.dumps({"schema_version": 2, "session_id": f"a2a-{ident}", "scope": "retained_current_history",
                          "redacted": True, "turn_count": 1,
                          "turns": [{"role": "user", "content": row["view"], "agent_id": None, "timestamp": came}],
                          "placement": {"title": f"Task from {self._registry().peer_name(row['peer_id'])}"[:100],
                                        "pinned": False, "archived": False}}, ensure_ascii=False)
        try:
            chat = await asyncio.to_thread(restore_transcript, store, raw, hashlib.sha256(raw.encode()).hexdigest())
        except ForeignHistoryRefused as exc:
            raise A2ATaskError(exc.reason, exc.status) from None
        row = self._registry().row(ident)                # as it is now: somebody may have decided meanwhile
        if row is not None and self._free(row) and (taken := self._hand_over(row, chat["session_id"])):
            return taken
        if not chat["existing"] and (row is None or row.get("taken") != chat["session_id"]):
            await asyncio.to_thread(store.delete_session_rows, chat["session_id"])
        raise A2ATaskError("already_decided")

    def _free(self, row: dict) -> bool:
        return not row.get("taken") and self.outcome(row)["state"] in ("waiting", "failed")

    def _hand_over(self, row: dict, session_id: str) -> dict | None:
        """Write that the task is in this chat and withdraw its card. None, and nothing changed, when the card was
        decided first."""
        from .autonomy.queue import TaskQueueError
        from .room_peers import withdraw_queued_task

        ident, registry = row["id"], self._registry()
        waits = row["status"] == INBOUND_PENDING and self._card(row) is not None
        taken = registry.note(ident, status=INBOUND_APPROVED, taken=session_id, work=None, told_at=None,
                              decided_at=self._clock())
        done = not waits
        try:
            done = done or withdraw_queued_task(self._orch().autonomy_queue, row["card"], "the owner answers it")
        except TaskQueueError:
            pass                                         # decided between the look and the withdrawal
        finally:
            if not done:
                registry.note(ident, **{key: row.get(key) for key in ("status", "taken", "work", "told_at", "decided_at")})
        return taken if done else None

    def answer(self, ident: str, text: str) -> dict:
        """Send the owner's own answer to a task that was taken."""
        row = self._row(ident)
        if not row.get("taken") or self.outcome(row)["state"] != "working":
            raise A2ATaskError("not_taken")
        text = sanitize_text(text.strip())
        if not text or len(text) > MAX_ANSWER_CHARS:
            raise A2ATaskError("bad_text", 400)
        self._settle(ident, self._over("done", text=text, by="owner"))
        return self._row(ident)

    def _record(self, action: str, preview: str) -> None:
        """One line in the signed audit log, never with the text."""
        audit = getattr(self._orch(), "audit", None)
        if audit is None:
            return
        from .security.types import SecurityEvent, SecurityEventType

        try:
            audit.log(SecurityEvent(event_type=SecurityEventType.AUDIT_LOG, timestamp=time.time(),
                                    content_preview=preview[:500], action_taken=action))
        except Exception:  # noqa: BLE001 - it already happened; the log says that its line is missing
            logger.warning("an A2A audit line could not be written (%s)", action)


def plain_text(row: dict) -> str:
    """The first words of a task for a title, without the frame around it."""
    body = str(row.get("view") or "").split("\n\n", 1)[-1]
    return body.rsplit("\n[end of the message", 1)[0]


__all__ = ["A2ATaskError", "A2ATasks", "KIND", "MAX_ANSWER_CHARS", "WHY"]
