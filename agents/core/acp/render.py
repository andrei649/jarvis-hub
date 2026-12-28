"""What the editor is shown (G11, H543/H544): tool-call cards, approval cards, the plan.

Everything here is projection. Nothing decides, approves or runs anything.

* A live tool call arrives from the hub as a bounded tool event (``event``, ``tool``,
  ``call_id``, ``status``, and for a file tool the file and its lines; no other argument and no
  result, the promise of ``observability.tool_events``) and becomes an ACP ``tool_call`` /
  ``tool_call_update`` with a kind the editor knows how to draw.
* An approval card the turn queued becomes the ``toolCall`` of a
  ``session/request_permission``: a file write is drawn as the real diff of the text it
  would leave on disk, a command as the exact command, anything else as its payload. The
  title says it too, and the diff comes first: that is all that some editors show beside
  their Accept key (CodeCompanion in Neovim).
* The session's checklist (Nerva's ``todo`` tool) becomes the editor's plan panel.

Text that came from the hub or the model is made safe for a UI first: control, format
(bidi, zero-width), separator, surrogate and private-use characters are removed, so a
card cannot reorder or hide what sits beside the Accept button. The line of a command marks
them instead (:func:`_command_line`).
"""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path, PurePosixPath
from typing import Any

MAX_TITLE_CHARS = 200
#: The title of a request. A command gets more: it is what the person says yes to.
MAX_REQUEST_CHARS, MAX_COMMAND_CHARS = 400, 1000
MAX_BLOCK_CHARS = 8000
MAX_DIFF_CHARS = 512 * 1024

_UNSAFE = {"Cc", "Cf", "Zl", "Zp", "Cs", "Co"}

#: ACP tool kinds by Nerva tool name (anything else is ``other``).
_KINDS = {
    "file_read": "read", "skill_view": "read",
    "file_list": "search", "file_search": "search", "web_search": "search",
    "session_search": "search", "search_memory": "search", "skills_list": "search",
    "file_write": "edit", "file_patch": "edit",
    "file_delete": "delete",
    "terminal_run": "execute", "process": "execute", "execute_code": "execute", "browser_run": "execute",
    "desktop_run": "execute", "skill_run": "execute", "outside_agent": "execute",
    "execute_code_run": "execute",
    "web_extract": "fetch", "vision_analyze": "read", "vision_analyze_cloud": "fetch",
    "todo": "think", "clarify": "think",
}
_STATUSES = {"requested": "pending", "running": "in_progress", "ok": "completed",
             "completed": "completed", "failed": "failed", "error": "failed"}


def has_unsafe(text: str) -> bool:
    return any(unicodedata.category(ch) in _UNSAFE for ch in text)


def safe_line(text: Any, width: int = MAX_TITLE_CHARS) -> str:
    """One line of UI text: unsafe characters removed, whitespace collapsed, bounded."""
    kept = [" " if unicodedata.category(ch) in _UNSAFE else ch for ch in str("" if text is None else text)]
    line = " ".join("".join(kept).split())
    return line if len(line) <= width else line[: width - 1] + "…"


def safe_block(text: Any, width: int = MAX_BLOCK_CHARS) -> str:
    """Multi-line UI text: each line made safe, newlines kept, bounded overall."""
    raw = str("" if text is None else text).replace("\r\n", "\n").replace("\r", "\n")
    lines = []
    for line in raw.split("\n"):
        lines.append("".join("" if unicodedata.category(ch) in _UNSAFE and ch != "\t" else ch
                             for ch in line))
    out = "\n".join(lines)
    return out if len(out) <= width else out[: width - 1] + "…"


def tool_kind(name: Any) -> str:
    name = str(name or "")
    if name.startswith("mcp__"):
        return "other"
    return _KINDS.get(name, "other")


def tool_title(name: Any) -> str:
    name = safe_line(name, 80) or "tool"
    if name.startswith("mcp__"):
        parts = name.split("__")
        if len(parts) >= 3:
            return f"MCP {parts[1]} · {'__'.join(parts[2:])}"
    return name.replace("_", " ")


