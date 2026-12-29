"""H418 — what the hub measures about itself stays bounded, masked and on this machine.

No outbound telemetry at run time is proved by tests/test_no_telemetry_proof.py. Here: the series of
/metrics cannot be multiplied by a client, no credential is kept in a trace or in the review queue, the
installation's id is in neither, and nothing sends either away (that needs an owner's decision first). The
one exception is H282: traces of turns go to a collector that the owner names and switches on."""

import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.core.cognition_trace import update_cognition
from agents.core.observability.http_metrics import HTTPMetrics
from agents.core.observability.review_queue import ReviewQueue
from agents.core.observability.tracer import Tracer

ROOT = Path(__file__).resolve().parents[1]
KEY = "sk-proj-" + "A1b2C3d4" * 6


def series(metrics):
    return [line for line in metrics.render().splitlines() if line and not line.startswith("#")]


def test_a_client_that_invents_methods_makes_one_series():
    metrics = HTTPMetrics()
    for n in range(500):
        metrics.record(f"MADEUP{n}", "/api/agents", 405, 0.001)
    one = len(series(metrics))
    for n in range(500):
        metrics.record(f"X-{n}" * 40, "/api/agents", 405, 0.001)
    assert len(series(metrics)) == one and one < 10
    assert metrics.count("OTHER", "/api/agents") == 1000 and "MADEUP" not in metrics.render()
    metrics.record("patch", "/api/agents", 200, 0.001)
    assert metrics.count("PATCH", "/api/agents") == 1


def test_the_hub_counts_an_invented_method_and_path_under_one_name(monkeypatch):
    from fastapi.testclient import TestClient

    from agents import web

    fresh = HTTPMetrics()
    monkeypatch.setattr(web, "HTTP_METRICS", fresh)
    client = TestClient(web.app)
    client.request("GET", "/api/nothing/here")
    before = len(series(fresh))
    for n in range(20):
        client.request(f"FETCH{n}", f"/junk/{n}")
        client.request(f"FETCH{n}", "/api/agents")
    grown = fresh.render()
    assert "FETCH" not in grown and "/junk" not in grown
    assert len(series(fresh)) <= before + 3 * before        # OTHER on the two routes, not twenty names


@pytest.mark.parametrize("cut", [0, 100, 112])
def test_no_credential_is_kept_in_a_trace_or_in_the_review_queue(tmp_path, cut):
    """*cut* puts the key across the place where a preview is cut: half a key matches no rule."""
    said = "x" * cut + f" my key is {KEY} keep it"
    orch = SimpleNamespace(tracer=Tracer(), _last_channel="web", llm_router=None, agents={})
    intent = SimpleNamespace(context={}, confidence=1.0, target_agents=["jarvis"])
    update_cognition(orch, said, intent, {}, f"noted {KEY}", 1, 1, 1, 1)
    [row] = orch.tracer.list()
    whole = orch.tracer.get(row["id"])
    queue = ReviewQueue(tmp_path / "review_queue.json")
    queue.flag({"id": "t1", "text_preview": said})
    queue.flag({"id": "t2", "output_preview": f"noted {KEY}"})
    stored = f"{row} {whole} {(tmp_path / 'review_queue.json').read_text(encoding='utf-8')}"
    assert not any(KEY[i:i + 12] in stored for i in range(0, len(KEY) - 12))
    assert "noted" in whole["output_preview"] and whole["channel"] == "web", "the rest of it is there"


def test_the_installations_id_is_in_no_metric_and_no_trace(tmp_path, monkeypatch):
    from agents.core import install_identity, paths

    monkeypatch.setattr(paths, "data_root", lambda *a: tmp_path)
    monkeypatch.setattr(paths, "data_path", lambda *parts: tmp_path.joinpath(*parts))
    mine = install_identity.require_install_id()
    assert re.fullmatch(r"[0-9a-f-]{16,}", str(mine))
    metrics, tracer = HTTPMetrics(), Tracer()
    metrics.record("GET", "/api/agents", 200, 0.01)
    trace = tracer.get(tracer.record({"text_preview": "hello"}))
    assert str(mine) not in metrics.render() and str(mine) not in str(trace)
    for module in ("http_metrics", "tracer", "review_queue", "trace_history", "trace_export"):
        source = (ROOT / "agents/core/observability" / f"{module}.py").read_text(encoding="utf-8")
        assert "install_id" not in source and "install_identity" not in source, module


#: H282, whose own acceptance asks for this opt-in. Nothing may join them without the same.
TRACE_EXPORT = {f"observability.trace_export_{name}" for name in (
    "enabled", "endpoint", "sample_rate", "content", "max_chars", "environment", "key_name")}


def test_no_setting_but_the_traces_of_h282_and_no_dependency_offers_to_send_them_away():
    """Building one starts with the owner's decision and docs/PRIVACY.md, not with a setting. The traces
    that H282 asks for are off, wordless and without an address as shipped, and disclosed there."""
    from agents.core.settings_db import DEFAULTS

    words = re.compile(r"otlp|opentelemetry|telemetry|statsd|datadog|honeycomb|langfuse|langsmith|(?:trace|metrics)_(?:export|endpoint|upload)", re.I)
    shipped = {f"{row['category']}.{row['key']}": row["value"] for row in DEFAULTS}
    assert {name for name in shipped if words.search(name)} == TRACE_EXPORT
    assert [shipped[f"observability.trace_export_{name}"] for name in ("enabled", "endpoint", "content")] == [False, "", "none"]
    told = (ROOT / "docs/PRIVACY.md").read_text(encoding="utf-8")
    assert "observability.trace_export_enabled" in told and "off as shipped" in told
    names = re.findall(r"^\s*#?\s*((?:NERVA|JARVIS|OTEL)_[A-Z0-9_]+)=", (ROOT / ".env.example").read_text(encoding="utf-8"), re.M)
    assert names and [name for name in names if words.search(name) or name.startswith("OTEL")] == []
    for listed in ("requirements.txt", "requirements-beta.txt"):
        wanted = [line.split("#")[0].strip() for line in (ROOT / listed).read_text(encoding="utf-8").splitlines()]
        assert [line for line in wanted if words.search(line)] == [], listed
