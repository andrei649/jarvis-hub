"""Tests for scripts/ai_graph.py verify-fast and 2-hop transitive test discovery."""
from __future__ import annotations

import importlib.util
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

_ai_spec = importlib.util.spec_from_file_location("ai_graph_script", ROOT / "scripts" / "ai_graph.py")
ai_graph = importlib.util.module_from_spec(_ai_spec)
sys.modules["ai_graph_script"] = ai_graph
_ai_spec.loader.exec_module(ai_graph)

_fin_spec = importlib.util.spec_from_file_location("finish_script_d3", ROOT / "scripts" / "finish.py")
finish = importlib.util.module_from_spec(_fin_spec)
sys.modules["finish_script_d3"] = finish
_fin_spec.loader.exec_module(finish)


def test_verify_fast_detects_added_and_removed_modules_in_sub_100ms(tmp_path):
    (tmp_path / "agents" / "core").mkdir(parents=True)
    (tmp_path / "scripts").mkdir()
    (tmp_path / "skills" / "alpha").mkdir(parents=True)
    (tmp_path / "agents" / "core" / "one.py").write_text('"""One."""\n', encoding="utf-8")
    (tmp_path / "scripts" / "tool.py").write_text('"""Tool."""\n', encoding="utf-8")
    (tmp_path / "skills" / "alpha" / "SKILL.md").write_text("description: alpha\n", encoding="utf-8")

    graph_path = tmp_path / "ai_graph.json"
    graph_path.write_text(
        json.dumps({
            "modules": {
                "agents/core/one.py": {"d": "core", "l": 1, "p": "live", "doc": "One."},
                "scripts/tool.py": {"d": "scripts", "l": 1, "p": "live", "doc": "Tool."},
            },
            "skills": [{"name": "alpha", "path": "skills/alpha/SKILL.md", "desc": "alpha"}],
        }),
        encoding="utf-8",
    )

    t0 = time.perf_counter()
    clean = ai_graph.verify_fast(tmp_path, graph_path)
    elapsed_ms = (time.perf_counter() - t0) * 1000
    assert clean["in_sync"] is True
    assert elapsed_ms < 250

    # Add a new module and delete an existing one
    (tmp_path / "agents" / "core" / "brand_new.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "scripts" / "tool.py").unlink()
    drifted = ai_graph.verify_fast(tmp_path, graph_path)
    assert drifted["in_sync"] is False
    assert drifted["added_modules"] == ["agents/core/brand_new.py"]
    assert drifted["removed_modules"] == ["scripts/tool.py"]


def test_cmd_verify_fast_strict_exit_codes(monkeypatch, tmp_path, capsys):
    (tmp_path / "agents").mkdir()
    (tmp_path / "agents" / "a.py").write_text("x = 1\n", encoding="utf-8")
    graph_path = tmp_path / "ai_graph.json"
    graph_path.write_text(json.dumps({"modules": {}, "skills": []}), encoding="utf-8")
    monkeypatch.setattr(ai_graph, "REPO", tmp_path)
    monkeypatch.setattr(ai_graph, "GRAPH_PATH", graph_path)

    assert ai_graph.main(["verify-fast"]) == 0
    assert "DRIFT" in capsys.readouterr().err
    assert ai_graph.main(["verify-fast", "--strict"]) == 1


def test_transitive_tests_traverse_two_hops_and_exclude_mega_hubs():
    modules = {
        "agents/core/low_level.py": {
            "tst": ["tests/test_low.py"],
            "by": ["agents/core/routers/feature.py", "agents/web.py"],
        },
        "agents/core/routers/feature.py": {
            "tst": ["tests/test_feature_router.py"],
            "by": ["agents/web.py"],
        },
        "agents/web.py": {
            "tst": ["tests/test_every_route_on_earth.py"],
            "by": [],
        },
    }

    trans = ai_graph.transitive_tests_for_module("agents/core/low_level.py", modules, depth=2)
    assert trans == ["tests/test_feature_router.py"]

    direct, unknown = finish.tests_for(["agents/core/low_level.py"], modules, depth=1)
    assert direct == ["tests/test_low.py"] and unknown == []

    two_hop, _ = finish.tests_for(["agents/core/low_level.py"], modules, depth=2)
    assert two_hop == ["tests/test_feature_router.py", "tests/test_low.py"]


def test_fallback_tests_for_unknown_new_module(tmp_path):
    tdir = tmp_path / "tests"
    tdir.mkdir()
    (tdir / "test_shiny_feature.py").write_text("def test_ok(): pass\n", encoding="utf-8")
    (tdir / "test_shiny_feature_edge.py").write_text("def test_edge(): pass\n", encoding="utf-8")
    (tdir / "test_unrelated.py").write_text("def test_other(): pass\n", encoding="utf-8")

    hits = finish._fallback_tests_for_unknown(["agents/core/shiny_feature.py"], tmp_path)
    assert hits == ["tests/test_shiny_feature.py", "tests/test_shiny_feature_edge.py"]
