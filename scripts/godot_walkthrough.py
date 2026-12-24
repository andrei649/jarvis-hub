#!/usr/bin/env python3
"""Check that Nerva reads an edit a person saved in Godot: one edit, one command.

    python scripts/godot_walkthrough.py prepare <empty folder>
    python scripts/godot_walkthrough.py check <folder> --name "<the name you gave the node>"

``prepare`` writes a small disposable project. Open it in Godot, rename the node ``RenameMe`` to a
name you choose (at least 16 characters) and save the scene. ``check`` then starts the repository's
own read-only bridge, scripts/mcp_godot_bridge.py, through Nerva's MCP client and prints PASS or
FAIL, the scene, the node and the SHA-256 of the file that was read.

The bridge reads the saved scene file, not unsaved editor memory: save in Godot before each check.
The name is never sent to the bridge. Exit code: 0 pass, 1 fail, 2 refused before a result.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import shlex
import sys
import unicodedata
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

BRIDGE = Path(__file__).resolve().with_name("mcp_godot_bridge.py")
SERVER, TOOL = "godot-walkthrough", "inspect_godot_scene"
SCENE = "main.tscn"
STAMP = ".nerva-godot-walkthrough.json"
KIND = "nerva-godot-walkthrough"
MIN_NAME = 16
TIMEOUT_S = 30
SAVED_ONLY = "This reads the saved scene file, not unsaved editor memory."

PROJECT_TEXT = """; Disposable project written by scripts/godot_walkthrough.py. Delete it when you are done.
config_version=5

[application]

config/name="Nerva edit check"
run/main_scene="res://main.tscn"
config/features=PackedStringArray("4.7", "GL Compatibility")

[rendering]

renderer/rendering_method="gl_compatibility"
"""
SCENE_TEXT = """[gd_scene format=3]

[node name="Main" type="Node2D"]

[node name="RenameMe" type="Node2D" parent="."]
"""


class Refused(Exception):
    """The command cannot give a result; the text says why and what to do."""


def prepare(folder: Path) -> Path:
    if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
        raise Refused(f"{folder} is not a plain folder. Name a new or an empty one.")
    folder.mkdir(parents=True, exist_ok=True)
    if any(folder.iterdir()):
        raise Refused(f"{folder} is not empty, so nothing was written. Name a new or an empty folder.")
    folder = folder.resolve()
    stamp = json.dumps({"kind": KIND, "version": 1, "folder": str(folder)}, ensure_ascii=False)
    for name, text in (("project.godot", PROJECT_TEXT), (SCENE, SCENE_TEXT), (STAMP, stamp + "\n")):
        (folder / name).write_bytes(text.encode("utf-8"))
    return folder


def prepared(folder: Path) -> Path:
    """*folder* resolved, when ``prepare`` made it and it has not been moved or copied since."""
    refusal = Refused(f"{folder} was not made by this script (or was moved since). "
                      "Run prepare with an empty folder and check that one.")
    stamp = folder / STAMP
    if folder.is_symlink() or stamp.is_symlink() or not stamp.is_file():
        raise refusal
    try:
        made = json.loads(stamp.read_bytes()[:8192].decode("utf-8"))
        if made["kind"] != KIND or not os.path.samefile(made["folder"], folder):
            raise refusal
    except (OSError, ValueError, KeyError, TypeError):
        raise refusal from None
    return folder.resolve()


def _plain(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def checked_name(name: str, *inputs: str) -> str:
    """*name*, when finding it can only mean that the bridge read it from the scene."""
    name = _plain(name.strip())
    if len(name) < MIN_NAME:
        raise Refused(f"The name has {len(name)} characters. Rename the node in Godot to one with at least {MIN_NAME}.")
    if not all(char.isalnum() or char in " _-" for char in name):
        raise Refused("Use only letters, digits, spaces, _ and - in the node name. Godot changes or escapes others.")
    if any(name.casefold() in _plain(text).casefold() for text in inputs):
        raise Refused("The name is already part of the folder path or of the bridge command, so finding it would "
                      "prove nothing. Rename the node in Godot, or prepare a folder with another name.")
    return name


async def read_scene(project: Path) -> dict:
    """What the bridge says about the saved scene, asked through Nerva's own MCP client."""
    from agents.core.mcp.client import MCPManager, MCPServer

    server = MCPServer(SERVER, transport="stdio", command=shlex.join([sys.executable, str(BRIDGE)]),
                       cwd=str(project), trust="read-only", tools_allow=[TOOL],
                       options={"connect_timeout": TIMEOUT_S, "timeout": TIMEOUT_S})
    manager = MCPManager()
    manager.register(server)
    try:
        if not await manager.connect_server(SERVER):
            raise Refused(f"Nerva could not start its Godot bridge ({server.last_error}).")
        rows = [row for row in manager.model_tools() if row["server"] == SERVER and row["tool"] == TOOL]
        if len(rows) != 1 or rows[0]["gated"]:
            raise Refused("Nerva did not offer the bridge's scene tool as a read-only tool.")
        reply = await manager.call_tool(rows[0]["name"], {"project": str(project), "scene_path": SCENE})
    finally:
        await manager.close_all()
    found = reply.get("structuredContent") if isinstance(reply, dict) else None
    if not isinstance(found, dict) or reply.get("isError") or "error" in reply:
        said = [block.get("text", "") for block in (reply or {}).get("content") or [] if isinstance(block, dict)]
        raise Refused(f"The bridge could not read {SCENE}: {' '.join(said) or (reply or {}).get('error')}")
    return found


