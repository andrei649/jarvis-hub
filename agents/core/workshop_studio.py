"""workshop_studio.py — Nerva Visual Workshop ("Beyond-Chat" Spatial AI Workbench).

Combines the strongest collaboration primitives across modern AI workspaces into
one local-first, governed spatial workbench:
* Persistent Boards / Spaces with Goal, Instructions, Context Lens chips, and
  Style Presets (`architect`, `visual`, `concise`, `audit`, `custom`).
* Multi-kind versioned Cards (`diagram`, `data`, `markdown`, `code`, `checklist`,
  `note`) arranged on a spatial pinboard with explicit dependency links.
* Side-by-side & unified version diffs (`v1 .. vN`) with non-destructive rollback.
* Google-Docs / Antigravity-style inline margin comments anchored to lines or
  diagram nodes, compiled into targeted AI refinement turns.
"""

from __future__ import annotations

import difflib
import json
import logging
import os
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from agents.core.paths import data_path

logger = logging.getLogger("jarvis.workshop_studio")

CARD_KINDS = ("diagram", "data", "markdown", "code", "checklist", "note")
CONTEXT_REF_KINDS = ("vault", "file", "skill", "session")

STYLE_PRESETS: dict[str, dict[str, str]] = {
    "architect": {
        "id": "architect",
        "label_en": "Systems Architect",
        "label_ro": "Arhitect de sistem",
        "directive": (
            "Respond as a principal systems architect: make invariants, boundaries, "
            "data flow, failure modes, and concrete trade-offs explicit."
        ),
    },
    "visual": {
        "id": "visual",
        "label_en": "Visual-First",
        "label_ro": "Vizual în prim-plan",
        "directive": (
            "Prefer visual structures over prose walls: emit clean flowchart syntax "
            "(graph TD / LR), structured KPI tables, or scannable checklists."
        ),
    },
    "concise": {
        "id": "concise",
        "label_en": "Concise Executive",
        "label_ro": "Executiv concis",
        "directive": (
            "Keep output razor-sharp: lead with the decision, limit to essential bullets, "
            "and omit boilerplate."
        ),
    },
    "audit": {
        "id": "audit",
        "label_en": "Critical Audit",
        "label_ro": "Audit critic",
        "directive": (
            "Act as an adversarial reviewer: surface security boundaries, edge cases, "
            "unverified assumptions, and concrete mitigations."
        ),
    },
    "custom": {
        "id": "custom",
        "label_en": "Custom Voice",
        "label_ro": "Stil personalizat",
        "directive": "Follow the board's custom instructions faithfully.",
    },
}

MAX_BOARDS = 50
MAX_CARDS_PER_BOARD = 60
MAX_VERSIONS_PER_CARD = 50
MAX_COMMENTS_PER_CARD = 100
MAX_LINKS_PER_BOARD = 120
MAX_CONTENT_CHARS = 64_000


def _clean_str(value: Any, *, max_len: int = 500, default: str = "") -> str:
    if not isinstance(value, str):
        return default
    return value.strip()[:max_len]


