"""Bit-rot guard for the GAP-4 / DRA-45 head-to-head protocol (docs/HERMES_HEAD_TO_HEAD.md).

The measurement itself is owner-gated and has NOT been run. What is closed here is the tracking
half: a frozen, pre-registered protocol that exists before the run, is honestly stamped NOT RUN,
keeps the "publish the losses" rule, and is reachable from the owner lane and the roadmap.

It also has to stay runnable. Tasks T7 to T9 kept naming /api/house routes after the house area was
removed, so a later run would have lost three of ten tasks to a feature that no longer exists. Every
route the document names is therefore checked against the application.
"""

import re
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PROTOCOL = REPO / "docs/HERMES_HEAD_TO_HEAD.md"

_ROUTE = re.compile(r"(?:\b(GET|POST|PUT|PATCH|DELETE)\s+)?(?<![\w./])(/(?:api|autonomy)/[^\s`),;]+)")


def _text() -> str:
    return PROTOCOL.read_text(encoding="utf-8")


def _task(number: int) -> str:
    """One task's heading and body."""
    parts = re.split(r"(?=^### T\d+\b)|(?=^---$)", _text(), flags=re.M)
    found = [part for part in parts if re.match(rf"### T{number}\b", part)]
    assert len(found) == 1, f"T{number}: {len(found)} sections"
    return found[0]


def _shape(path: str) -> str:
    return re.sub(r"\{[^}]*\}", "{}", path)


def _missing_routes(text: str) -> list[str]:
    """Routes named in *text* that the application does not serve (no method named: any method will do)."""
    from agents import web
    from tests._route_introspect import iter_effective_routes

    served = {(method, _shape(route.path)) for route in iter_effective_routes(web.app)
              if hasattr(route, "dependant") for method in (getattr(route, "methods", None) or ())}
    paths = {path for _method, path in served}
    return sorted({f"{method} {path}".strip() for method, path in _ROUTE.findall(text)
                   if ((method, _shape(path)) not in served if method else _shape(path) not in paths)})


def test_protocol_doc_exists_and_declares_not_run() -> None:
    assert PROTOCOL.is_file()
    head = "\n".join(_text().splitlines()[:40])
    assert "NOT RUN" in head
    assert "owner-gated" in head


def test_protocol_enumerates_ten_tasks_across_its_buckets() -> None:
    headings = re.findall(r"^### T(\d+) — ([^:\n]+):", _text(), re.M)
    assert [int(number) for number, _bucket in headings] == list(range(1, 11)), headings
    assert {bucket for _number, bucket in headings} == {
        "browser", "desktop", "files", "sign-in", "skill acquisition"}, headings


def test_the_three_documented_limits_keep_their_tasks() -> None:
    """The rules weight T4, T6 and T8 on the limits Hermes documents; a rewrite must not lose one."""
    assert "(T4, T6, T8)" in _text()
    for number, limit in ((4, "UIPI"), (6, "Wayland"), (8, "password")):
        assert limit in _task(number), f"T{number} no longer tests {limit}"


def test_every_route_the_protocol_names_exists_in_the_application() -> None:
    named = _ROUTE.findall(_text())
    assert len(named) >= 12, named  # the check must not pass because nothing was found
    assert _missing_routes(_text()) == []


def test_the_route_check_reports_the_routes_that_were_removed() -> None:
    """The names that went stale, with and without a method, beside one that is served."""
    text = "`GET /api/house/state`, `/api/house/control/security` and `POST /autonomy/tasks/{id}/decision`"
    assert _missing_routes(text) == ["/api/house/control/security", "GET /api/house/state"]


def test_protocol_names_its_owner_preconditions_and_the_loss_rule() -> None:
    text = _text()
    assert "licence" in text.lower() or "license" in text.lower()
    assert "OWNER_TASKS" in text
    assert "publish the losses" in text.lower() or "including the losses" in text.lower()


def test_results_table_is_an_unfilled_template() -> None:
    """No fabricated measurement may sit in the table while the run has not happened."""
    rows = [ln for ln in _text().splitlines() if re.match(r"^\|\s*T\d+\s*\|", ln)]
    assert len(rows) == 10, rows
    for row in rows:
        cells = [c.strip() for c in row.strip("|").split("|")]
        assert cells[2:] == ["—", "—", "—", "—"], row


def test_head_to_head_is_reachable_from_the_owner_lane() -> None:
    for rel in ("docs/OWNER_TASKS.md", "docs/DEVELOPMENT_ROADMAP.md"):
        assert "HERMES_HEAD_TO_HEAD.md" in (REPO / rel).read_text(encoding="utf-8"), rel