def check(folder: Path, name: str) -> tuple[bool, list[str]]:
    project = prepared(folder)
    name = checked_name(name, str(folder), str(project), sys.executable, str(BRIDGE))
    found = asyncio.run(read_scene(project))
    if found.get("sha256") != hashlib.sha256((project / SCENE).read_bytes()).hexdigest():
        raise Refused("The scene file changed while it was read. Run check again.")
    nodes = found["nodes"]
    match = next((node for node in nodes if _plain(node["name"]) == name), None)
    lines = [
        "PASS" if match else "FAIL",
        f"Scene: {found['scene']} in {project}",
        f"Node: {name} ({match['type']})" if match else f"Node: {name} is not in the saved scene",
        f"SHA-256: {found['sha256']}",
        f"Godot: {found['engine_version']}",
    ]
    if not match:
        lines.append(f"Saved nodes: {', '.join(node['name'] for node in nodes[:20]) or 'none'}")
        if found["node_count"] > len(nodes):
            lines.append(f"Only the first {len(nodes)} of {found['node_count']} nodes were read.")
        lines.append("Check the spelling, save the scene in Godot (Ctrl+S) and run check again.")
    return match is not None, [*lines, SAVED_ONLY]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check that Nerva reads an edit saved in Godot.", epilog=SAVED_ONLY)
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser("prepare", help="write a small disposable Godot project")
    make.add_argument("folder", type=Path, help="a new or an empty folder")
    read = commands.add_parser("check", help="read the saved scene through Nerva and look for your node",
                               epilog=SAVED_ONLY)
    read.add_argument("folder", type=Path, help="the folder that prepare wrote")
    read.add_argument("--name", required=True, help=f"the node name you saved, at least {MIN_NAME} characters")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    try:
        if args.command == "prepare":
            folder = prepare(args.folder)
            print(f"Prepared {folder}")
            print(f"1. In Godot 4 import {folder / 'project.godot'} and open {SCENE}.")
            print(f"2. Rename the node RenameMe to a name of your own, at least {MIN_NAME} characters, and save (Ctrl+S).")
            print(f'3. Run: python scripts/godot_walkthrough.py check "{folder}" --name "<your node name>"')
            print(SAVED_ONLY)
            return 0
        passed, lines = check(args.folder, args.name)
        print("\n".join(lines))
        return 0 if passed else 1
    except (Refused, OSError) as exc:
        print(f"Refused: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
