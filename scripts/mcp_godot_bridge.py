"""Zero-dependency read-only stdio MCP bridge for local Godot 4.x projects & scenes.

Speaks MCP JSON-RPC 2.0 over stdin/stdout (newline-delimited JSON) and exposes two
read-only tools (`annotations.readOnlyHint = true`) compatible with Nerva's default
`read-only` MCP trust tier and `tests/test_finish_line_professional_tools.py`:

* `inspect_godot_project` — parses `project.godot` metadata (`config/name`,
  `run/main_scene`, `config/features`, autoloads), probes the local Godot engine
  version when installed (`--godot-bin`, `NERVA_GODOT_EXECUTABLE`, or standard paths),
  and summarizes `.tscn` scenes without executing untrusted GDScript / `@tool` code.
* `inspect_godot_scene` — parses node hierarchy, types, parents, groups, external
  resources, and string properties from a `.tscn` scene (or `run/main_scene` / first
  scene in the project).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess  # nosec B404 - fixed argv to local Godot executable (--version), shell=False
import sys
from pathlib import Path

PROTOCOL_VERSION = "2025-06-18"
SERVER_INFO = {"name": "nerva-godot-bridge", "version": "1.0.0"}
MAX_PROJECT_BYTES = 2 * 1024 * 1024
MAX_SCENE_BYTES = 4 * 1024 * 1024
MAX_SCENES = 32

_SECTION_RE = re.compile(r"^\[([a-zA-Z0-9_]+)(?:\s+(.*))?\]$")
_ATTR_RE = re.compile(r'([a-zA-Z0-9_/]+)\s*=\s*("[^"]*"|\[[^\]]*\]|[^\s]+)')
_KV_RE = re.compile(r'^([a-zA-Z0-9_/\.]+)\s*=\s*(.+)$')


def _discover_godot(explicit: str | None = None) -> Path | None:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    env_bin = (os.environ.get("NERVA_GODOT_EXECUTABLE") or "").strip()
    if env_bin:
        candidates.append(Path(env_bin))
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA") or ""
        roots = []
        if local_app:
            roots.append(Path(local_app) / "Microsoft" / "WinGet" / "Packages")
        users_dir = Path(r"C:\Users")
        if users_dir.is_dir():
            for u in sorted(users_dir.iterdir()):
                pkg = u / "AppData" / "Local" / "Microsoft" / "WinGet" / "Packages"
                if pkg.is_dir():
                    roots.append(pkg)
        for root in roots:
            if root.is_dir():
                candidates.extend(sorted(root.glob("GodotEngine*/*/*console.exe"), reverse=True))
                candidates.extend(sorted(root.glob("GodotEngine*/*/*Godot*.exe"), reverse=True))
        prog = Path(os.environ.get("PROGRAMFILES") or r"C:\Program Files")
        if prog.is_dir():
            candidates.extend(sorted(prog.glob("Godot*/*Godot*.exe"), reverse=True))
    else:
        candidates.extend([
            Path("/usr/bin/godot"),
            Path("/usr/local/bin/godot"),
            Path("/opt/godot/godot"),
        ])
    for cand in candidates:
        try:
            if cand.is_absolute() and cand.is_file() and os.access(cand, os.X_OK):
                return cand.resolve()
        except OSError:
            continue
    return None


def _probe_godot_version(godot_bin: Path | None) -> str:
    if godot_bin is None:
        return "unavailable"
    try:
        proc = subprocess.run(  # nosec B603
            [str(godot_bin), "--version"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            shell=False,
            timeout=4.0,
            check=False,
        )
        out = (proc.stdout or proc.stderr or "").strip().splitlines()
        return out[0].strip()[:120] if out else "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unavailable"


def _unquote(raw: str) -> str:
    val = raw.strip()
    if len(val) >= 2 and val[0] == '"' and val[-1] == '"':
        return val[1:-1].replace('\\"', '"').replace("\\n", "\n")
    return val


def _resolve_project_dir(raw_project: object) -> Path:
    base = Path(str(raw_project)) if isinstance(raw_project, str) and raw_project.strip() else Path.cwd()
    if base.is_symlink():
        raise ValueError("project directory must not be a symlink")
    resolved = base.resolve()
    if not resolved.is_dir():
        raise ValueError(f"project directory not found: {resolved}")
    proj_file = resolved / "project.godot"
    if not proj_file.is_file() or proj_file.is_symlink():
        raise ValueError(f"project.godot not found in {resolved}")
    if proj_file.stat().st_size > MAX_PROJECT_BYTES:
        raise ValueError("project.godot exceeds maximum size")
    return resolved


def parse_project_godot(project: Path) -> dict:
    text = (project / "project.godot").read_text(encoding="utf-8-sig", errors="replace")
    section = "root"
    name = project.name
    main_scene = ""
    features: list[str] = []
    autoloads: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(";"):
            continue
        sec_m = _SECTION_RE.match(line)
        if sec_m:
            section = sec_m.group(1)
            continue
        kv_m = _KV_RE.match(line)
        if not kv_m:
            continue
        key, raw_val = kv_m.group(1), kv_m.group(2).strip()
        if section == "application" and key == "config/name":
            name = _unquote(raw_val)
        elif section == "application" and key == "run/main_scene":
            main_scene = _unquote(raw_val)
        elif section == "application" and key == "config/features":
            features = [_unquote(m.group(0)) for m in re.finditer(r'"[^"]*"', raw_val)]
        elif section == "autoload":
            autoloads[key] = _unquote(raw_val)
    return {
        "project_name": name,
        "main_scene": main_scene,
        "features": features,
        "autoloads": autoloads,
    }


def _find_tscn_files(project: Path) -> list[Path]:
    scenes: list[Path] = []
    for candidate in sorted(project.rglob("*.tscn")):
        try:
            rel = candidate.relative_to(project)
            if len(rel.parts) > 5 or candidate.is_symlink():
                continue
            resolved = candidate.resolve()
            if not resolved.is_relative_to(project) or not resolved.is_file():
                continue
            scenes.append(resolved)
            if len(scenes) >= MAX_SCENES:
                break
        except (OSError, ValueError):
            continue
    return scenes


def _resolve_scene_path(project: Path, raw_scene: object, main_scene: str) -> Path:
    target_rel = ""
    if isinstance(raw_scene, str) and raw_scene.strip():
        target_rel = raw_scene.strip()
    elif main_scene.startswith("res://"):
        target_rel = main_scene[len("res://"):]
    if target_rel:
        if target_rel.startswith("res://"):
            target_rel = target_rel[len("res://"):]
        candidate = Path(target_rel)
        if not candidate.is_absolute():
            candidate = project / candidate
        if candidate.is_symlink():
            raise ValueError("scene_path must not be a symlink")
        resolved = candidate.resolve()
        if not resolved.is_relative_to(project) or not resolved.is_file():
            raise ValueError(f"scene not found inside project: {target_rel}")
        return resolved
    scenes = _find_tscn_files(project)
    if not scenes:
        raise ValueError("no .tscn scenes found in Godot project")
    return scenes[0]


def parse_tscn(scene_file: Path, project: Path) -> dict:
    size = scene_file.stat().st_size
    if size > MAX_SCENE_BYTES:
        raise ValueError(f"scene exceeds {MAX_SCENE_BYTES} bytes")
    raw = scene_file.read_bytes()
    text = raw.decode("utf-8-sig", errors="replace")
    nodes: list[dict] = []
    ext_resources: list[dict] = []
    current_node: dict | None = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(";"):
            continue
        sec_m = _SECTION_RE.match(line)
        if sec_m:
            kind = sec_m.group(1)
            attrs_raw = sec_m.group(2) or ""
            attrs = {m.group(1): _unquote(m.group(2)) for m in _ATTR_RE.finditer(attrs_raw)}
            current_node = None
            if kind == "node":
                groups_raw = attrs.get("groups", "")
                groups = [_unquote(m.group(0)) for m in re.finditer(r'"[^"]*"', groups_raw)]
                current_node = {
                    "name": attrs.get("name", ""),
                    "type": attrs.get("type", "Instance"),
                    "parent": attrs.get("parent", ""),
                    "groups": groups,
                    "properties": {},
                }
                nodes.append(current_node)
            elif kind == "ext_resource" and len(ext_resources) < 64:
                ext_resources.append({
                    "id": attrs.get("id", ""),
                    "type": attrs.get("type", ""),
                    "path": attrs.get("path", ""),
                })
            continue
        if current_node is not None and len(current_node["properties"]) < 24:
            kv_m = _KV_RE.match(line)
            if kv_m:
                prop_key, prop_val = kv_m.group(1), kv_m.group(2).strip()
                if prop_val.startswith('"') and prop_val.endswith('"'):
                    current_node["properties"][prop_key] = _unquote(prop_val)[:200]
    return {
        "scene": "res://" + scene_file.relative_to(project).as_posix(),
        "bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "node_count": len(nodes),
        "nodes": nodes[:200],
        "ext_resources": ext_resources,
    }


def _tool_inspect_project(args: dict, explicit_godot: str | None) -> dict:
    project = _resolve_project_dir(args.get("project"))
    meta = parse_project_godot(project)
    godot_bin = _discover_godot(explicit_godot)
    engine_version = _probe_godot_version(godot_bin)
    scenes = _find_tscn_files(project)
    scene_summaries = []
    for s in scenes:
        parsed = parse_tscn(s, project)
        scene_summaries.append({
            "scene": parsed["scene"],
            "node_count": parsed["node_count"],
            "root_node": parsed["nodes"][0]["name"] if parsed["nodes"] else "",
            "node_names": [n["name"] for n in parsed["nodes"][:40]],
        })
    structured = {
        **meta,
        "engine_version": engine_version,
        "scenes": scene_summaries,
    }
    lines = [
        f"Godot Project: {meta['project_name']} (engine: {engine_version})",
        f"Main scene: {meta['main_scene'] or 'unset'} | Scenes: {len(scene_summaries)}",
    ]
    for item in scene_summaries:
        lines.append(f"  {item['scene']} ({item['node_count']} nodes): {', '.join(item['node_names'])}")
    return {
        "content": [{"type": "text", "text": "\n".join(lines)}],
        "structuredContent": structured,
    }


def _tool_inspect_scene(args: dict, explicit_godot: str | None) -> dict:
    project = _resolve_project_dir(args.get("project"))
    meta = parse_project_godot(project)
    scene_file = _resolve_scene_path(project, args.get("scene_path"), meta["main_scene"])
    parsed = parse_tscn(scene_file, project)
    godot_bin = _discover_godot(explicit_godot)
    engine_version = _probe_godot_version(godot_bin)
    structured = {
        "project_name": meta["project_name"],
        "engine_version": engine_version,
        **parsed,
    }
    lines = [
        f"Scene: {parsed['scene']} in {meta['project_name']} (Godot {engine_version})",
        f"Nodes ({parsed['node_count']}):",
    ]
    for node in parsed["nodes"]:
        parent_str = f" parent={node['parent']}" if node["parent"] else " [root]"
        props_str = f" props={json.dumps(node['properties'], ensure_ascii=False)}" if node["properties"] else ""
        lines.append(f"  - {node['name']} ({node['type']}){parent_str}{props_str}")
    return {
        "content": [{"type": "text", "text": "\n".join(lines)}],
        "structuredContent": structured,
    }


TOOLS_SPEC = [
    {
        "name": "inspect_godot_project",
        "description": "Inspect project.godot configuration, engine version, and .tscn scene inventory without executing scripts.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Optional Godot project directory path."},
            },
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "inspect_godot_scene",
        "description": "Inspect the node hierarchy, external resources, and properties of a Godot .tscn scene.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Optional Godot project directory path."},
                "scene_path": {"type": "string", "description": "Optional res:// or relative .tscn path."},
            },
        },
        "annotations": {"readOnlyHint": True},
    },
]


def handle_rpc(msg: dict, explicit_godot: str | None = None) -> dict | None:
    rid = msg.get("id")
    method = msg.get("method")
    params = msg.get("params") or {}
    if rid is None:
        return None
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": rid,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": rid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": rid, "result": {"tools": TOOLS_SPEC}}
    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": "arguments must be an object"}}
        try:
            if name == "inspect_godot_project":
                res = _tool_inspect_project(arguments, explicit_godot)
            elif name == "inspect_godot_scene":
                res = _tool_inspect_scene(arguments, explicit_godot)
            else:
                return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"unknown tool: {name}"}}
            return {"jsonrpc": "2.0", "id": rid, "result": res}
        except Exception as exc:  # noqa: BLE001
            return {
                "jsonrpc": "2.0",
                "id": rid,
                "result": {
                    "isError": True,
                    "content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}],
                },
            }
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"method not found: {method}"}}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only stdio MCP bridge for local Godot 4.x projects.")
    parser.add_argument("--godot-bin", default=None, help="Explicit path to local Godot executable")
    ns = parser.parse_args(argv)
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict):
            continue
        reply = handle_rpc(msg, explicit_godot=ns.godot_bin)
        if reply is not None:
            sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
