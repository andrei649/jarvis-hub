"""Zero-dependency read-only stdio MCP bridge for local Blender (.blend) scenes.

Speaks MCP JSON-RPC 2.0 over stdin/stdout (newline-delimited JSON) and exposes two
read-only tools (`annotations.readOnlyHint = true`) compatible with Nerva's default
`read-only` MCP trust tier and `tests/test_finish_line_professional_tools.py`:

* `list_blend_files` — lists `.blend` files under the project directory (non-symlink,
  bounded depth, header version metadata).
* `inspect_blend_scene` — inspects a `.blend` file inside the project directory. When
  an installed Blender executable is available (`--blender-bin`,
  `NERVA_BLENDER_EXECUTABLE`, or standard install paths), launches Blender headless
  with `--background --factory-startup --disable-autoexec --noaudio` and reads the
  datablock catalog via `bpy.data.libraries.load(..., link=False)` so embedded scripts
  and drivers never execute.
"""

from __future__ import annotations

import argparse
import gzip
import io
import json
import os
import subprocess  # nosec B404 - fixed argv to local Blender executable, shell=False
import sys
import tempfile
from pathlib import Path

PROTOCOL_VERSION = "2025-06-18"
SERVER_INFO = {"name": "nerva-blender-bridge", "version": "1.0.0"}
MAX_BLEND_BYTES = 64 * 1024 * 1024
MAX_FILES = 32
CATEGORIES = ("scenes", "objects", "meshes", "materials", "collections", "cameras", "lights", "actions")

_BLENDER_CHILD_CODE = """\
import json
import sys
import bpy

CATEGORIES = ("scenes", "objects", "meshes", "materials", "collections", "cameras", "lights", "actions")

def main():
    source, destination = sys.argv[sys.argv.index("--") + 1:]
    with bpy.data.libraries.load(source, link=False) as (data_from, _data_to):
        inventory = {
            cat: {"count": len(names), "names": list(names[:100])}
            for cat in CATEGORIES
            for names in (getattr(data_from, cat),)
        }
    payload = {
        "blender_version": bpy.app.version_string,
        "categories": inventory,
    }
    with open(destination, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False)

if __name__ == "__main__":
    main()
"""


def _discover_blender(explicit: str | None = None) -> Path | None:
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    env_bin = (os.environ.get("NERVA_BLENDER_EXECUTABLE") or "").strip()
    if env_bin:
        candidates.append(Path(env_bin))
    if os.name == "nt":
        prog = Path(os.environ.get("PROGRAMFILES") or r"C:\Program Files") / "Blender Foundation"
        if prog.is_dir():
            candidates.extend(sorted(prog.glob("Blender */blender.exe"), reverse=True))
    else:
        candidates.extend([
            Path("/usr/bin/blender"),
            Path("/usr/local/bin/blender"),
            Path("/opt/blender/blender"),
        ])
    for cand in candidates:
        try:
            if cand.is_absolute() and cand.is_file() and os.access(cand, os.X_OK):
                return cand.resolve()
        except OSError:
            continue
    return None


def _read_blend_header(path: Path) -> str | None:
    try:
        with path.open("rb") as fh:
            raw = fh.read(256)
    except OSError:
        return None
    header = raw
    if raw.startswith(b"\x1f\x8b"):
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(raw)) as gz:
                header = gz.read(32)
        except (OSError, EOFError):
            return None
    if raw.startswith(b"\x28\xb5\x2f\xfd"):
        # Blender 3.0+ default Zstandard-compressed .blend stream (RFC 8878 magic 0xFD2FB528 LE).
        return "zstd"
    if len(header) >= 17 and header.startswith(b"BLENDER17") and header[13:17].isdigit():
        return f"{int(header[13:15])}.{int(header[15:17])}"
    if len(header) >= 12 and header.startswith(b"BLENDER") and header[9:12].isdigit():
        return f"{int(header[9:10])}.{header[10:12].decode('ascii', 'replace')}"
    if header.startswith(b"BLENDER"):
        return "unknown"
    return None


def _resolve_project_dir(raw_project: object) -> Path:
    base = Path(str(raw_project)) if isinstance(raw_project, str) and raw_project.strip() else Path.cwd()
    if base.is_symlink():
        raise ValueError("project directory must not be a symlink")
    resolved = base.resolve()
    if not resolved.is_dir():
        raise ValueError(f"project directory not found: {resolved}")
    return resolved


def _find_blend_files(project: Path) -> list[Path]:
    found: list[Path] = []
    for candidate in sorted(project.rglob("*.blend")):
        try:
            rel = candidate.relative_to(project)
            if len(rel.parts) > 3 or candidate.is_symlink():
                continue
            resolved = candidate.resolve()
            if not resolved.is_relative_to(project) or not resolved.is_file():
                continue
            found.append(resolved)
            if len(found) >= MAX_FILES:
                break
        except (OSError, ValueError):
            continue
    return found


def _resolve_blend_target(project: Path, raw_blend: object) -> Path:
    if isinstance(raw_blend, str) and raw_blend.strip():
        candidate = Path(raw_blend)
        if not candidate.is_absolute():
            candidate = project / candidate
        if candidate.is_symlink():
            raise ValueError("blend_path must not be a symlink")
        resolved = candidate.resolve()
        if not resolved.is_relative_to(project):
            raise ValueError("blend_path escapes project directory")
        if not resolved.is_file():
            raise ValueError(f"blend file not found: {raw_blend}")
        return resolved
    files = _find_blend_files(project)
    if not files:
        raise ValueError("no .blend files found in project directory")
    return files[0]


