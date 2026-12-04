"""Validate the inert JSON contract rendered by InteractivePreview."""

import json
import re

PREVIEW_INSTRUCTIONS = (
    'Return only JSON for an inert Nerva preview, never HTML, CSS, JavaScript, URLs, or expressions. '
    'Use nerva_preview: 1, title <=100 characters, and optional text <=2000 characters. '
    'Keep total JSON <=8192 UTF-16 characters. Optional requests, counters, sections, and buttons '
    'follow the legacy format: requests names are network, local_files, secrets, or navigation (all denied); '
    'counters have id, label, initial integer within 1000; sections have id, text, visible boolean; '
    'buttons have label and an increment action (target, nonzero integer amount within 10) or toggle action (target). '
    'For a calculator, use calculator: {fields:[{id,label,initial}],results:[{id,label,op,inputs}],chart?:[ids]}; '
    'keep counters, sections, and buttons absent or empty. Use 1-12 fields, 1-8 ordered results, unique '
    'IDs (letters first, then letters, digits, _ or -, <=40 characters), labels <=60 characters, '
    'and only sum, subtract, multiply, divide operations. Each result has 2-12 inputs referring to fields '
    'or earlier results; subtract and divide take exactly two. Chart has 1-12 unique IDs if present. '
    'Put chart inside calculator alongside fields and results, never at the root. '
    'Initial values are finite numbers within 1e9; use zero for new fields unless the owner supplies data. '
    'No unknown keys. Example: '
    '{"nerva_preview":1,"title":"Budget","calculator":{"fields":[{"id":"amount","label":"Amount","initial":0},'
    '{"id":"fee","label":"Fee","initial":0}],"results":[{"id":"total","label":"Total","op":"sum",'
    '"inputs":["amount","fee"]}],"chart":["amount","total"]}}'
)


_ID = re.compile(r"[A-Za-z][A-Za-z0-9_-]*\Z")
_ACCESS = {"network", "local_files", "secrets", "navigation"}
_OPS = {"sum", "subtract", "multiply", "divide"}


def _length(value: str) -> int:
    return len(value.encode("utf-16-le", "surrogatepass")) // 2


def _bounded(value: object, maximum: int, *, nonblank: bool = False) -> bool:
    return isinstance(value, str) and 0 < _length(value) <= maximum and (not nonblank or bool(value.strip()))


def _id(value: object) -> bool:
    return _bounded(value, 40) and bool(_ID.fullmatch(value))


def _record(value: object, allowed: set[str]) -> bool:
    return isinstance(value, dict) and value.keys() <= allowed


def _integer(value: object, maximum: int, *, nonzero: bool = False) -> bool:
    return type(value) in (int, float) and abs(value) <= maximum and value % 1 == 0 and (not nonzero or value != 0)


def _legacy(counters: list, sections: list, buttons: list) -> bool:
    if len(counters) > 8 or len(sections) > 8 or len(buttons) > 12:
        return False
    if any(not (_record(row, {"id", "label", "initial"}) and _id(row.get("id"))
                and _bounded(row.get("label"), 60) and _integer(row.get("initial"), 1000))
           for row in counters):
        return False
    if any(not (_record(row, {"id", "text", "visible"}) and _id(row.get("id"))
                and _bounded(row.get("text"), 1000) and type(row.get("visible")) is bool)
           for row in sections):
        return False
    counter_ids = {row["id"] for row in counters}
    section_ids = {row["id"] for row in sections}
    if len(counter_ids) != len(counters) or len(section_ids) != len(sections) or counter_ids & section_ids:
        return False
    for row in buttons:
        if not (_record(row, {"label", "action"}) and _bounded(row.get("label"), 60)
                and isinstance(row.get("action"), dict)):
            return False
        action = row["action"]
        if action.get("kind") == "increment":
            if not (_record(action, {"kind", "target", "amount"}) and _id(action.get("target"))
                    and action["target"] in counter_ids
                    and _integer(action.get("amount"), 10, nonzero=True)):
                return False
        elif action.get("kind") == "toggle":
            if not (_record(action, {"kind", "target"}) and _id(action.get("target"))
                    and action["target"] in section_ids):
                return False
        else:
            return False
    return True


