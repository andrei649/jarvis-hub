"""What a curator pass tells the owner afterwards (H604): the rename map and REPORT.md."""

from __future__ import annotations

from datetime import datetime
from typing import Any


def _line(value: Any) -> str:
    """One printable line: a skill's name or reason never opens a heading, a link or a row."""
    text = "".join(char if char.isprintable() else " " for char in str(value))[:300]
    return "".join(f"\\{char}" if char in "\\`*_[]<>|#" else char for char in text)


def consolidation_renames(batches: list[dict], since: str | None) -> list[dict]:
    """``[{from, to, batch_id, at}]``, oldest first: each skill an applied batch deleted in
    favour of another since *since* (all of them when there was no earlier pass). A chain
    (a into b, later b into c) names the skill that is there now."""
    after = datetime.fromisoformat(since).timestamp() if since else 0.0
    rows: list[dict] = []
    for batch in sorted(batches, key=lambda item: float(item.get("decided_ts") or 0.0)):
        for operation in batch.get("operations") or []:
            old, new = operation.get("name"), operation.get("absorbed_into")
            if operation.get("action") != "delete" or not old or not new:
                continue
            for row in rows:
                if row["to"] == old:
                    row["to"] = str(new)
            rows.append({"from": str(old), "to": str(new), "batch_id": batch.get("id"),
                         "at": float(batch.get("decided_ts") or 0.0)})
    return [row for row in rows if row["at"] > after][:200]


def report_markdown(report: dict) -> str:
    """REPORT.md: the same facts as run.json, for a person."""
    who = "on the nightly schedule" if report.get("actor") == "curator" else "at your request"
    out = [f"# Skill curator {report['operation']} {report['id']}", "",
           f"{report['at']} · {who} · {report['status'].replace('_', ' ')}", ""]
    if report.get("status") == "refused":
        out += [f"Nothing was changed: the library could not be saved first ({_line(report.get('problem'))}).", ""]
    elif report.get("status") != "applied":
        out += ["The pass was cut short. The snapshot below still has every skill as it was.", ""]
    if report.get("rolled_back"):
        out += [f"Rolled back {report['rolled_back']['at']}: the skills it changed are as they were before it.", ""]
    out += [f"Snapshot before the pass: {report['snapshot_id']}" if report.get("snapshot_id")
            else "No snapshot was kept: there was no managed skill to save." if report.get("status") == "applied"
            else "No snapshot was kept.", ""]

    def section(title: str, rows: list[dict], empty: str, text) -> None:
        out.extend([f"## {title}", ""])
        out.extend([f"- {text(row)}" for row in rows] or [empty])
        out.append("")

    section("Retired", report.get("retired") or [], "No skill was retired.", lambda row: (
        f"**{_line(row['name'])}** — {_line(row['reason'])}"
        + (f" (restore: `nerva curator restore {row['archive_id']}`)" if row.get("archive_id") else "")))
    section("Marked stale", report.get("stale") or [], "No skill was marked stale.",
            lambda row: f"**{_line(row['name'])}** — {_line(row['reason'])}")
    section("Renamed since the previous pass", report.get("renames") or [], "No skill took another's place.",
            lambda row: f"{_line(row['from'])} → {_line(row['to'])}")
    section("Changes you approved", report.get("changes") or [], "No approved change was applied.", lambda row: (
        f"**{_line(row.get('skill'))}** — " + ("applied" if row.get("ok")
                                              else f"not applied ({_line(row.get('reason'))})")))
    section("Left alone", report.get("kept") or [], "Every managed skill was judged.",
            lambda row: f"{_line(row['name'])} — {_line(row['reason'])}")
    if report.get("snapshot_id") and not report.get("rolled_back"):
        out += [f"Undo this pass: `nerva curator rollback --ledger-id {report['id']}`", ""]
    return "\n".join(out)


__all__ = ["consolidation_renames", "report_markdown"]