def place_text(path: str, first: int | None, last: int | None) -> str:
    """``src/a.py:10-40``, as a compiler writes a place."""
    lines = "" if first is None else f":{first}" + (f"-{last}" if last is not None and last > first else "")
    room = MAX_TITLE_CHARS - 40
    return (path if len(path) <= room else "\u2026" + path[1 - room:]) + lines


def tool_status(event: dict[str, Any]) -> str:
    name = str(event.get("event") or "")
    if name == "tool_failed":
        return "failed"
    if name == "tool_result":
        status = str(event.get("status") or "")
        return "failed" if status in ("failed", "error", "refused") else "completed"
    if name == "tool_started":
        return "in_progress"
    return _STATUSES.get(str(event.get("status") or ""), "pending")


def prompt_usage(usage: Any) -> dict[str, int] | None:
    """The hub turn's measured token usage as ACP's prompt-response ``usage`` (H544), or
    None when the hub did not measure it (``usage_basis`` unknown: a null count). Counts
    only: no model, provider or price leaves the hub through this."""
    if not isinstance(usage, dict):
        return None
    tokens_in, tokens_out = usage.get("input_tokens"), usage.get("output_tokens")
    if type(tokens_in) is not int or type(tokens_out) is not int or tokens_in < 0 or tokens_out < 0:
        return None
    return {"inputTokens": tokens_in, "outputTokens": tokens_out, "totalTokens": tokens_in + tokens_out}


def text_block(text: str) -> dict[str, Any]:
    return {"type": "content", "content": {"type": "text", "text": text}}