def _calculator(value: object) -> bool:
    if not _record(value, {"fields", "results", "chart"}):
        return False
    fields, results = value.get("fields"), value.get("results")
    if not (isinstance(fields, list) and 1 <= len(fields) <= 12
            and isinstance(results, list) and 1 <= len(results) <= 8):
        return False
    ids = set()
    for row in fields:
        if not (_record(row, {"id", "label", "initial"}) and _id(row.get("id"))
                and _bounded(row.get("label"), 60, nonblank=True)
                and type(row.get("initial")) in (int, float) and abs(row["initial"]) <= 1_000_000_000
                and row["id"] not in ids):
            return False
        ids.add(row["id"])
    for row in results:
        if not (_record(row, {"id", "label", "op", "inputs"}) and _id(row.get("id"))
                and _bounded(row.get("label"), 60, nonblank=True)
                and type(row.get("op")) is str and row["op"] in _OPS
                and row["id"] not in ids):
            return False
        inputs = row.get("inputs")
        if not (isinstance(inputs, list) and 2 <= len(inputs) <= 12
                and (row["op"] not in {"subtract", "divide"} or len(inputs) == 2)
                and all(_id(item) and item in ids for item in inputs)):
            return False
        ids.add(row["id"])
    if "chart" in value:
        chart = value["chart"]
        if not (isinstance(chart, list) and 1 <= len(chart) <= 12
                and all(_id(item) and item in ids for item in chart)
                and len(set(chart)) == len(chart)):
            return False
    return True


def valid_preview(content: str) -> bool:
    """Return whether content is an inert preview spec; never evaluate it."""
    return parse_preview(content) is not None


def parse_preview(content: str, *, generated: bool = False) -> tuple[dict, str] | None:
    """Preserve original formatting unless a model put an unambiguous chart at the root."""
    if not isinstance(content, str) or _length(content) > 8192:
        return None

    def reject_constant(_: str) -> None:
        raise ValueError("non-JSON constant")

    try:
        raw = json.loads(content, parse_constant=reject_constant)
    except (ValueError, TypeError, RecursionError):
        return None
    if not isinstance(raw, dict):
        return None
    calculator = raw.get("calculator")
    move_chart = generated and "chart" in raw and isinstance(calculator, dict) and "chart" not in calculator
    if move_chart:
        calculator["chart"] = raw.pop("chart")
    if not _valid_spec(raw):
        return None
    if move_chart:
        content = json.dumps(raw, ensure_ascii=False, separators=(",", ":"))
        if _length(content) > 8192:
            return None
    return raw, content


def _valid_spec(raw: dict) -> bool:
    if not (_record(raw, {"nerva_preview", "title", "text", "requests", "counters", "sections", "buttons", "calculator"})
            and type(raw.get("nerva_preview")) is int and raw["nerva_preview"] == 1
            and _bounded(raw.get("title"), 100)
            and ("text" not in raw or _bounded(raw["text"], 2000))):
        return False
    requests = raw.get("requests")
    counters = raw.get("counters")
    sections = raw.get("sections")
    buttons = raw.get("buttons")
    requests = [] if requests is None else requests
    counters = [] if counters is None else counters
    sections = [] if sections is None else sections
    buttons = [] if buttons is None else buttons
    if not (isinstance(requests, list) and len(requests) <= 4
            and all(type(item) is str and item in _ACCESS for item in requests)
            and len(set(requests)) == len(requests)
            and isinstance(counters, list) and isinstance(sections, list) and isinstance(buttons, list)):
        return False
    return _legacy(counters, sections, buttons) and (
        "calculator" not in raw or (not (counters or sections or buttons) and _calculator(raw["calculator"]))
    )
