"""Owner review and explicit placement of retained conversation branches."""

from __future__ import annotations

import argparse
import re
import uuid
from typing import Any

from agents.core.validation import is_valid_session_id

from .client import HubError, HubUnavailable

_REVISION = re.compile(r"[0-9a-f]{64}\Z")
_MAX_TURN = 1_000_000
_SOURCES = {"native", "nerva", "hermes", "codex", "claude"}


def register(verbs: Any) -> None:
    branch = verbs.add_parser("branch", help="review a session or fork through a selected retained turn (owner)",
                              description="Without mutation flags, review redacted retained text and its actual turn "
                                          "indices. A fork copies the whole conversation through the selected "
                                          "index, as it is stored, into an independent session; the original stays "
                                          "as it is. Permissions, approvals and jobs do not follow the copy, and "
                                          "imported history keeps its origin and limits.")
    branch.add_argument("session_id")
    branch.add_argument("--from-turn", type=int, help="review the page of messages that starts at this turn index")
    branch.add_argument("--through-turn", type=int, help="inclusive retained turn index to copy")
    branch.add_argument("--revision", help="exact 64-character revision from review")
    branch.add_argument("--request-id", help="stable UUID for safe identical retry")
    branch.add_argument("--project-id", help="optional Workshop project for the new copy")
    branch.add_argument("--json", action="store_true", default=argparse.SUPPRESS)

    move = verbs.add_parser("move", help="review or move/detach a whole conversation from a Workshop project (owner)",
                            description="Without mutation flags, review the conversation's project and affected "
                                        "members. A move changes placement for the entire original conversation "
                                        "lineage and can affect offline import undo. It does not copy or delete text.")
    move.add_argument("session_id")
    move.add_argument("--revision", help="exact 64-character revision from review")
    target = move.add_mutually_exclusive_group()
    target.add_argument("--project-id", help="target Workshop project")
    target.add_argument("--detach", action="store_true", help="remove project placement")
    move.add_argument("--json", action="store_true", default=argparse.SUPPRESS)


def _project_review(raw: Any, session_id: str) -> dict:
    invalid = ValueError("Invalid session branch review received from hub")
    if (not isinstance(raw, dict) or raw.get("session_id") != session_id
            or not isinstance(raw.get("revision"), str)
            or not _REVISION.fullmatch(raw["revision"])
            or raw.get("source") not in _SOURCES or "project_id" not in raw
            or "branch_from" not in raw
            or (raw.get("project_id") is not None and not is_valid_session_id(raw["project_id"]))
            or not isinstance(raw.get("projects"), list)
            or not isinstance(raw.get("members"), list)
            or not isinstance(raw.get("turns"), list) or len(raw["turns"]) > 100):
        raise invalid
    projects = []
    for row in raw["projects"]:
        if (not isinstance(row, dict) or not is_valid_session_id(row.get("id"))
                or not isinstance(row.get("title"), str)):
            raise invalid
        projects.append({"id": row["id"], "title": row["title"]})
    members = []
    for row in raw["members"]:
        if (not isinstance(row, dict) or not is_valid_session_id(row.get("session_id"))
                or "project_id" not in row
                or (row["project_id"] is not None and not is_valid_session_id(row["project_id"]))):
            raise invalid
        members.append({"session_id": row["session_id"], "project_id": row["project_id"]})
    turns = []
    for row in raw["turns"]:
        if (not isinstance(row, dict) or type(row.get("turn")) is not int or row["turn"] < 0
                or row.get("role") not in ("user", "assistant")
                or not isinstance(row.get("content"), str)
                or not isinstance(row.get("timestamp"), str)
                or "agent_id" not in row
                or (row["agent_id"] is not None and not isinstance(row["agent_id"], str))):
            raise invalid
        turn = {key: row[key] for key in ("turn", "role", "content", "agent_id", "timestamp")}
        turn.update({key: row[key] for key in ("images", "tools") if type(row.get(key)) is int and row[key] > 0})
        turns.append(turn)
    pages = {key: raw[key] for key in ("earlier_turns", "next_turn") if key in raw}
    if any(type(value) is not int or value < 1 for value in pages.values()):
        raise invalid
    if raw.get("incomplete") is True:
        pages["incomplete"] = True
    branch = raw.get("branch_from")
    if branch is not None:
        if (not isinstance(branch, dict) or not is_valid_session_id(branch.get("session_id"))
                or type(branch.get("through_turn")) is not int or branch["through_turn"] < 0
                or branch.get("source") not in _SOURCES):
            raise invalid
        branch = {key: branch[key] for key in ("session_id", "through_turn", "source")}
    return {"session_id": session_id, "revision": raw["revision"], "source": raw["source"],
            "project_id": raw["project_id"], "projects": projects, "members": members,
            "turns": turns, "branch_from": branch, **pages}


def _receipt(raw: Any, ns: argparse.Namespace) -> dict:
    invalid = ValueError("Could not confirm session change")
    if not isinstance(raw, dict):
        raise invalid
    if ns.session_action == "branch":
        target = ns.project_id
        if (not is_valid_session_id(raw.get("session_id")) or raw["session_id"] == ns.session_id
                or raw.get("source_session_id") != ns.session_id
                or type(raw.get("through_turn")) is not int or raw["through_turn"] != ns.through_turn
                or raw.get("project_id") != target
                or type(raw.get("turn_count")) is not int or not 1 <= raw["turn_count"] <= ns.through_turn + 1
                or type(raw.get("existing")) is not bool):
            raise invalid
        return {key: raw[key] for key in ("session_id", "source_session_id", "through_turn",
                                          "project_id", "turn_count", "existing")}
    target = ns.project_id if ns.project_id is not None else None
    if (raw.get("session_id") != ns.session_id or raw.get("project_id") != target
            or type(raw.get("moved")) is not int or raw["moved"] < 1):
        raise invalid
    return {key: raw[key] for key in ("session_id", "project_id", "moved")}