def _clean_content(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return value[:MAX_CONTENT_CHARS]


def _starter_board(now: float) -> dict[str, Any]:
    c_diag = "card-arch-flow"
    c_data = "card-ai-matrix"
    c_spec = "card-workbench-spec"
    c_todo = "card-launch-check"
    return {
        "id": "board-nerva-workbench",
        "title": "Nerva Beyond-Chat Workbench",
        "goal": "Design and verify visual AI co-creation workflows that go beyond linear chat threads.",
        "instructions": "Keep diagrams deterministic, local-first, and governed by the Action Kernel.",
        "style_preset": "visual",
        "context_refs": [
            {"kind": "vault", "ref": "architecture/hud-v2-ledger", "label": "HUD v2 Ledger Contract"},
            {"kind": "file", "ref": "agents/core/workshop_studio.py", "label": "workshop_studio.py"},
            {"kind": "skill", "ref": "file_patch", "label": "H304 Multi-Hunk Patch"},
        ],
        "cards": [
            {
                "id": c_diag,
                "kind": "diagram",
                "title": "Governed Visual Co-Creation Loop",
                "col_span": 1,
                "pinned": True,
                "versions": [
                    {
                        "version": 1,
                        "content": (
                            "graph LR\n"
                            "  Owner[Owner Intent & Context Lens] --> Board[Spatial Workshop Board]\n"
                            "  Board -->|Margin Comments| Compiler[Refinement Compiler]\n"
                            "  Compiler -->|Style Preset| Agent[Local / Hybrid Agent]\n"
                            "  Agent -->|Governed Diff| Version[Card vN+1 & H011 Checkpoint]\n"
                            "  Version --> Owner"
                        ),
                        "author": "owner",
                        "summary": "Initial architecture topology",
                        "created_at": now,
                    }
                ],
                "comments": [
                    {
                        "id": "cmt-starter-1",
                        "anchor": "Compiler",
                        "text": "Ensure unresolved inline margin comments are bundled automatically.",
                        "author": "owner",
                        "resolved": False,
                        "created_at": now,
                    }
                ],
            },
            {
                "id": c_data,
                "kind": "data",
                "title": "AI Workspace Capability Index",
                "col_span": 1,
                "pinned": True,
                "versions": [
                    {
                        "version": 1,
                        "content": json.dumps(
                            [
                                {"Platform": "Nerva Workshop", "VisualScore": 96, "Governance": 98, "LocalFirst": 100},
                                {"Platform": "Antigravity", "VisualScore": 91, "Governance": 92, "LocalFirst": 80},
                                {"Platform": "Claude Artifacts", "VisualScore": 86, "Governance": 78, "LocalFirst": 25},
                                {"Platform": "ChatGPT Canvas", "VisualScore": 84, "Governance": 75, "LocalFirst": 20},
                                {"Platform": "Hermes Agent", "VisualScore": 64, "Governance": 88, "LocalFirst": 95},
                                {"Platform": "OpenClaw", "VisualScore": 72, "Governance": 70, "LocalFirst": 90},
                            ],
                            indent=2,
                        ),
                        "author": "owner",
                        "summary": "Comparative workspace index",
                        "created_at": now,
                    }
                ],
                "comments": [],
            },
            {
                "id": c_spec,
                "kind": "markdown",
                "title": "Workspace Design Principles",
                "col_span": 1,
                "pinned": False,
                "versions": [
                    {
                        "version": 1,
                        "content": (
                            "### Beyond Linear Chat\n"
                            "1. **Spatial Permanence:** Ideas live on persistent multi-card boards, not buried 80 messages up.\n"
                            "2. **Targeted Margin Review:** Attach comments to specific nodes or lines, then refine in one turn.\n"
                            "3. **Verifiable Diffs:** Every edit records an immutable card version (`v1..vN`) alongside `H011` file checkpoints."
                        ),
                        "author": "owner",
                        "summary": "Core principles",
                        "created_at": now,
                    }
                ],
                "comments": [],
            },
            {
                "id": c_todo,
                "kind": "checklist",
                "title": "Release Verification Checklist",
                "col_span": 1,
                "pinned": False,
                "versions": [
                    {
                        "version": 1,
                        "content": (
                            "- [x] Pure-SVG flowchart & dependency curve rendering (zero iframe)\n"
                            "- [x] Interactive KPI table + SVG bar/line chart lens\n"
                            "- [x] Side-by-side version diff scrubber & 1-click rollback\n"
                            "- [ ] Run final owner refinement pass on live board"
                        ),
                        "author": "owner",
                        "summary": "Verification gates",
                        "created_at": now,
                    }
                ],
                "comments": [],
            },
        ],
        "links": [
            {"id": "lnk-1", "from_card_id": c_diag, "to_card_id": c_spec, "label": "governs"},
            {"id": "lnk-2", "from_card_id": c_data, "to_card_id": c_todo, "label": "validates"},
        ],
        "created_at": now,
        "updated_at": now,
    }


def compute_structured_diff(old_text: str, new_text: str, *, from_label: str = "v1", to_label: str = "v2") -> dict[str, Any]:
    """Build both unified diff text and side-by-side aligned rows."""
    old_lines = (old_text or "").splitlines()
    new_lines = (new_text or "").splitlines()
    unified = "\n".join(
        difflib.unified_diff(old_lines, new_lines, fromfile=from_label, tofile=to_label, lineterm="")
    )
    matcher = difflib.SequenceMatcher(a=old_lines, b=new_lines)
    rows: list[dict[str, Any]] = []
    added = 0
    removed = 0
    unchanged = 0
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for offset in range(i2 - i1):
                unchanged += 1
                rows.append({
                    "kind": "equal",
                    "left_line": i1 + offset + 1,
                    "right_line": j1 + offset + 1,
                    "left_text": old_lines[i1 + offset],
                    "right_text": new_lines[j1 + offset],
                })
        elif tag == "delete":
            for idx in range(i1, i2):
                removed += 1
                rows.append({
                    "kind": "del",
                    "left_line": idx + 1,
                    "right_line": None,
                    "left_text": old_lines[idx],
                    "right_text": "",
                })
        elif tag == "insert":
            for jdx in range(j1, j2):
                added += 1
                rows.append({
                    "kind": "add",
                    "left_line": None,
                    "right_line": jdx + 1,
                    "left_text": "",
                    "right_text": new_lines[jdx],
                })
        elif tag == "replace":
            span = max(i2 - i1, j2 - j1)
            for k in range(span):
                has_l = (i1 + k) < i2
                has_r = (j1 + k) < j2
                if has_l:
                    removed += 1
                if has_r:
                    added += 1
                rows.append({
                    "kind": "change",
                    "left_line": (i1 + k + 1) if has_l else None,
                    "right_line": (j1 + k + 1) if has_r else None,
                    "left_text": old_lines[i1 + k] if has_l else "",
                    "right_text": new_lines[j1 + k] if has_r else "",
                })
    return {
        "from_label": from_label,
        "to_label": to_label,
        "unified": unified,
        "rows": rows[:1000],
        "stats": {"added": added, "removed": removed, "unchanged": unchanged},
    }


class WorkshopStudioError(ValueError):
    def __init__(self, reason: str, status_code: int = 400) -> None:
        super().__init__(reason)
        self.reason = reason
        self.status_code = status_code


class WorkshopStudioStore:
    """Thread-safe persistent JSON store for Nerva Visual Workshop boards."""

    def __init__(self, path: Path | str | None = None, *, seed_default: bool = True) -> None:
        self._path = Path(path) if path is not None else Path(data_path("workshop_studio", "boards.json"))
        self._lock = threading.Lock()
        self._seed_default = seed_default

    @property
    def path(self) -> Path:
        return self._path

    def _load_unlocked(self) -> dict[str, Any]:
        if not self._path.is_file():
            if self._seed_default:
                state = {"boards": [_starter_board(time.time())]}
                self._save_unlocked(state)
                return state
            return {"boards": []}
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("boards"), list):
                return raw
        except (OSError, ValueError) as exc:
            logger.warning("Failed to parse workshop studio state at %s: %s", self._path, exc)
        return {"boards": []}

    def _save_unlocked(self, state: dict[str, Any]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_suffix(f".{uuid.uuid4().hex[:8]}.tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(state, ensure_ascii=False, indent=2))
            os.replace(str(tmp), str(self._path))
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise

    @staticmethod
    def _board_summary(board: dict[str, Any]) -> dict[str, Any]:
        cards = board.get("cards") or []
        open_comments = sum(
            1
            for c in cards
            for cmt in (c.get("comments") or [])
            if not cmt.get("resolved")
        )
        return {
            "id": board["id"],
            "title": board["title"],
            "goal": board.get("goal", ""),
            "style_preset": board.get("style_preset", "architect"),
            "card_count": len(cards),
            "link_count": len(board.get("links") or []),
            "context_count": len(board.get("context_refs") or []),
            "open_comments": open_comments,
            "updated_at": board.get("updated_at", 0.0),
        }

    def list_boards(self) -> list[dict[str, Any]]:
        with self._lock:
            state = self._load_unlocked()
            boards = sorted(
                state["boards"], key=lambda b: float(b.get("updated_at") or 0.0), reverse=True
            )
            return [self._board_summary(b) for b in boards]

    def get_board(self, board_id: str) -> dict[str, Any]:
        with self._lock:
            state = self._load_unlocked()
            for board in state["boards"]:
                if board.get("id") == board_id:
                    out = json.loads(json.dumps(board))
                    out["markdown_export"] = self._render_markdown(out)
                    return out
        raise WorkshopStudioError("board_not_found", 404)

    def create_board(
        self,
        *,
        title: str,
        goal: str = "",
        instructions: str = "",
        style_preset: str = "architect",
        context_refs: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        clean_title = _clean_str(title, max_len=140)
        if not clean_title:
            raise WorkshopStudioError("title_required", 400)
        preset = style_preset if style_preset in STYLE_PRESETS else "architect"
        refs = self._sanitize_context_refs(context_refs or [])
        now = time.time()
        with self._lock:
            state = self._load_unlocked()
            if len(state["boards"]) >= MAX_BOARDS:
                raise WorkshopStudioError("board_limit_reached", 409)
            board = {
                "id": f"board-{uuid.uuid4().hex[:10]}",
                "title": clean_title,
                "goal": _clean_str(goal, max_len=600),
                "instructions": _clean_str(instructions, max_len=2000),
                "style_preset": preset,
                "context_refs": refs,
                "cards": [],
                "links": [],
                "created_at": now,
                "updated_at": now,
            }
            state["boards"].insert(0, board)
            self._save_unlocked(state)
            out = json.loads(json.dumps(board))
            out["markdown_export"] = self._render_markdown(out)
            return out

    def update_board(self, board_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            state = self._load_unlocked()
            board = self._find_board_unlocked(state, board_id)
            if "title" in patch:
                t = _clean_str(patch.get("title"), max_len=140)
                if not t:
                    raise WorkshopStudioError("title_required", 400)
                board["title"] = t
            if "goal" in patch:
                board["goal"] = _clean_str(patch.get("goal"), max_len=600)
            if "instructions" in patch:
                board["instructions"] = _clean_str(patch.get("instructions"), max_len=2000)
            if "style_preset" in patch:
                sp = str(patch.get("style_preset") or "")
                if sp not in STYLE_PRESETS:
                    raise WorkshopStudioError("invalid_style_preset", 400)
                board["style_preset"] = sp
            if "context_refs" in patch and isinstance(patch["context_refs"], list):
                board["context_refs"] = self._sanitize_context_refs(patch["context_refs"])
            if "links" in patch and isinstance(patch["links"], list):
                card_ids = {c["id"] for c in board.get("cards") or []}
                board["links"] = self._sanitize_links(patch["links"], card_ids)
            board["updated_at"] = time.time()
            self._save_unlocked(state)
            out = json.loads(json.dumps(board))
            out["markdown_export"] = self._render_markdown(out)
            return out

    def delete_board(self, board_id: str) -> dict[str, Any]:
        with self._lock:
            state = self._load_unlocked()
            before = len(state["boards"])
            state["boards"] = [b for b in state["boards"] if b.get("id") != board_id]
            if len(state["boards"]) == before:
                raise WorkshopStudioError("board_not_found", 404)
            # If deleting the last board, keep an empty list rather than re-seeding
            self._save_unlocked(state)
            return {"ok": True, "deleted": board_id}

    def add_card(
        self,
        board_id: str,
        *,
        title: str,
        kind: str = "markdown",
        content: str = "",
        col_span: int = 1,
        pinned: bool = False,
        author: str = "owner",
        summary: str = "Initial version",
        link_from_card_id: str | None = None,
        link_label: str = "derives",
    ) -> dict[str, Any]:
        if kind not in CARD_KINDS:
            raise WorkshopStudioError("invalid_card_kind", 400)
        clean_title = _clean_str(title, max_len=140)
        if not clean_title:
            raise WorkshopStudioError("card_title_required", 400)
        now = time.time()
        with self._lock:
            state = self._load_unlocked()
            board = self._find_board_unlocked(state, board_id)
            cards = board.setdefault("cards", [])
            if len(cards) >= MAX_CARDS_PER_BOARD:
                raise WorkshopStudioError("card_limit_reached", 409)
            card = {
                "id": f"card-{uuid.uuid4().hex[:10]}",
                "kind": kind,
                "title": clean_title,
                "col_span": 2 if col_span == 2 else 1,
                "pinned": bool(pinned),
                "versions": [
                    {
                        "version": 1,
                        "content": _clean_content(content),
                        "author": _clean_str(author, max_len=80, default="owner"),
                        "summary": _clean_str(summary, max_len=200, default="Initial version"),
                        "created_at": now,
                    }
                ],
                "comments": [],
            }
            cards.append(card)
            if link_from_card_id and any(c["id"] == link_from_card_id for c in cards):
                links = board.setdefault("links", [])
                if len(links) < MAX_LINKS_PER_BOARD:
                    links.append({
                        "id": f"lnk-{uuid.uuid4().hex[:8]}",
                        "from_card_id": link_from_card_id,
                        "to_card_id": card["id"],
                        "label": _clean_str(link_label, max_len=60, default="derives"),
                    })
            board["updated_at"] = now
            self._save_unlocked(state)
            return json.loads(json.dumps(card))

    def update_card(self, board_id: str, card_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            state = self._load_unlocked()
            board = self._find_board_unlocked(state, board_id)
            card = self._find_card_unlocked(board, card_id)
            if "title" in patch:
                t = _clean_str(patch.get("title"), max_len=140)
                if not t:
                    raise WorkshopStudioError("card_title_required", 400)
                card["title"] = t
            if "kind" in patch:
                k = str(patch.get("kind") or "")
                if k not in CARD_KINDS:
                    raise WorkshopStudioError("invalid_card_kind", 400)
                card["kind"] = k
            if "col_span" in patch:
                card["col_span"] = 2 if patch.get("col_span") == 2 else 1
            if "pinned" in patch:
                card["pinned"] = bool(patch.get("pinned"))

            rollback_v = patch.get("rollback_to_version")
            if rollback_v is not None:
                target_ver = next(
                    (v for v in card["versions"] if v["version"] == int(rollback_v)),
                    None,
                )
                if target_ver is None:
                    raise WorkshopStudioError("version_not_found", 404)
                next_num = card["versions"][-1]["version"] + 1
                card["versions"].append({
                    "version": next_num,
                    "content": target_ver["content"],
                    "author": _clean_str(patch.get("author"), max_len=80, default="owner"),
                    "summary": f"Rolled back to v{target_ver['version']}",
                    "created_at": now,
                })
            elif "content" in patch:
                new_content = _clean_content(patch.get("content"))
                latest = card["versions"][-1]["content"] if card["versions"] else ""
                if new_content != latest or patch.get("force_version"):
                    next_num = (card["versions"][-1]["version"] + 1) if card["versions"] else 1
                    card["versions"].append({
                        "version": next_num,
                        "content": new_content,
                        "author": _clean_str(patch.get("author"), max_len=80, default="owner"),
                        "summary": _clean_str(patch.get("summary"), max_len=200, default=f"Revision v{next_num}"),
                        "created_at": now,
                    })
                    if len(card["versions"]) > MAX_VERSIONS_PER_CARD:
                        card["versions"] = card["versions"][-MAX_VERSIONS_PER_CARD:]

            if patch.get("resolve_open_comments"):
                for cmt in card.get("comments") or []:
                    cmt["resolved"] = True

            board["updated_at"] = now
            self._save_unlocked(state)
            return json.loads(json.dumps(card))

    def delete_card(self, board_id: str, card_id: str) -> dict[str, Any]:
        with self._lock:
            state = self._load_unlocked()
            board = self._find_board_unlocked(state, board_id)
            before = len(board.get("cards") or [])
            board["cards"] = [c for c in (board.get("cards") or []) if c.get("id") != card_id]
            if len(board["cards"]) == before:
                raise WorkshopStudioError("card_not_found", 404)
            board["links"] = [
                lnk
                for lnk in (board.get("links") or [])
                if lnk.get("from_card_id") != card_id and lnk.get("to_card_id") != card_id
            ]
            board["updated_at"] = time.time()
            self._save_unlocked(state)
            return {"ok": True, "deleted": card_id}

    def mutate_comment(self, board_id: str, card_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            state = self._load_unlocked()
            board = self._find_board_unlocked(state, board_id)
            card = self._find_card_unlocked(board, card_id)
            comments = card.setdefault("comments", [])

            resolve_id = payload.get("resolve_comment_id")
            if resolve_id:
                for cmt in comments:
                    if cmt.get("id") == resolve_id:
                        cmt["resolved"] = bool(payload.get("resolved", True))
                        board["updated_at"] = now
                        self._save_unlocked(state)
                        return json.loads(json.dumps(card))
                raise WorkshopStudioError("comment_not_found", 404)

            text = _clean_str(payload.get("text"), max_len=1000)
            if not text:
                raise WorkshopStudioError("comment_text_required", 400)
            if len(comments) >= MAX_COMMENTS_PER_CARD:
                raise WorkshopStudioError("comment_limit_reached", 409)
            comments.append({
                "id": f"cmt-{uuid.uuid4().hex[:8]}",
                "anchor": _clean_str(payload.get("anchor"), max_len=120, default="general"),
                "text": text,
                "author": _clean_str(payload.get("author"), max_len=80, default="owner"),
                "resolved": False,
                "created_at": now,
            })
            board["updated_at"] = now
            self._save_unlocked(state)
            return json.loads(json.dumps(card))

    def diff_card_versions(
        self,
        board_id: str,
        card_id: str,
        *,
        from_v: int | None = None,
        to_v: int | None = None,
    ) -> dict[str, Any]:
        board = self.get_board(board_id)
        card = next((c for c in board["cards"] if c["id"] == card_id), None)
        if card is None:
            raise WorkshopStudioError("card_not_found", 404)
        versions = card.get("versions") or []
        if not versions:
            raise WorkshopStudioError("no_versions", 404)
        v_map = {int(v["version"]): v for v in versions}
        resolved_to = int(to_v) if to_v is not None else int(versions[-1]["version"])
        resolved_from = (
            int(from_v)
            if from_v is not None
            else (int(versions[-2]["version"]) if len(versions) >= 2 else int(versions[0]["version"]))
        )
        if resolved_from not in v_map or resolved_to not in v_map:
            raise WorkshopStudioError("version_not_found", 404)
        diff = compute_structured_diff(
            v_map[resolved_from]["content"],
            v_map[resolved_to]["content"],
            from_label=f"v{resolved_from}",
            to_label=f"v{resolved_to}",
        )
        diff["card_id"] = card_id
        diff["from_version"] = resolved_from
        diff["to_version"] = resolved_to
        return diff

    def compile_refinement_prompt(
        self,
        board_id: str,
        *,
        instruction: str,
        card_id: str | None = None,
        target_kind: str | None = None,
    ) -> dict[str, Any]:
        board = self.get_board(board_id)
        preset = STYLE_PRESETS.get(board.get("style_preset", "architect"), STYLE_PRESETS["architect"])
        card = next((c for c in board["cards"] if c["id"] == card_id), None) if card_id else None
        kind = target_kind if target_kind in CARD_KINDS else (card["kind"] if card else "markdown")

        parts = [
            f"[Nerva Visual Workshop · Board: {board['title']}]",
            f"Style Preset ({preset['label_en']}): {preset['directive']}",
        ]
        if board.get("goal"):
            parts.append(f"Board Goal: {board['goal']}")
        if board.get("instructions"):
            parts.append(f"Board Instructions: {board['instructions']}")
        refs = board.get("context_refs") or []
        if refs:
            ref_lines = [f"- [{r['kind']}] {r['label']} ({r['ref']})" for r in refs]
            parts.append("Attached Context Lens:\n" + "\n".join(ref_lines))

        open_comments: list[dict[str, Any]] = []
        current_content = ""
        if card is not None:
            latest = card["versions"][-1] if card.get("versions") else {"version": 1, "content": ""}
            current_content = latest["content"]
            parts.append(
                f"\nTarget Card: {card['title']} (kind={card['kind']}, current=v{latest['version']})\n"
                f"--- CURRENT CARD CONTENT ---\n{current_content}\n--- END CARD CONTENT ---"
            )
            open_comments = [c for c in (card.get("comments") or []) if not c.get("resolved")]
            if open_comments:
                cmt_lines = [f"- [Anchor: {c['anchor']}] {c['text']}" for c in open_comments]
                parts.append("Unresolved Margin Review Comments to address:\n" + "\n".join(cmt_lines))

        format_hint = {
            "diagram": "Return ONLY valid flowchart syntax starting with `graph TD` or `graph LR`.",
            "data": "Return ONLY a valid JSON array of objects with numeric metrics or a clean CSV table.",
            "checklist": "Return ONLY a Markdown task list using `- [ ]` and `- [x]` items.",
            "code": "Return ONLY clean source code without surrounding prose.",
        }.get(kind, "Return well-structured Markdown suitable for a visual workbench card.")

        clean_inst = _clean_str(instruction, max_len=2000, default="Refine and improve this artifact.")
        parts.append(f"\nOwner Instruction: {clean_inst}\nOutput Format Requirement: {format_hint}")
        return {
            "prompt": "\n\n".join(parts),
            "board": board,
            "card": card,
            "kind": kind,
            "open_comments": open_comments,
            "current_content": current_content,
        }

    @staticmethod
    def synthesize_local_fallback(compiled: dict[str, Any], instruction: str) -> str:
        """Deterministic local synthesis when no live LLM provider is reachable."""
        kind = compiled["kind"]
        current = (compiled.get("current_content") or "").strip()
        comments = compiled.get("open_comments") or []
        inst = _clean_str(instruction, max_len=300, default="Visual refinement")

        if kind == "diagram":
            base = current if current.startswith(("graph ", "flowchart ")) else "graph TD\n  Start[Board Goal] --> Step1[Visual Synthesis]"
            extra_lines = [f"  StepRef[Refined: {inst[:42]}]"]
            for idx, cmt in enumerate(comments[:3], start=1):
                anchor = "".join(ch for ch in cmt["anchor"] if ch.isalnum()) or f"Node{idx}"
                note = cmt["text"][:36].replace("[", "(").replace("]", ")")
                extra_lines.append(f"  {anchor} --> Rev{idx}[Addressed: {note}]")
            if not comments:
                extra_lines.append("  Start --> StepRef")
            return base + "\n" + "\n".join(extra_lines)

        if kind == "data":
            try:
                parsed = json.loads(current) if current else []
                if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict):
                    return json.dumps(parsed, indent=2)
            except (TypeError, ValueError) as exc:
                logger.debug("Workshop data card JSON fallback triggered: %s", exc)
            return json.dumps(
                [
                    {"Stage": "Baseline", "Score": 72, "LatencyMs": 420},
                    {"Stage": "Context Lens", "Score": 86, "LatencyMs": 310},
                    {"Stage": "Workshop Refined", "Score": 95, "LatencyMs": 240},
                ],
                indent=2,
            )

        if kind == "checklist":
            lines = [ln for ln in current.splitlines() if ln.strip()] if current else []
            lines.append(f"- [ ] {inst}")
            for cmt in comments:
                lines.append(f"- [x] Addressed [{cmt['anchor']}]: {cmt['text']}")
            return "\n".join(lines)

        notes = "\n".join(f"- **Resolved ({c['anchor']}):** {c['text']}" for c in comments)
        addition = f"\n\n#### Refinement — {inst}\n" + (notes if notes else f"Applied workshop directive: _{inst}_.")
        return (current + addition).strip()

    @staticmethod
    def _find_board_unlocked(state: dict[str, Any], board_id: str) -> dict[str, Any]:
        for board in state["boards"]:
            if board.get("id") == board_id:
                return board
        raise WorkshopStudioError("board_not_found", 404)

    @staticmethod
    def _find_card_unlocked(board: dict[str, Any], card_id: str) -> dict[str, Any]:
        for card in board.get("cards") or []:
            if card.get("id") == card_id:
                return card
        raise WorkshopStudioError("card_not_found", 404)

    @staticmethod
    def _sanitize_context_refs(raw_refs: list[Any]) -> list[dict[str, str]]:
        out: list[dict[str, str]] = []
        for item in raw_refs[:24]:
            if not isinstance(item, dict):
                continue
            kind = str(item.get("kind") or "vault")
            if kind not in CONTEXT_REF_KINDS:
                kind = "vault"
            ref = _clean_str(item.get("ref"), max_len=260)
            if not ref:
                continue
            label = _clean_str(item.get("label"), max_len=120, default=ref)
            out.append({"kind": kind, "ref": ref, "label": label})
        return out

    @staticmethod
    def _sanitize_links(raw_links: list[Any], card_ids: set[str]) -> list[dict[str, str]]:
        out: list[dict[str, str]] = []
        for item in raw_links[:MAX_LINKS_PER_BOARD]:
            if not isinstance(item, dict):
                continue
            src = _clean_str(item.get("from_card_id"), max_len=64)
            dst = _clean_str(item.get("to_card_id"), max_len=64)
            if not src or not dst or src == dst or src not in card_ids or dst not in card_ids:
                continue
            out.append({
                "id": _clean_str(item.get("id"), max_len=64, default=f"lnk-{uuid.uuid4().hex[:8]}"),
                "from_card_id": src,
                "to_card_id": dst,
                "label": _clean_str(item.get("label"), max_len=60, default="relates"),
            })
        return out

    @staticmethod
    def _render_markdown(board: dict[str, Any]) -> str:
        lines = [f"# {board.get('title', 'Workshop Board')}"]
        if board.get("goal"):
            lines.append(f"\n> **Goal:** {board['goal']}")
        lines.append(f"\n- **Style Preset:** `{board.get('style_preset', 'architect')}`")
        refs = board.get("context_refs") or []
        if refs:
            lines.append("- **Context Lens:** " + ", ".join(f"`{r['kind']}:{r['label']}`" for r in refs))
        for card in board.get("cards") or []:
            ver = (card.get("versions") or [{}])[-1]
            lines.append(f"\n## {card.get('title')} (`{card.get('kind')}` · v{ver.get('version', 1)})")
            content = ver.get("content", "")
            if card.get("kind") in {"diagram", "code", "data"}:
                fence = "mermaid" if card.get("kind") == "diagram" else ("json" if card.get("kind") == "data" else "")
                lines.append(f"```{fence}\n{content}\n```")
            else:
                lines.append(content)
        links = board.get("links") or []
        if links:
            lines.append("\n## Spatial Links")
            for lnk in links:
                lines.append(f"- `{lnk['from_card_id']}` --({lnk.get('label', 'relates')})--> `{lnk['to_card_id']}`")
        return "\n".join(lines) + "\n"


_STORE: WorkshopStudioStore | None = None
_STORE_ROOT: Path | None = None


def get_workshop_store() -> WorkshopStudioStore:
    global _STORE, _STORE_ROOT
    current_root = Path(data_path("workshop_studio", "boards.json"))
    if _STORE is None or current_root != _STORE_ROOT:
        _STORE = WorkshopStudioStore(current_root)
        _STORE_ROOT = current_root
    return _STORE
