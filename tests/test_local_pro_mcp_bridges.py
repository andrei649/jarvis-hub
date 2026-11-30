"""C1 — Hermetic and MCP-client tests for scripts/mcp_blender_bridge.py and scripts/mcp_godot_bridge.py."""

from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path

import pytest

from agents.core.mcp.client import MCPManager, MCPServer
from scripts import mcp_blender_bridge, mcp_godot_bridge

REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.asyncio
async def test_godot_mcp_bridge_reads_scene_under_readonly_trust(tmp_path):
    project = tmp_path / "godot-demo"
    project.mkdir()
    marker = "HeroBeacon_Marker_98412"
    (project / "project.godot").write_text(
        '; Engine configuration file.\n'
        'config_version=5\n\n'
        '[application]\n'
        'config/name="Disposable Arena"\n'
        'run/main_scene="res://scenes/main.tscn"\n'
        'config/features=PackedStringArray("4.7", "Forward Plus")\n',
        encoding="utf-8",
    )
    scenes_dir = project / "scenes"
    scenes_dir.mkdir()
    (scenes_dir / "main.tscn").write_text(
        '[gd_scene format=3 uid="uid://demo1"]\n\n'
        '[node name="WorldRoot" type="Node3D"]\n\n'
        f'[node name="{marker}" type="MeshInstance3D" parent="." groups=["interactable"]]\n'
        'label_hint = "safe-probe-hint"\n',
        encoding="utf-8",
    )

    bridge = REPO_ROOT / "scripts" / "mcp_godot_bridge.py"
    server = MCPServer(
        "godot",
        transport="stdio",
        command=shlex.join([sys.executable, str(bridge)]),
        cwd=str(project),
        trust="read-only",
        tools_allow=["inspect_godot_scene", "inspect_godot_project"],
        options={"connect_timeout": 10, "timeout": 10},
    )
    manager = MCPManager()
    manager.register(server)
    try:
        assert await manager.connect_server("godot")
        tools = {row["tool"]: row for row in manager.model_tools() if row["server"] == "godot"}
        assert set(tools) == {"inspect_godot_scene", "inspect_godot_project"}
        assert tools["inspect_godot_scene"]["gated"] is False
        result = await manager.call_tool(tools["inspect_godot_scene"]["name"], {})
        assert not result.get("isError")
        structured = result["structuredContent"]
        assert structured["project_name"] == "Disposable Arena"
        assert structured["scene"] == "res://scenes/main.tscn"
        node_names = [n["name"] for n in structured["nodes"]]
        assert marker in node_names
    finally:
        await manager.close_all()


def test_godot_bridge_rejects_traversal_outside_project(tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    (project / "project.godot").write_text('[application]\nconfig/name="P"\n', encoding="utf-8")
    outside = tmp_path / "secret.tscn"
    outside.write_text('[gd_scene format=3]\n[node name="Secret" type="Node"]\n', encoding="utf-8")

    reply = mcp_godot_bridge.handle_rpc({
        "jsonrpc": "2.0",
        "id": 7,
        "method": "tools/call",
        "params": {
            "name": "inspect_godot_scene",
            "arguments": {"project": str(project), "scene_path": "../secret.tscn"},
        },
    })
    assert reply["result"]["isError"] is True
    assert "not found inside project" in reply["result"]["content"][0]["text"]


@pytest.mark.asyncio
async def test_blender_mcp_bridge_lists_blend_files_and_validates_headers(tmp_path, monkeypatch):
    project = tmp_path / "blend-proj"
    project.mkdir()
    blend = project / "asset.blend"
    blend.write_bytes(b"BLENDER-v503" + b"\x00" * 64)

    bridge = REPO_ROOT / "scripts" / "mcp_blender_bridge.py"
    server = MCPServer(
        "blender",
        transport="stdio",
        command=shlex.join([sys.executable, str(bridge)]),
        cwd=str(project),
        trust="read-only",
        tools_allow=["list_blend_files", "inspect_blend_scene"],
        options={"connect_timeout": 10, "timeout": 10},
    )
    manager = MCPManager()
    manager.register(server)
    try:
        assert await manager.connect_server("blender")
        tools = {row["tool"]: row for row in manager.model_tools() if row["server"] == "blender"}
        assert set(tools) == {"list_blend_files", "inspect_blend_scene"}
        assert tools["list_blend_files"]["gated"] is False
        listed = await manager.call_tool(tools["list_blend_files"]["name"], {})
        assert not listed.get("isError")
        files = listed["structuredContent"]["files"]
        assert files == [{"name": "asset.blend", "bytes": 76, "file_version": "5.03"}]
    finally:
        await manager.close_all()

    monkeypatch.setattr(
        mcp_blender_bridge,
        "_discover_blender",
        lambda explicit=None: Path(sys.executable),
    )
    monkeypatch.setattr(
        mcp_blender_bridge,
        "_inspect_with_blender",
        lambda binary, path, timeout=8.0: {
            "blender_version": "5.3.0",
            "categories": {
                cat: {"count": 1 if cat == "objects" else 0, "names": ["ProbeCube_2026"] if cat == "objects" else []}
                for cat in mcp_blender_bridge.CATEGORIES
            },
        },
    )
    rpc = mcp_blender_bridge.handle_rpc({
        "jsonrpc": "2.0",
        "id": 9,
        "method": "tools/call",
        "params": {"name": "inspect_blend_scene", "arguments": {"project": str(project)}},
    })
    assert not rpc["result"].get("isError")
    assert "ProbeCube_2026" in rpc["result"]["content"][0]["text"]


def test_blender_bridge_rejects_traversal_and_non_blend_magic(tmp_path):
    project = tmp_path / "blend-proj"
    project.mkdir()
    fake = project / "fake.blend"
    fake.write_bytes(b"NOT_A_BLEND_FILE")

    bad_magic = mcp_blender_bridge.handle_rpc({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "inspect_blend_scene", "arguments": {"project": str(project), "blend_path": "fake.blend"}},
    })
    assert bad_magic["result"]["isError"] is True
    assert "not a valid Blender" in bad_magic["result"]["content"][0]["text"]

    escape = mcp_blender_bridge.handle_rpc({
        "jsonrpc": "2.0",
        "id": 2,
        "method": "tools/call",
        "params": {"name": "inspect_blend_scene", "arguments": {"project": str(project), "blend_path": "../outside.blend"}},
    })
    assert escape["result"]["isError"] is True
    assert "escapes project directory" in escape["result"]["content"][0]["text"]

    zstd_blend = project / "compressed53.blend"
    zstd_blend.write_bytes(b"\x28\xb5\x2f\xfd" + b"\x00" * 32)
    assert mcp_blender_bridge._read_blend_header(zstd_blend) == "zstd"