def _args(card: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    payload = card.get("payload") if isinstance(card.get("payload"), dict) else {}
    tool = payload.get("tool") if isinstance(payload.get("tool"), str) else ""
    kind = str(card.get("kind") or "")
    if not tool and kind.startswith("toolrpc."):
        tool = kind[len("toolrpc."):]
    args = payload.get("args") if isinstance(payload.get("args"), dict) else {}
    return tool, args if args else payload


def card_target(card: dict[str, Any]) -> tuple[str, str | None, str | None]:
    """``(tool, path, new_text)`` for a file mutation card; path/new_text None otherwise. The
    text a ``file_patch`` leaves depends on the file, so there it is None (:func:`patch_args`)."""
    tool, args = _args(card)
    if tool in ("file_write", "file_delete", "file_patch"):
        path = args.get("path") if isinstance(args.get("path"), str) else None
        if tool == "file_patch":
            return tool, path, None
        if tool == "file_delete":
            return tool, path, ""
        content = args.get("content") if isinstance(args.get("content"), str) else None
        return tool, path, content
    return tool, None, None


def patch_args(card: dict[str, Any]) -> dict[str, Any]:
    """What a ``file_patch`` card would change."""
    return _args(card)[1]


#: What a ``terminal_run`` is asked with beside the command: where it runs, and for how long.
_COMMAND_FACTS = ("target", "cwd", "timeout", "background_minutes", "ready_port", "ready_path")


def _command_facts(args: dict[str, Any]) -> list[str]:
    return [f"{name}: {safe_line(args[name], 1024)}" for name in _COMMAND_FACTS if args.get(name) is not None]


def _command_line(command: str) -> str:
    """A command on one line, with nothing smoothed over: a new line, a tab, more than one blank
    and a hidden character each have a mark of their own."""
    marks = {"\n": " ⏎ ", "\t": "⇥"}
    line = "".join(marks.get(ch) or ("\ufffd" if unicodedata.category(ch) in _UNSAFE else ch)
                   for ch in re.sub(" {2,}", lambda blanks: "␣" * len(blanks[0]),
                                    command.replace("\r\n", "\n").replace("\r", "\n")))
    return line if len(line) <= MAX_COMMAND_CHARS else line[: MAX_COMMAND_CHARS - 1] + "…"


def _request_title(card: dict[str, Any], tool: str, args: dict[str, Any], irreversible: bool) -> str:
    """One line that says what is asked: the command, the file or the arguments themselves.
    A cut ends in ``…``; the whole text is in the request's body."""
    number, flag = f"#{card.get('id')}", "IRREVERSIBLE · " if irreversible else ""
    command = _command_text(args)
    if tool == "terminal_run" and command:
        return " · ".join([f"{flag}`{_command_line(command)}`", *_command_facts(args), f"request {number}"])
    path = card_target(card)[1]
    if path is not None:
        return safe_line(f"{flag}{number} {tool_title(tool)} {path}", MAX_REQUEST_CHARS)
    title = card.get("title") or tool or card.get("kind") or "action"
    asked = card.get("payload", {}).get("args") if isinstance(card.get("payload"), dict) else None
    if isinstance(asked, dict) and asked:
        title = f"{title} {json.dumps(asked, ensure_ascii=False, sort_keys=True, default=str)}"
    return safe_line(f"{flag}{number} {title}", MAX_REQUEST_CHARS)


def card_warnings(card: dict[str, Any], note: str | None) -> str:
    """What must be read before the answer and is not the diff: said in the chat above the
    request, because an editor that draws the diff may show nothing else of it."""
    from agents.core.autonomy.file_undo import undo_label

    said = []
    if not card.get("reversible") and undo_label(card, "reversible", "irreversible") == "irreversible":
        said.append("This cannot be undone.")
    risk = card.get("command_risk")
    if isinstance(risk, dict) and isinstance(risk.get("summary"), str):
        said.append("Risk: " + safe_line(risk["summary"], 600))
    if note:
        said.append(safe_line(note, 400))
    return " ".join(said)


def _command_text(args: dict[str, Any]) -> str | None:
    for key in ("command", "cmd", "argv", "code", "script"):
        if key in args:
            value = args[key]
            if isinstance(value, list):
                return " ".join(str(part) for part in value)
            return str(value)
    return None


def card_tool_call(card: dict[str, Any], *, diff: dict[str, Any] | None = None,
                   note: str | None = None) -> dict[str, Any]:
    """The ``toolCall`` of a ``session/request_permission`` for one approval card.

    *diff* is ``{"path", "oldText", "newText"}`` when the real before/after was drawn;
    *note* is one line of Nerva's own words shown above the content (why there is no diff,
    say)."""
    from agents.core.autonomy.dry_run import browser_request, code_request
    from agents.core.autonomy.file_undo import undo_label
    from agents.core.child_terminal import CARD, card_facts
    from agents.core.environments import terminal_sessions

    tool, args = _args(card)
    task_id = card.get("id")
    reversible = bool(card.get("reversible"))
    tier = safe_line(card.get("tier_name") or card.get("risk_tier") or "?", 24)
    label = undo_label(card, "reversible", "irreversible")
    title = _request_title(card, tool, args, not reversible and label == "irreversible")
    content: list[dict[str, Any]] = []
    locations: list[dict[str, Any]] = []
    if diff is not None:                # first: CodeCompanion draws a diff only from there
        content.append({"type": "diff", "path": diff["path"], "oldText": diff.get("oldText"),
                        "newText": diff["newText"]})
        locations.append({"path": diff["path"]})
    header = f"Approval #{task_id} · tier {tier} · {label}"
    origin = safe_line(card.get("origin") or "", 40)
    if origin:
        header += f" · origin {origin}"
    content.append(text_block(header))
    risk = card.get("command_risk")
    if isinstance(risk, dict) and isinstance(risk.get("summary"), str):
        content.append(text_block("Risk: " + safe_line(risk["summary"], 600)))
    if where := card_facts(card.get("payload")):             # H402
        content.append(text_block(f"Runs in: {safe_line(where[0], 1024)}\nBranch: {safe_line(where[1], 240)}\n{CARD}"))
    if line := terminal_sessions.card_facts(card.get("payload")):       # H138
        content.append(text_block(f"Terminal: {safe_line(line[0], 40)}\nTyped input: {line[1]}"))
    if note:
        content.append(text_block(safe_line(note, 400)))
    if diff is None:
        command, plan = _command_text(args), browser_request(card)
        if plan is not None:            # uncut: the card asks the owner to read every step
            content.append(text_block("```\n" + "\n".join(f"{name}: {text}" for name, text in plan) + "\n```"))
        elif (code := code_request(card)) is not None:         # H305: uncut too, and the code cannot end the block
            shown = "\n".join(f"{name}:\n{text}" if name == "code" else f"{name}: {text}" for name, text in code)
            fence = "`" * max(3, 1 + max(map(len, re.findall("`+", shown)), default=0))
            content.append(text_block(f"{fence}\n{safe_block(shown, len(shown))}\n{fence}"))
        elif command is not None:
            content.append(text_block("```\n" + safe_block(command) + "\n```"))
            if tool == "terminal_run" and (facts := _command_facts(args)):
                content.append(text_block("\n".join(facts)))
        elif args:
            try:
                shown = json.dumps(args, ensure_ascii=False, indent=2, sort_keys=True, default=str)
            except (TypeError, ValueError):
                shown = str(args)
            content.append(text_block("```json\n" + safe_block(shown) + "\n```"))
    payload = card.get("payload")
    if isinstance(payload, dict) and payload.get("privacy_note"):
        content.append(text_block("Privacy: " + safe_line(payload["privacy_note"], 600)))
    rollback = card.get("rollback")
    if isinstance(rollback, dict) and rollback.get("description"):
        content.append(text_block("Rollback: " + safe_line(rollback["description"], 400)))
    call: dict[str, Any] = {
        "toolCallId": f"approval-{task_id}",
        "title": title,
        "kind": "delete" if tool == "file_delete" else ("edit" if diff is not None else tool_kind(tool)),
        "status": "pending",
        "content": content,
    }
    if locations:
        call["locations"] = locations
    return call


def is_edit(card: dict[str, Any]) -> bool:
    return _args(card)[0] in ("file_write", "file_patch")


def new_problems(result: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    """``(text, locations)`` of the mistakes a file edit brought in (H564), from its result."""
    report = result.get("lsp_diagnostics")
    if not isinstance(report, dict) or not isinstance(report.get("path"), str) or not result.get("path"):
        return "", []
    rows = [(report["path"], row) for row in report.get("new") or []]
    rows += [(other["path"], row) for other in report.get("other_files") or [] for row in other["new"]]
    if not rows:
        return "", []
    # The report names files from the workspace's folder: the edited file, without its own name there.
    root = Path(result["path"]).parents[len(PurePosixPath(report["path"]).parts) - 1]
    lines = [f"- {safe_line(row['location'], 200)} {row['severity']}: {safe_line(row['message'], 200)}" for _, row in rows]
    return ("\n\nNew problems after this edit:\n" + "\n".join(lines),
            [{"path": str(root / name), "line": row["line"]} for name, row in rows])


def permission_options(card: dict[str, Any]) -> list[dict[str, Any]]:
    """The choices offered for one card. "Always" is offered only where the hub itself
    offers a reusable consent for this exact card (``consent_offer``) and the card is
    reversible: the editor never invents a standing permission the HUD would not."""
    options = [{"optionId": "accept", "name": "Accept", "kind": "allow_once"}]
    if consent_offer(card) is not None and card.get("reversible"):
        options.append({"optionId": "consent_session", "name": "Allow matching requests this session",
                        "kind": "allow_always"})
        options.append({"optionId": "consent_always", "name": "Always allow matching requests",
                        "kind": "allow_always"})
    options.append({"optionId": "reject", "name": "Reject", "kind": "reject_once"})
    return options


def consent_offer(card: dict[str, Any]) -> dict[str, Any] | None:
    offer = card.get("consent_offer")
    if (isinstance(offer, dict) and isinstance(offer.get("revision"), str)
            and len(offer["revision"]) == 64
            and all(ch in "0123456789abcdef" for ch in offer["revision"])):
        return offer
    return None


_PLAN_STATUS = {"pending": "pending", "in_progress": "in_progress", "completed": "completed"}


def plan_entries(todos: Any) -> list[dict[str, Any]]:
    """Nerva's checklist as ACP plan entries (cancelled items are left out)."""
    entries = []
    for item in todos if isinstance(todos, list) else []:
        if not isinstance(item, dict):
            continue
        status = _PLAN_STATUS.get(str(item.get("status") or ""))
        if status is None:
            continue
        entries.append({"content": safe_line(item.get("content"), 400), "priority": "medium",
                        "status": status})
        if len(entries) >= 100:
            break
    return entries


__all__ = [
    "card_target", "card_tool_call", "card_warnings", "consent_offer", "has_unsafe", "patch_args", "permission_options",
    "place_text", "plan_entries", "prompt_usage",
    "safe_block", "safe_line", "text_block", "tool_kind", "tool_status", "tool_title",
]