def _valid_uuid(value: str) -> bool:
    try:
        return str(uuid.UUID(value)) == value
    except (ValueError, AttributeError):
        return False


def run(ns: argparse.Namespace, ctx: Any) -> int:
    # Import here to avoid a circular import at parser construction time.
    from .nerva import EXIT_FAILED, EXIT_NO_HUB, EXIT_OK, EXIT_USAGE, not_let_in
    from .session_history import display_text

    if not is_valid_session_id(ns.session_id):
        ctx.err.write("Invalid session identifier.\n")
        return EXIT_USAGE
    if ns.session_action == "branch":
        mutation = any(value is not None for value in (ns.through_turn, ns.revision, ns.request_id, ns.project_id))
        valid = (not mutation or (type(ns.through_turn) is int and ns.through_turn >= 0
                 and isinstance(ns.revision, str) and _REVISION.fullmatch(ns.revision)
                 and isinstance(ns.request_id, str) and _valid_uuid(ns.request_id)
                 and (ns.project_id is None or is_valid_session_id(ns.project_id))))
        if ns.from_turn is not None and (mutation or not 0 <= ns.from_turn <= _MAX_TURN):
            ctx.err.write("--from-turn is a turn index from 0 up, for a review only.\n")
            return EXIT_USAGE
    else:
        mutation = ns.revision is not None or ns.project_id is not None or ns.detach
        valid = (not mutation or (isinstance(ns.revision, str) and _REVISION.fullmatch(ns.revision)
                 and (ns.detach or (ns.project_id is not None and is_valid_session_id(ns.project_id)))))
    if not valid:
        ctx.err.write("Review first; mutation requires its revision and an explicit valid target"
                      + (", turn and request UUID" if ns.session_action == "branch" else "") + ".\n")
        return EXIT_USAGE
    path = f"/sessions/{ns.session_id}/branch"
    try:
        if not mutation:
            page = getattr(ns, "from_turn", None)
            document = _project_review(ctx.client().get(path if page is None else f"{path}?from_turn={page}"),
                                       ns.session_id)
        elif ns.session_action == "branch":
            body = {"revision": ns.revision, "through_turn": ns.through_turn,
                    "project_id": ns.project_id, "request_id": ns.request_id}
            document = _receipt(ctx.client().post(path, body), ns)
        else:
            body = {"revision": ns.revision, "project_id": ns.project_id}
            document = _receipt(ctx.client().request("PUT", f"/sessions/{ns.session_id}/project", body), ns)
    except HubUnavailable:
        ctx.err.write("Session branch hub unavailable; a requested change may have applied; review before retry.\n")
        return EXIT_NO_HUB
    except HubError as exc:
        if exc.status in (401, 403):
            return not_let_in(ctx, exc, "Session branch request refused.")
        ctx.err.write("Session branch request refused; review current placement and revision.\n")
        return EXIT_FAILED
    except (ValueError, TypeError, RecursionError):
        ctx.err.write("Could not confirm session branch response; a requested change may have applied; review before retry.\n")
        return EXIT_FAILED
    if ns.json:
        ctx.dump(document)
    elif not mutation:
        ctx.say(f"Session {ns.session_id} · {document['source']} · revision {document['revision']}")
        ctx.say(f"Current project: {document['project_id'] or '(detached)'}")
        ctx.say("Projects: " + (", ".join(f"{display_text(row['title'])} ({row['id']})"
                                         for row in document["projects"])
                                or "(none)"))
        ctx.say("Affected members: " + (", ".join(f"{row['session_id']} ({row['project_id'] or 'detached'})"
                                                    for row in document["members"]) or "(none)"))
        if ns.session_action == "branch":
            ctx.say("Retained user/assistant turns (choose an inclusive turn index):")
            if "earlier_turns" in document:
                first = document["turns"][0]["turn"] if document["turns"] else 0
                ctx.say(f"{document['earlier_turns']} earlier messages are not on this page; "
                        f"see them with --from-turn {max(0, first - 100)}. A fork copies them too.")
            for turn in document["turns"]:
                beside = "".join(f" · {turn[key]} {word}{'' if turn[key] == 1 else 's'}"
                                 for key, word in (("images", "image"), ("tools", "tool call")) if key in turn)
                ctx.say(f"[{turn['turn']}] {turn['role']} · {display_text(turn['timestamp'])}{beside}\n"
                        f"{display_text(turn['content'])}")
            if "next_turn" in document:
                ctx.say(f"Later messages: --from-turn {document['next_turn']}.")
            if document.get("incomplete"):
                ctx.say("Some of this conversation's oldest messages are no longer kept; a fork cannot hold them.")
            ctx.say("Secrets are masked here. A fork is an independent copy of the whole conversation through the "
                    "chosen turn, as it is stored: unmasked text, times, agents, tool and usage records. The "
                    "pictures themselves, permissions, approvals and jobs stay with the original, which does not "
                    "change. Imported history keeps its origin and limits.")
        else:
            ctx.say("Moving or detaching changes placement for the whole original conversation and may affect "
                    "offline import undo.")
    elif ns.session_action == "branch":
        ctx.say(f"{'Existing' if document['existing'] else 'Created'} branch {document['session_id']} "
                f"through turn {document['through_turn']} ({document['turn_count']} retained turns). "
                f"Project at creation: {document['project_id'] or '(unfiled)'}.")
    else:
        ctx.say(f"Moved {document['moved']} conversation members to {document['project_id'] or '(detached)'}.")
    return EXIT_OK
