"""H237 — Archive, reload, and compare completed sub-agent delegation trees.

Persists completed spawn hierarchies under ``data_path("subagents", "trees")`` as
owner-only JSON files (via :func:`atomic_write_json`, scrubbed with :func:`scrub_record`).
Persisted trees live inside the ``data_purge`` erasure boundary (``subagents/trees`` is
removed wholesale on Forget-Me purge).
"""

from __future__ import annotations

import contextlib
import copy
import json
import re
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .paths import data_path
from .persistence.json_store import atomic_write_json
from .security.log_redaction import scrub_record

SCHEMA_VERSION = 1
TREE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
MAX_ARCHIVED_TREES = 200
MAX_NODES_PER_TREE = 500
MAX_TREE_BYTES = 2 * 1024 * 1024
MAX_GOAL_CHARS = 500
MAX_OUTPUT_PREVIEW = 2000
ACTIVE_STATUSES = frozenset({"running", "stopping"})


def trees_dir(base_dir: Path | None = None) -> Path:
    return Path(base_dir) if base_dir is not None else data_path("subagents", "trees")


def validate_tree_id(tree_id: str) -> str:
    if not isinstance(tree_id, str) or TREE_ID_RE.fullmatch(tree_id) is None:
        raise ValueError("tree_id must be 1..64 characters of letters, digits, _ or -")
    return tree_id


def _new_tree_id() -> str:
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    return f"tree-{stamp}-{uuid.uuid4().hex[:6]}"