def _inspect_with_blender(blender_bin: Path, blend_file: Path, timeout: float = 8.0) -> dict:
    with tempfile.TemporaryDirectory(prefix="nerva-blend-mcp-") as scratch_str:
        scratch = Path(scratch_str)
        script_path = scratch / "inspect_child.py"
        out_path = scratch / "inventory.json"
        script_path.write_text(_BLENDER_CHILD_CODE, encoding="utf-8")
        env = {
            "HOME": scratch_str,
            "USERPROFILE": scratch_str,
            "TMP": scratch_str,
            "TEMP": scratch_str,
            "TMPDIR": scratch_str,
            "PYTHONNOUSERSITE": "1",
            "BLENDER_USER_CONFIG": scratch_str,
            "BLENDER_USER_SCRIPTS": scratch_str,
            "BLENDER_USER_DATAFILES": scratch_str,
            "BLENDER_SYSTEM_SCRIPTS": "",
            "PATH": str(blender_bin.parent) if os.name == "nt" else "/usr/bin:/bin",
        }
        if os.name == "nt":
            sys_root = os.environ.get("SYSTEMROOT") or r"C:\Windows"
            env["SYSTEMROOT"] = sys_root
            env["PATH"] = f"{blender_bin.parent};{Path(sys_root) / 'System32'}"
        proc = subprocess.run(  # nosec B603
            [
                str(blender_bin),
                "--background",
                "--factory-startup",
                "--disable-autoexec",
                "-noaudio",
                "--python",
                str(script_path),
                "--",
                str(blend_file),
                str(out_path),
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            shell=False,
            env=env,
            cwd=scratch_str,
            timeout=timeout,
            check=False,
        )
        if proc.returncode != 0 or not out_path.is_file():
            stderr_tail = (proc.stderr or proc.stdout or "").strip()[-400:]
            raise RuntimeError(f"Blender exited {proc.returncode}: {stderr_tail}")
        return json.loads(out_path.read_text(encoding="utf-8"))


def _tool_list_blend_files(args: dict) -> dict:
    project = _resolve_project_dir(args.get("project"))
    files = _find_blend_files(project)
    rows = []
    for f in files:
        size = f.stat().st_size
        rows.append({
            "name": f.relative_to(project).as_posix(),
            "bytes": size,
            "file_version": _read_blend_header(f),
        })
    summary = f"Found {len(rows)} .blend file(s) in {project.name}"
    return {
        "content": [{"type": "text", "text": f"{summary}: " + json.dumps(rows, ensure_ascii=False)}],
        "structuredContent": {"project": project.name, "files": rows},
    }


def _tool_inspect_blend_scene(args: dict, explicit_blender: str | None) -> dict:
    project = _resolve_project_dir(args.get("project"))
    blend_file = _resolve_blend_target(project, args.get("blend_path"))
    size = blend_file.stat().st_size
    if size > MAX_BLEND_BYTES:
        raise ValueError(f"blend file exceeds {MAX_BLEND_BYTES} bytes")
    file_version = _read_blend_header(blend_file)
    if file_version is None:
        raise ValueError("not a valid Blender .blend file")
    blender_bin = _discover_blender(explicit_blender)
    if blender_bin is None:
        raise RuntimeError("no local Blender executable found (set --blender-bin or NERVA_BLENDER_EXECUTABLE)")
    inspected = _inspect_with_blender(blender_bin, blend_file)
    structured = {
        "file": blend_file.relative_to(project).as_posix(),
        "bytes": size,
        "file_version": file_version,
        "blender_version": inspected.get("blender_version", ""),
        "categories": inspected.get("categories", {}),
    }
    lines = [
        f"Blend: {structured['file']} (file v{file_version}, Blender {structured['blender_version']})",
    ]
    for cat in CATEGORIES:
        entry = structured["categories"].get(cat) or {"count": 0, "names": []}
        names_preview = ", ".join(entry.get("names", [])[:20])
        lines.append(f"{cat} ({entry.get('count', 0)}): {names_preview}")
    return {
        "content": [{"type": "text", "text": "\n".join(lines)}],
        "structuredContent": structured,
    }


TOOLS_SPEC = [
    {
        "name": "list_blend_files",
        "description": "List .blend files inside the project directory with file sizes and header versions.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Optional project directory path."},
            },
        },
        "annotations": {"readOnlyHint": True},
    },
    {
        "name": "inspect_blend_scene",
        "description": "Inspect scenes, objects, meshes, materials, collections, cameras, lights, and actions in a .blend file without executing scripts.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Optional project directory path."},
                "blend_path": {"type": "string", "description": "Optional relative .blend path inside project."},
            },
        },
        "annotations": {"readOnlyHint": True},
    },
]


def handle_rpc(msg: dict, explicit_blender: str | None = None) -> dict | None:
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
            if name == "list_blend_files":
                res = _tool_list_blend_files(arguments)
            elif name == "inspect_blend_scene":
                res = _tool_inspect_blend_scene(arguments, explicit_blender)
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
    parser = argparse.ArgumentParser(description="Read-only stdio MCP bridge for local Blender .blend scenes.")
    parser.add_argument("--blender-bin", default=None, help="Explicit path to local blender executable")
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
        reply = handle_rpc(msg, explicit_blender=ns.blender_bin)
        if reply is not None:
            sys.stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
