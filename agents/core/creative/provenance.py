"""creative/provenance.py — 0.47 Creative Asset Pipeline: content-addressed lineage.

`creative/pipeline.py:plan_pipeline` emits a *coordinated* stage plan; this gives it a
tamper-evident provenance **chain**: one record per stage, linked parent→child, each
fingerprinting its inputs, its generator and what the plan has it make with SHA-256 —
**tamper-evidence + dedup without storing the content**. The plan carries its chain,
`render_job.py` keeps it with the video, and `compare` says which stages still match.
Mirrors the ingestion `ProvenanceLedger` (0.37) discipline.

Honest by construction: `generated: False` on every record — it fingerprints what a stage
*would* produce from its declared inputs, never a fabricated asset. Pure, deterministic,
offline (no clocks / randomness / network — the same plan always yields the same hashes).
"""

from __future__ import annotations

import hashlib
import json


def one_line(text: object, limit: int) -> str:
    """One line a person can read whole: a character that hides or reorders text becomes a space."""
    return " ".join("".join(ch if ch.isprintable() else " " for ch in str(text or "")).split())[:limit]


def _decides(stage_id: object, plan: dict) -> dict:
    """The part of *plan* that this stage makes. Another part here makes every kept record read as changed."""
    board = plan.get("storyboard") or {}
    assembly = board.get("assembly") or {}
    scenes = [(one_line(scene.get("id"), 80), scene) for scene in assembly.get("scenes") or []]
    tracks = (board.get("localization") or {}).get("tracks") or []
    cues = tracks[0].get("cues") or [] if tracks else []
    return {
        "script": lambda: {"goal": plan.get("goal"), "format": plan.get("format"), "captions": [cue["text"] for cue in cues],
                           "languages": [track["lang"] for track in tracks]},
        "image_prompts": lambda: {"scenes": [name for name, _scene in scenes]},
        "render": lambda: {"scenes": [[name, scene["seconds"]] for name, scene in scenes],
                           "effects": (board.get("effects") or {}).get("effects") or []},
        "assemble": lambda: {"timeline": [[name, scene["start"], scene["end"], scene["transition"]] for name, scene in scenes],
                             "captions": [[cue["start"], cue["end"]] for cue in cues],
                             "unknown_transitions": assembly.get("unknown_transitions") or []},
        "export": lambda: {"packs": plan.get("exports") or []},
    }.get(str(stage_id), dict)()


def stage_content(stage: dict, plan: dict) -> dict:
    """The canonical, hashable view of a plan stage (what its fingerprint is taken over): what it is
    given, and what the plan has it make."""
    s = stage if isinstance(stage, dict) else {}
    return {"stage": s.get("id"), "generator": s.get("generator"), "inputs": s.get("inputs"), "makes": _decides(s.get("id"), plan)}


def fingerprint(payload) -> str:
    """Stable SHA-256 over a JSON-canonicalized payload (sorted keys, str-coerced)."""
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def build_chain(plan: dict) -> list[dict]:
    """Build the ordered provenance chain for a ``plan_pipeline`` result.

    One record per stage: ``{id, stage, parent_id, content_hash, generator, generated}``.
    ``parent_id`` links a stage to the one that fed it (script ← image_prompts ← render ← …),
    so ``lineage(id)`` walks the derivation. ``content_hash`` fingerprints ``stage_content``.
    """
    p = plan if isinstance(plan, dict) else {}
    slug = str(p.get("slug") or "asset")[:60]          # the whole goal is in the first record's hash
    records: list[dict] = []
    parent = None
    for st in p.get("stages") or []:
        st = st if isinstance(st, dict) else {}
        rid = f"{slug}:{st.get('id')}"
        records.append({
            "id": rid,
            "stage": st.get("id"),
            "parent_id": parent,
            "content_hash": fingerprint(stage_content(st, p)),
            "generator": st.get("generator"),
            "generated": False,
        })
        parent = rid
    return records


def plan_id(chain: list[dict]) -> str:
    """The name of a plan: the same plan always has the same one, and a change to any stage gives another."""
    return "plan-" + fingerprint(chain)[:16]


def verify(record: dict, stage: dict, plan: dict) -> bool:
    """True iff *stage* of *plan* still fingerprints to *record*'s ``content_hash`` (tamper check)."""
    r = record if isinstance(record, dict) else {}
    return r.get("content_hash") == fingerprint(stage_content(stage, plan))


def compare(chain: list[dict], plan: dict) -> list[dict]:
    """For each stage of *plan*: does it still match its record in *chain*, and is that record still
    linked to the one before it?"""
    records = {r.get("stage"): r for r in chain or [] if isinstance(r, dict)}
    found, parent = [], None
    for stage in plan.get("stages") or []:
        record = records.get(stage["id"]) or {}
        found.append({"stage": stage["id"], "title": stage["title"],
                      "matches": bool(record) and record.get("parent_id") == parent and verify(record, stage, plan)})
        parent = record.get("id")
    return found


def lineage(records, rid: str) -> list[str]:
    """Walk *rid* → root via ``parent_id`` (cycle-guarded). Returns child→…→root ids."""
    by_id = {r.get("id"): r for r in (records or []) if isinstance(r, dict)}
    out: list[str] = []
    seen: set[str] = set()
    cur = rid
    while cur and cur in by_id and cur not in seen:
        seen.add(cur)
        out.append(cur)
        cur = by_id[cur].get("parent_id")
    return out
