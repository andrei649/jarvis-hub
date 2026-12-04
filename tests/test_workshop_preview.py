"""Synthetic preview contract cases; this validator must never execute content."""

import json

import pytest

from agents.core.workshop_preview import PREVIEW_INSTRUCTIONS, valid_preview


def encoded(spec):
    return json.dumps(spec, ensure_ascii=False)


def calculator():
    return {
        "nerva_preview": 1,
        "title": "Budget",
        "calculator": {
            "fields": [
                {"id": "price", "label": "Price", "initial": 0},
                {"id": "fee", "label": "Fee", "initial": 2.5},
            ],
            "results": [
                {"id": "total", "label": "Total", "op": "sum", "inputs": ["price", "fee"]},
                {"id": "double", "label": "Double", "op": "multiply", "inputs": ["total", "fee"]},
            ],
            "chart": ["price", "total", "double"],
        },
    }


def test_legacy_preview_and_optional_arrays():
    assert valid_preview(encoded({"nerva_preview": 1, "title": "Legacy"}))
    assert valid_preview(encoded({
        "nerva_preview": 1, "title": "Legacy", "requests": ["network"],
        "counters": [{"id": "count", "label": "Clicks", "initial": 0}],
        "sections": [{"id": "detail", "text": "Details", "visible": False}],
        "buttons": [
            {"label": "Add", "action": {"kind": "increment", "target": "count", "amount": 1}},
            {"label": "Show", "action": {"kind": "toggle", "target": "detail"}},
        ],
    }))


def test_calculator_accepts_ordered_results_and_optional_empty_legacy_arrays():
    spec = calculator()
    spec.update({"requests": ["network"], "counters": [], "sections": [], "buttons": []})
    assert valid_preview(encoded(spec))
    del spec["calculator"]["chart"]
    assert valid_preview(encoded(spec))


@pytest.mark.parametrize("change", [
    lambda s: s.update({"buttons": [{"label": "Add", "action": {"kind": "toggle", "target": "x"}}]}),
    lambda s: s.update({"counters": [{"id": "x", "label": "X", "initial": 0}]}),
    lambda s: s.update({"sections": [{"id": "x", "text": "X", "visible": True}]}),
    lambda s: s.update({"surprise": 1}),
    lambda s: s["calculator"].update({"formula": "price + fee"}),
    lambda s: s["calculator"]["fields"][0].update({"unit": "EUR"}),
    lambda s: s["calculator"]["results"][0].update({"expression": "price + fee"}),
    lambda s: s["calculator"]["fields"][0].update({"label": "   "}),
    lambda s: s["calculator"]["fields"][0].update({"initial": True}),
    lambda s: s["calculator"]["fields"][0].update({"initial": 1_000_000_001}),
    lambda s: s["calculator"]["fields"][0].update({"initial": float("inf")}),
    lambda s: s["calculator"]["results"][0].update({"op": "eval"}),
    lambda s: s["calculator"]["results"][0].update({"op": []}),
    lambda s: s["calculator"]["results"][0].update({"inputs": ["double", "fee"]}),
    lambda s: s["calculator"]["results"][0].update({"inputs": ["missing", "fee"]}),
    lambda s: s["calculator"]["results"][1].update({"id": "price"}),
    lambda s: s["calculator"]["results"][0].update({"op": "subtract", "inputs": ["price", "fee", "price"]}),
    lambda s: s["calculator"].update({"chart": ["price", "price"]}),
    lambda s: s["calculator"].update({"chart": ["missing"]}),
    lambda s: s["calculator"].update({"chart": []}),
])
def test_calculator_rejects_invalid_contract(change):
    spec = calculator()
    change(spec)
    assert not valid_preview(encoded(spec))


def test_calculator_limits_and_id_rules():
    spec = calculator()
    spec["calculator"]["fields"] = []
    assert not valid_preview(encoded(spec))
    spec = calculator()
    spec["calculator"]["results"] = []
    assert not valid_preview(encoded(spec))
    spec = calculator()
    spec["calculator"]["fields"][0]["id"] = "1bad"
    assert not valid_preview(encoded(spec))
    spec = calculator()
    spec["calculator"]["fields"] *= 7
    assert not valid_preview(encoded(spec))
    spec = calculator()
    spec["calculator"]["results"] *= 5
    assert not valid_preview(encoded(spec))


def test_utf16_limits_and_strict_json():
    spec = {"nerva_preview": 1, "title": "😀" * 50}
    assert valid_preview(encoded(spec))
    spec["title"] += "😀"
    assert not valid_preview(encoded(spec))
    spec = {"nerva_preview": 1, "title": "T"}
    source = encoded(spec)
    assert valid_preview(source + " " * (8192 - len(source)))
    assert not valid_preview(source + " " * (8193 - len(source)))
    assert not valid_preview("<script>alert(1)</script>")
    assert not valid_preview('{"nerva_preview": 1, "title": "T", "counter": 1}')
    assert not valid_preview('{"nerva_preview": true, "title": "T"}')
    assert not valid_preview('{"nerva_preview": 1, "title": "T", "requests": NaN}')


@pytest.mark.parametrize("key,value", [
    ("requests", False), ("requests", {}), ("counters", False), ("sections", ""),
    ("buttons", 0),
])
def test_optional_legacy_arrays_reject_non_array_values_other_than_null(key, value):
    spec = {"nerva_preview": 1, "title": "T", key: value}
    assert not valid_preview(encoded(spec))
    spec[key] = None
    assert valid_preview(encoded(spec))


def test_unhashable_legacy_action_target_rejected_without_exception():
    spec = {"nerva_preview": 1, "title": "T", "buttons": [
        {"label": "Add", "action": {"kind": "increment", "target": [], "amount": 1}},
    ]}
    assert not valid_preview(encoded(spec))


def test_prompt_contains_parseable_safe_calculator_example():
    assert "zero" in PREVIEW_INSTRUCTIONS.lower()
    assert "calculator" in PREVIEW_INSTRUCTIONS
    example = PREVIEW_INSTRUCTIONS.split("Example: ", 1)[1].split("\n", 1)[0]
    assert valid_preview(example)


def test_excessive_json_nesting_is_an_invalid_preview():
    assert not valid_preview("[" * 3000 + "]" * 3000)