def _clean_line(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").split())
    return text[:limit] + ("…" if len(text) > limit else "")


def _extract_preview(status: str, result: Any) -> str:
    if isinstance(result, dict):
        if status == "done":
            raw = str(result.get("output") or "").strip()
        else:
            err = str(result.get("error") or status or "failed")
            detail = str(result.get("detail") or result.get("reason") or "").strip()
            raw = f"{err}: {detail}" if detail else err
    elif isinstance(result, str):
        raw = result.strip()
    else:
        raw = ""
    return raw[:MAX_OUTPUT_PREVIEW] + ("…" if len(raw) > MAX_OUTPUT_PREVIEW else "")


def _extract_cost(rec: dict) -> tuple[float, int, int]:
    cost = rec.get("cost") if isinstance(rec.get("cost"), dict) else None
    used = rec.get("used") if isinstance(rec.get("used"), dict) else None
    src = cost or used or {}
    try:
        usd = round(float(src.get("cost_usd", 0.0) or 0.0), 6)
    except (TypeError, ValueError):
        usd = 0.0
    try:
        in_tok = int(src.get("input_tokens", 0) or 0)
    except (TypeError, ValueError):
        in_tok = 0
    try:
        out_tok = int(src.get("output_tokens", 0) or 0)
    except (TypeError, ValueError):
        out_tok = 0
    return usd, in_tok, out_tok


def _normalize_raw_record(rec: dict, files_map: dict[str, Any]) -> dict:
    spawn_id = str(rec.get("id") or rec.get("spawn_id") or "")
    status = str(rec.get("status") or "unknown")
    selection = rec.get("selection") if isinstance(rec.get("selection"), dict) else {}
    contract = rec.get("contract") if isinstance(rec.get("contract"), dict) else {}
    model = selection.get("model") or contract.get("model")
    provider = selection.get("provider") or contract.get("provider")
    created = rec.get("created_at")
    finished = rec.get("finished_at") or rec.get("completed_at")
    duration_ms = None
    if isinstance(created, (int, float)) and isinstance(finished, (int, float)) and finished >= created:
        duration_ms = int(round((finished - created) * 1000))
    usd, in_tok, out_tok = _extract_cost(rec)
    worktree = rec.get("worktree") if isinstance(rec.get("worktree"), dict) else {}
    changed = list(worktree.get("changed_files") or [])
    if not changed and spawn_id in files_map:
        kept_obj = files_map[spawn_id]
        kept = kept_obj.kept() if hasattr(kept_obj, "kept") else kept_obj
        if isinstance(kept, list):
            changed = [str(item.get("path")) for item in kept if isinstance(item, dict) and item.get("path")]
    tools = rec.get("tools") if isinstance(rec.get("tools"), list) else contract.get("tools")
    return {
        "spawn_id": spawn_id,
        "delegation_id": str(rec["delegation_id"]) if rec.get("delegation_id") else None,
        "parent": str(rec.get("parent") or "jarvis"),
        "parent_session": rec.get("parent_session"),
        "agent": str(rec.get("agent") or "sub"),
        "kind": str(rec.get("kind") or "delegate"),
        "goal": _clean_line(rec.get("task") if "task" in rec else rec.get("goal"), MAX_GOAL_CHARS),
        "status": status,
        "model": str(model) if model else None,
        "provider": str(provider) if provider else None,
        "created_at": float(created) if isinstance(created, (int, float)) else None,
        "finished_at": float(finished) if isinstance(finished, (int, float)) else None,
        "duration_ms": duration_ms,
        "cost_usd": usd,
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "tools": sorted(str(t) for t in tools)[:100] if isinstance(tools, (list, tuple, set, frozenset)) else [],
        "files_changed": sorted(dict.fromkeys(str(p) for p in changed))[:100],
        "output_preview": _extract_preview(status, rec.get("result")),
    }


def _collect_records(manager: Any) -> list[dict]:
    by_id: dict[str, dict] = {}
    files_map = getattr(manager, "_files", None) or {}
    store_getter = getattr(manager, "_get_store", None)
    store = store_getter() if callable(store_getter) else getattr(manager, "_store", None)
    if store is not None and callable(getattr(store, "delegation_list", None)):
        for row in store.delegation_list(limit=MAX_NODES_PER_TREE):
            if isinstance(row, dict) and row.get("spawn_id"):
                norm = _normalize_raw_record(row, files_map)
                by_id[norm["spawn_id"]] = norm
    spawns = getattr(manager, "_spawns", None) or {}
    for spawn_id, rec in spawns.items():
        if isinstance(rec, dict):
            by_id[str(spawn_id)] = _normalize_raw_record(rec, files_map)
    rows = list(by_id.values())
    rows.sort(key=lambda r: (r["created_at"] or 0.0, r["spawn_id"]))
    return rows


def _select_subtree(rows: list[dict], root_spawn_id: str | None, parent_session: str | None) -> list[dict]:
    if root_spawn_id is not None:
        by_id = {r["spawn_id"]: r for r in rows}
        if root_spawn_id not in by_id:
            raise ValueError(f"unknown spawn id: {root_spawn_id}")
        included = {root_spawn_id}
        changed = True
        while changed:
            changed = False
            for r in rows:
                if r["parent"] in included and r["spawn_id"] not in included:
                    included.add(r["spawn_id"])
                    changed = True
        selected = [r for r in rows if r["spawn_id"] in included]
    elif parent_session is not None:
        roots = {r["spawn_id"] for r in rows if r.get("parent_session") == parent_session}
        changed = True
        while changed:
            changed = False
            for r in rows:
                if r["parent"] in roots and r["spawn_id"] not in roots:
                    roots.add(r["spawn_id"])
                    changed = True
        selected = [r for r in rows if r["spawn_id"] in roots]
    else:
        selected = list(rows)
    if any(r["status"] in ACTIVE_STATUSES for r in selected):
        raise ValueError("delegation tree still has running children")
    if not selected:
        raise ValueError("no completed delegations to archive")
    return selected[:MAX_NODES_PER_TREE]


def _build_hierarchy(nodes: list[dict]) -> tuple[list[dict], list[dict], int]:
    node_map = {n["spawn_id"]: {**copy.deepcopy(n), "children": []} for n in nodes}
    roots: list[dict] = []
    for n in nodes:
        item = node_map[n["spawn_id"]]
        parent_id = n["parent"]
        if parent_id in node_map and parent_id != n["spawn_id"]:
            node_map[parent_id]["children"].append(item)
        else:
            roots.append(item)

    ordered: list[dict] = []
    max_depth = 0

    def walk(branch: dict, depth: int, slot_prefix: str, ordinal: int) -> None:
        nonlocal max_depth
        max_depth = max(max_depth, depth)
        branch["depth"] = depth
        slot = f"{slot_prefix}/{branch['agent']}:{ordinal}"
        branch["slot"] = slot
        flat = {k: v for k, v in branch.items() if k != "children"}
        ordered.append(flat)
        for idx, child in enumerate(branch["children"], 1):
            walk(child, depth + 1, slot, idx)

    for idx, root in enumerate(roots, 1):
        walk(root, 1, root["parent"], idx)
    return roots, ordered, max_depth


def _compute_totals(nodes: list[dict], max_depth: int) -> dict:
    by_status: dict[str, int] = {}
    cost_usd = 0.0
    in_tok = 0
    out_tok = 0
    duration_ms = 0
    for n in nodes:
        st = n["status"]
        by_status[st] = by_status.get(st, 0) + 1
        cost_usd += float(n.get("cost_usd") or 0.0)
        in_tok += int(n.get("input_tokens") or 0)
        out_tok += int(n.get("output_tokens") or 0)
        if isinstance(n.get("duration_ms"), int):
            duration_ms += n["duration_ms"]
    return {
        "node_count": len(nodes),
        "max_depth": max_depth,
        "by_status": by_status,
        "cost_usd": round(cost_usd, 6),
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "duration_ms": duration_ms,
    }


def _prune_old_trees(directory: Path) -> None:
    try:
        files = sorted(
            (p for p in directory.glob("*.json") if p.is_file() and not p.is_symlink()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return
    for stale in files[MAX_ARCHIVED_TREES:]:
        with contextlib.suppress(OSError):
            stale.unlink()


def save_tree(
    manager: Any,
    tree_id: str | None = None,
    *,
    root_spawn_id: str | None = None,
    parent_session: str | None = None,
    label: str | None = None,
    base_dir: Path | None = None,
) -> dict:
    """Snapshot a completed delegation tree from *manager* to disk and return it."""
    chosen_id = validate_tree_id(tree_id) if tree_id is not None else _new_tree_id()
    selected = _select_subtree(_collect_records(manager), root_spawn_id, parent_session)
    hierarchy, ordered, max_depth = _build_hierarchy(selected)
    totals = _compute_totals(ordered, max_depth)
    root_parents = sorted({r["parent"] for r in hierarchy})
    now_iso = datetime.now(UTC).isoformat(timespec="seconds")
    doc = scrub_record({
        "schema": SCHEMA_VERSION,
        "tree_id": chosen_id,
        "label": _clean_line(label, 120) if label else "",
        "saved_at": now_iso,
        "saved_ts": round(time.time(), 3),
        "root_spawn_id": root_spawn_id,
        "root_parents": root_parents,
        "totals": totals,
        "hierarchy": hierarchy,
        "nodes": ordered,
    })
    directory = trees_dir(base_dir)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    target = directory / f"{chosen_id}.json"
    if target.is_symlink():
        raise ValueError("refusing to write through a symlinked tree archive")
    atomic_write_json(target, doc)
    _prune_old_trees(directory)
    return doc


def _read_tree_file(path: Path) -> dict | None:
    try:
        if path.is_symlink() or not path.is_file():
            return None
        raw = path.read_bytes()
        if len(raw) > MAX_TREE_BYTES:
            return None
        doc = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA_VERSION:
        return None
    if not isinstance(doc.get("tree_id"), str) or not isinstance(doc.get("nodes"), list):
        return None
    return doc


def load_tree(tree_id: str, *, base_dir: Path | None = None) -> dict:
    """Reload an archived delegation tree by *tree_id*."""
    valid_id = validate_tree_id(tree_id)
    path = trees_dir(base_dir) / f"{valid_id}.json"
    doc = _read_tree_file(path)
    if doc is None:
        raise KeyError(valid_id)
    return doc


def list_trees(*, limit: int = 50, base_dir: Path | None = None) -> list[dict]:
    """List saved delegation trees newest-first."""
    directory = trees_dir(base_dir)
    if not directory.is_dir():
        return []
    bound = max(1, min(int(limit or 50), MAX_ARCHIVED_TREES))
    found: list[dict] = []
    try:
        candidates = sorted(directory.glob("*.json"))
    except OSError:
        return []
    for path in candidates:
        doc = _read_tree_file(path)
        if doc is None:
            continue
        found.append({
            "tree_id": doc["tree_id"],
            "label": doc.get("label") or "",
            "saved_at": doc.get("saved_at") or "",
            "saved_ts": float(doc.get("saved_ts") or 0.0),
            "root_parents": list(doc.get("root_parents") or []),
            "totals": dict(doc.get("totals") or {}),
        })
    found.sort(key=lambda r: (r["saved_ts"], r["tree_id"]), reverse=True)
    return found[:bound]


def _match_keys(nodes: list[dict]) -> dict[str, dict]:
    seen_counts: dict[tuple[int, str, str], int] = {}
    keyed: dict[str, dict] = {}
    for node in nodes:
        depth = int(node.get("depth") or 1)
        agent = str(node.get("agent") or "sub")
        goal = str(node.get("goal") or "")
        sig = (depth, agent, goal)
        idx = seen_counts.get(sig, 0) + 1
        seen_counts[sig] = idx
        key = f"d{depth}:{agent}:{goal}#{idx}"
        keyed[key] = node
    return keyed


def _node_changes(left: dict, right: dict) -> dict[str, dict[str, Any]]:
    diffs: dict[str, dict[str, Any]] = {}
    for field in ("status", "model", "provider", "output_preview", "files_changed", "tools"):
        lv = left.get(field)
        rv = right.get(field)
        if lv != rv:
            diffs[field] = {"left": lv, "right": rv}
    return diffs


def diff_trees(left_id: str, right_id: str, *, base_dir: Path | None = None) -> dict:
    """Compare two archived delegation trees side-by-side."""
    left_doc = load_tree(left_id, base_dir=base_dir)
    right_doc = load_tree(right_id, base_dir=base_dir)
    left_nodes = list(left_doc.get("nodes") or [])
    right_nodes = list(right_doc.get("nodes") or [])

    left_by_id = {n["spawn_id"]: n for n in left_nodes if n.get("spawn_id")}
    right_by_id = {n["spawn_id"]: n for n in right_nodes if n.get("spawn_id")}
    if left_by_id and set(left_by_id) & set(right_by_id):
        left_map, right_map = left_by_id, right_by_id
    else:
        left_map, right_map = _match_keys(left_nodes), _match_keys(right_nodes)

    added = [right_map[k] for k in right_map if k not in left_map]
    removed = [left_map[k] for k in left_map if k not in right_map]
    changed: list[dict] = []
    unchanged = 0
    for k in left_map:
        if k not in right_map:
            continue
        fields = _node_changes(left_map[k], right_map[k])
        if fields:
            changed.append({
                "goal": right_map[k].get("goal") or left_map[k].get("goal") or "",
                "agent": right_map[k].get("agent") or left_map[k].get("agent") or "sub",
                "left_spawn_id": left_map[k].get("spawn_id"),
                "right_spawn_id": right_map[k].get("spawn_id"),
                "changes": fields,
            })
        else:
            unchanged += 1

    lt = left_doc.get("totals") or {}
    rt = right_doc.get("totals") or {}
    delta = {
        "node_count": int(rt.get("node_count", 0)) - int(lt.get("node_count", 0)),
        "cost_usd": round(float(rt.get("cost_usd", 0.0)) - float(lt.get("cost_usd", 0.0)), 6),
        "input_tokens": int(rt.get("input_tokens", 0)) - int(lt.get("input_tokens", 0)),
        "output_tokens": int(rt.get("output_tokens", 0)) - int(lt.get("output_tokens", 0)),
        "duration_ms": int(rt.get("duration_ms", 0)) - int(lt.get("duration_ms", 0)),
    }
    return {
        "left_tree_id": left_doc["tree_id"],
        "right_tree_id": right_doc["tree_id"],
        "identical": not (added or removed or changed),
        "added": added,
        "removed": removed,
        "changed": changed,
        "unchanged_count": unchanged,
        "left_totals": lt,
        "right_totals": rt,
        "totals_delta": delta,
    }


def render_tree(doc: dict) -> str:
    """Human-readable replay view of an archived delegation tree."""
    totals = doc.get("totals") or {}
    head = (f"Delegation tree {doc.get('tree_id')} (saved {doc.get('saved_at')}, "
            f"{totals.get('node_count', 0)} node(s), max depth {totals.get('max_depth', 0)}, "
            f"${float(totals.get('cost_usd', 0.0)):.4f}):")
    lines = [head]

    def draw(nodes: list[dict], indent: str) -> None:
        for node in nodes:
            model = f" [{node['model']}]" if node.get("model") else ""
            lines.append(f"{indent}- {node.get('spawn_id')} ({node.get('agent')}{model}) "
                         f"{node.get('status')}: {node.get('goal')}")
            preview = _clean_line(node.get("output_preview"), 160)
            if preview:
                lines.append(f"{indent}  output: {preview}")
            draw(list(node.get("children") or []), indent + "  ")

    draw(list(doc.get("hierarchy") or []), "")
    return "\n".join(lines)


def render_tree_diff(diff: dict) -> str:
    """Human-readable side-by-side comparison of two archived delegation trees."""
    delta = diff.get("totals_delta") or {}
    verdict = "identical" if diff.get("identical") else "different"
    lines = [
        f"Tree diff {diff.get('left_tree_id')} vs {diff.get('right_tree_id')}: {verdict} "
        f"(unchanged {diff.get('unchanged_count', 0)}, changed {len(diff.get('changed') or [])}, "
        f"added {len(diff.get('added') or [])}, removed {len(diff.get('removed') or [])}; "
        f"cost delta ${float(delta.get('cost_usd', 0.0)):+.4f}, "
        f"nodes {int(delta.get('node_count', 0)):+d})"
    ]
    for item in diff.get("changed") or []:
        lines.append(f"* {item.get('agent')} ({item.get('left_spawn_id')} -> {item.get('right_spawn_id')}): "
                     f"{item.get('goal')}")
        for field, pair in (item.get("changes") or {}).items():
            lines.append(f"    {field}: {_clean_line(pair.get('left'), 120)!r} -> "
                         f"{_clean_line(pair.get('right'), 120)!r}")
    for node in diff.get("added") or []:
        lines.append(f"+ {node.get('spawn_id')} ({node.get('agent')}) {node.get('status')}: {node.get('goal')}")
    for node in diff.get("removed") or []:
        lines.append(f"- {node.get('spawn_id')} ({node.get('agent')}) {node.get('status')}: {node.get('goal')}")
    return "\n".join(lines)


__all__ = [
    "MAX_ARCHIVED_TREES",
    "SCHEMA_VERSION",
    "TREE_ID_RE",
    "diff_trees",
    "list_trees",
    "load_tree",
    "render_tree",
    "render_tree_diff",
    "save_tree",
    "trees_dir",
    "validate_tree_id",
]
