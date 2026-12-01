#!/usr/bin/env python3
"""AI-first codebase graph builder and sub-50ms structural query CLI.

Replaces blind multi-step grep/read exploration across 800+ Python modules,
115 FastAPI routers, 900+ HTTP routes, 200+ frontend TypeScript files, and
1,400+ test files with one deterministic structural graph (`docs/ai_graph.json`).

Commands (all print compact, token-frugal text < 2 KB by default, or `--json`):

    python scripts/ai_graph.py stats             # counts & posture overview
    python scripts/ai_graph.py domains           # domain clusters & hub entrypoints
    python scripts/ai_graph.py find <term>       # search modules, symbols, routes, skills, env
    python scripts/ai_graph.py impact <target>   # 1-hop imports, imported_by, routes, env, caps, direct+2-hop tests
    python scripts/ai_graph.py route <pattern>   # HTTP route -> router:line, guards, frontend callers
    python scripts/ai_graph.py traps             # planner-only, POSIX-only, optional-dep & capped modules
    python scripts/ai_graph.py verify-fast       # <50ms structural drift check vs disk (--strict exits 1)
    python scripts/ai_graph.py build [--check]   # regenerate or verify docs/ai_graph.json

Stdlib only; zero runtime dependencies; never reads `.env` or secret values.
"""
from __future__ import annotations

import argparse
import ast
import collections
import contextlib
import json
import re
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
GRAPH_PATH = REPO / "docs" / "ai_graph.json"
LOCAL_MAP_PATH = REPO / "docs" / "AI_MAP.md"
CLOUD_MAP_PATH = REPO / "docs" / "AI_MAP_CLOUD.md"

BUDGET_LOCAL_TOKENS = 8_000
BUDGET_CLOUD_TOKENS = 80_000

_LEGACY_PFX = "JARVIS" + "_"
_CANON_PFX = "NERVA" + "_"
_ENV_GETTERS = frozenset({
    "env_flag", "env_str", "env_int", "env_float",
    "env_list", "env_json_object", "env_int_map",
})
_HTTP_METHODS = frozenset({"get", "post", "put", "patch", "delete", "websocket"})
_SKIP_DIRS = frozenset({
    ".git", ".hg", ".svn", "__pycache__", ".venv", "venv", "env",
    "node_modules", ".mypy_cache", ".pytest_cache", ".ruff_cache",
    "build", "dist", ".worktrees", ".claude", "memory_logs",
})
_CAP_RE = re.compile(
    r"^(?:_)?(?:MAX|MIN|DEFAULT)_[A-Z0-9_]*(?:BYTES|MB|CHARS|PAGES|ROWS|CELLS|VERTICES|FACES|OBJECTS|FILES|SIZE|LIMIT|FRAMES|SECONDS|TIMEOUT)[A-Z0-9_]*$"
)
_API_PATH_RE = re.compile(r"""['"`](/api/[a-zA-Z0-9_./${}-]+)['"`]""")
_NORM_PARAM_RE = re.compile(r"(?:\$\{[^}]+\}|\{[^}]+\})")


def _first_doc_line(tree: ast.AST, limit: int = 140) -> str:
    try:
        doc = ast.get_docstring(tree) or ""
    except Exception:
        return ""
    for raw in doc.splitlines():
        line = " ".join(raw.strip().split())
        if line:
            return line[:limit]
    return ""


def _infer_domain(rel: str) -> str:
    if rel.startswith("apps/jarvis-os/"):
        return "jarvis-os"
    if rel.startswith("scripts/"):
        return "scripts"
    if rel.startswith("agents/vendor/"):
        return "vendor"
    if rel.startswith("agents/cli/"):
        return "cli"
    if rel.startswith("agents/core/"):
        sub = rel[len("agents/core/"):]
        if "/" in sub:
            return sub.split("/", 1)[0]
        stem = Path(sub).stem
        for tag, keys in (
            ("browser", ("browser",)),
            ("desktop", ("desktop", "screen_")),
            ("blender-office", ("blender", "office_", "document_formats", "local_docs")),
            ("media", ("video_", "image_", "cloud_image")),
            ("checkpoints", ("checkpoint", "file_checkpoint")),
            ("files-web", ("file_tools", "file_browser", "web_tools", "archive_safe")),
            ("orchestration", ("orchestrator", "agent", "router", "app_state", "config")),
        ):
            if any(k in stem for k in keys):
                return tag
        return "core"
    return "entry"


def _canon_env_name(raw: str) -> str:
    if raw.startswith(_LEGACY_PFX):
        return _CANON_PFX + raw[len(_LEGACY_PFX):]
    return raw


def _resolve_import(importer_rel: str, module: str | None, level: int, module_map: dict[str, str]) -> list[str]:
    results: list[str] = []
    if level > 0:
        parts = list(Path(importer_rel).parts[:-1])
        if Path(importer_rel).name == "__init__.py":
            base_parts = parts[: len(parts) - (level - 1)] if level > 1 else parts
        else:
            base_parts = parts[: max(0, len(parts) - (level - 1))]
        prefix = ".".join(base_parts)
        full = f"{prefix}.{module}" if (prefix and module) else (prefix or module or "")
    else:
        full = module or ""
    if not full:
        return results
    if full in module_map:
        results.append(module_map[full])
    elif full.startswith("core.") and f"agents.{full}" in module_map:
        results.append(module_map[f"agents.{full}"])
    return results


def _eval_num(node: ast.AST) -> int | float | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        val = _eval_num(node.operand)
        return -val if val is not None else None
    if isinstance(node, ast.BinOp):
        left, right = _eval_num(node.left), _eval_num(node.right)
        if left is not None and right is not None:
            if isinstance(node.op, ast.Mult):
                return left * right
            if isinstance(node.op, ast.Add):
                return left + right
            if isinstance(node.op, ast.Sub):
                return left - right
            if isinstance(node.op, ast.FloorDiv) and right != 0:
                return left // right
    return None


def _norm_route_key(path: str) -> str:
    clean = path.split("?", 1)[0].rstrip("/") or "/"
    return _NORM_PARAM_RE.sub("{}", clean)


def _scan_frontend_surface(root: Path) -> tuple[dict[str, list[str]], list[dict[str, Any]]]:
    by_norm: dict[str, set[str]] = collections.defaultdict(set)
    ui_files: list[dict[str, Any]] = []
    fe_roots = [root / "frontend" / "src", root / "apps" / "jarvis-os" / "public"]
    for base in fe_roots:
        if not base.exists():
            continue
        for path in sorted(base.rglob("*")):
            if not path.is_file() or path.suffix not in {".ts", ".tsx", ".js"}:
                continue
            rel_parts = path.relative_to(root).parts
            if any(part in _SKIP_DIRS or part in {"test", "vendor"} or ".test." in path.name or ".spec." in path.name
                   for part in rel_parts):
                continue
            rel = path.relative_to(root).as_posix()
            if rel.endswith("/schema.gen.ts"):
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            api_hits = sorted({_norm_route_key(m) for m in _API_PATH_RE.findall(text)})
            for norm in api_hits:
                by_norm[norm].add(rel)
            ui_files.append({
                "f": rel,
                "l": len(text.splitlines()),
                **({"apis": api_hits[:6], "api_n": len(api_hits)} if api_hits else {}),
            })
    return {k: sorted(v) for k, v in by_norm.items()}, ui_files


_TOOL_REG_RE = re.compile(
    r"""(?:\.register_tool|\.register|ToolSpec)\s*\(\s*(?:name\s*=\s*)?['"]([a-z][a-z0-9_]{2,45})['"]"""
    r"""|['"]type['"]\s*:\s*['"]function['"][^{]{0,80}\{\s*['"]name['"]\s*:\s*['"]([a-z][a-z0-9_]{2,45})['"]"""
)


def _scan_model_tools(root: Path) -> list[dict[str, Any]]:
    seen: dict[str, dict[str, Any]] = {}
    core = root / "agents" / "core"
    if not core.is_dir():
        return []
    for p in sorted(core.rglob("*.py")):
        rel_parts = p.relative_to(root).parts
        if any(part in _SKIP_DIRS for part in rel_parts):
            continue
        rel = p.relative_to(root).as_posix()
        if "observability/" in rel:
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for m in _TOOL_REG_RE.finditer(text):
            tname = m.group(1) or m.group(2)
            if tname and tname not in {"echo", "time", "toolrpc"} and tname not in seen:
                lineno = text.count("\n", 0, m.start()) + 1
                seen[tname] = {"n": tname, "f": rel, "l": lineno}
    return [seen[k] for k in sorted(seen)]


def _scan_skills(root: Path) -> list[dict[str, str]]:
    skills_dir = root / "skills"
    out: list[dict[str, str]] = []
    if not skills_dir.is_dir():
        return out
    for md in sorted(skills_dir.glob("*/SKILL.md")):
        try:
            text = md.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        desc = ""
        for line in text.splitlines():
            s = line.strip()
            if s.lower().startswith("description:"):
                desc = s.split(":", 1)[1].strip().strip('"').strip("'")
                break
        if not desc:
            for line in text.splitlines():
                s = line.strip()
                if s and not s.startswith(("---", "#")):
                    desc = s
                    break
        out.append({
            "name": md.parent.name,
            "path": md.relative_to(root).as_posix(),
            "desc": desc[:140],
        })
    return out


def _scan_agents_roster(root: Path) -> list[dict[str, Any]]:
    roster_file = root / "agents" / "_system" / "agents.yaml"
    if not roster_file.is_file():
        return []
    try:
        text = roster_file.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return []
    # Lightweight indentation-aware scan so pyyaml is not required
    agents_out: list[dict[str, Any]] = []
    in_agents = False
    current: dict[str, Any] | None = None
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        stripped = raw.strip()
        if indent == 0:
            in_agents = stripped.startswith("agents:")
            current = None
            continue
        if not in_agents:
            continue
        if indent == 2 and stripped.endswith(":"):
            aid = stripped[:-1].strip()
            current = {"id": aid}
            agents_out.append(current)
        elif indent == 4 and current is not None and ":" in stripped:
            k, v = stripped.split(":", 1)
            k = k.strip()
            val = v.split("#", 1)[0].strip().strip('"').strip("'")
            if k in {"tier", "role", "status", "llm_policy"} and val:
                current[k] = val
    return agents_out


def build_graph(root: Path = REPO) -> dict[str, Any]:
    py_files: list[Path] = []
    for base_name in ("agents", "apps/jarvis-os", "scripts"):
        base = root / base_name
        if not base.exists():
            continue
        for p in sorted(base.rglob("*.py")):
            rel_parts = p.relative_to(root).parts
            if any(part in _SKIP_DIRS for part in rel_parts):
                continue
            py_files.append(p)
    if (root / "serve.py").is_file():
        py_files.append(root / "serve.py")

    # Extract mount prefixes from agents/web.py include_router(...) calls if present
    mounted_prefixes: dict[str, str] = {}
    web_py = root / "agents" / "web.py"
    if web_py.is_file():
        try:
            wtxt = web_py.read_text(encoding="utf-8", errors="ignore")
            for m in re.finditer(r"include_router\(\s*([a-zA-Z0-9_]+)\.router(?:\s*,\s*prefix=['\"]([^'\"]+)['\"])?", wtxt):
                mod_alias, pfx = m.group(1), m.group(2) or ""
                if pfx:
                    mounted_prefixes[f"agents/core/routers/{mod_alias}.py"] = pfx
        except OSError:
            pass

    module_map: dict[str, str] = {}
    for p in py_files:
        rel = p.relative_to(root).as_posix()
        no_ext = rel[:-3]
        dotted = no_ext.replace("/", ".")
        if dotted.endswith(".__init__"):
            dotted = dotted[: -len(".__init__")]
        module_map[dotted] = rel

    fe_calls, ui_files = _scan_frontend_surface(root)
    modules: dict[str, dict[str, Any]] = {}
    routes: list[dict[str, Any]] = []

    for p in py_files:
        rel = p.relative_to(root).as_posix()
        try:
            source = p.read_text(encoding="utf-8")
            tree = ast.parse(source)
        except (OSError, SyntaxError, UnicodeDecodeError):
            continue

        lines_count = len(source.splitlines())
        doc = _first_doc_line(tree)
        domain = _infer_domain(rel)

        # Posture heuristics
        lower_head = "\n".join(source.splitlines()[:40]).lower()
        if rel == "scripts/ai_graph.py":
            posture = "live"
        elif "offline planner" in lower_head or "generated: false" in lower_head or "governed asset pipeline planner" in lower_head:
            posture = "planner_only"
        elif ('sys.platform != "win32"' in source and "HISTORY_SUPPORTED" in source) or (
            "require a POSIX" in source or "assumed to be a POSIX shell" in source
        ):
            posture = "posix_only"
        elif domain == "vendor":
            posture = "vendor"
        else:
            posture = "live"

        symbols: list[dict[str, Any]] = []
        imports_set: set[str] = set()
        env_set: set[str] = set()
        caps: dict[str, int | float] = {}
        opt_deps: set[str] = set()
        os_gates: list[int] = []
        router_prefixes: dict[str, str] = {}

        # Top-level scan for router prefixes, symbols, caps, optional imports
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if not node.name.startswith("_") or node.name in {"_read_scoped", "_prepare_scoped_video"}:
                    symbols.append({
                        "n": node.name,
                        "k": "async" if isinstance(node, ast.AsyncFunctionDef) else "fn",
                        "l": node.lineno,
                    })
            elif isinstance(node, ast.ClassDef):
                if not node.name.startswith("_"):
                    symbols.append({"n": node.name, "k": "class", "l": node.lineno})
            elif isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                tname = node.targets[0].id
                if _CAP_RE.match(tname):
                    num = _eval_num(node.value)
                    if num is not None:
                        caps[tname] = num
                if isinstance(node.value, ast.Call):
                    fn_name = (node.value.func.id if isinstance(node.value.func, ast.Name)
                               else node.value.func.attr if isinstance(node.value.func, ast.Attribute) else "")
                    if fn_name == "APIRouter":
                        pfx = ""
                        for kw in node.value.keywords:
                            if kw.arg == "prefix" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                                pfx = kw.value.value
                        router_prefixes[tname] = pfx
            elif isinstance(node, ast.Try):
                catches_import = any(
                    isinstance(h.type, ast.Name) and h.type.id in {"ImportError", "ModuleNotFoundError"}
                    for h in node.handlers
                )
                if catches_import:
                    ignore_opt = {"fcntl", "msvcrt", "termios", "tty", "pty", "pwd", "grp", "resource", "agents", "winreg"}
                    for stmt in node.body:
                        if isinstance(stmt, ast.Import):
                            for alias in stmt.names:
                                pkg = alias.name.split(".", 1)[0]
                                if pkg not in ignore_opt:
                                    opt_deps.add(pkg)
                        elif isinstance(stmt, ast.ImportFrom) and stmt.module and stmt.level == 0:
                            pkg = stmt.module.split(".", 1)[0]
                            if pkg not in ignore_opt:
                                opt_deps.add(pkg)

        # Deep AST walk for imports, env reads, OS gates, and FastAPI route decorators
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    for resolved in _resolve_import(rel, alias.name, 0, module_map):
                        if resolved != rel:
                            imports_set.add(resolved)
            elif isinstance(node, ast.ImportFrom):
                base_hits = _resolve_import(rel, node.module, node.level, module_map)
                for hit in base_hits:
                    if hit != rel:
                        imports_set.add(hit)
                for alias in node.names:
                    sub_mod = f"{node.module}.{alias.name}" if node.module else alias.name
                    for hit in _resolve_import(rel, sub_mod, node.level, module_map):
                        if hit != rel:
                            imports_set.add(hit)
            elif isinstance(node, ast.Call):
                fn = node.func
                fname = fn.id if isinstance(fn, ast.Name) else fn.attr if isinstance(fn, ast.Attribute) else ""
                if fname in _ENV_GETTERS and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    env_set.add(_canon_env_name(node.args[0].value))
            elif isinstance(node, ast.Compare):
                left = node.left
                if (isinstance(left, ast.Attribute) and isinstance(left.value, ast.Name)
                        and (left.value.id, left.attr) in {("os", "name"), ("sys", "platform")}
                        and hasattr(node, "lineno")):
                    os_gates.append(node.lineno)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.decorator_list:
                for dec in node.decorator_list:
                    if not (isinstance(dec, ast.Call) and isinstance(dec.func, ast.Attribute)):
                        continue
                    method = dec.func.attr.lower()
                    owner = dec.func.value.id if isinstance(dec.func.value, ast.Name) else ""
                    if method not in _HTTP_METHODS or not (owner in router_prefixes or owner == "app"):
                        continue
                    sub_path = ""
                    if dec.args and isinstance(dec.args[0], ast.Constant) and isinstance(dec.args[0].value, str):
                        sub_path = dec.args[0].value
                    base_pfx = router_prefixes.get(owner, "") or mounted_prefixes.get(rel, "")
                    full_path = (base_pfx + sub_path) or "/"
                    guards: list[str] = []
                    for kw in dec.keywords:
                        if kw.arg == "dependencies":
                            txt = ast.unparse(kw.value) if hasattr(ast, "unparse") else ""
                            for g in ("admin_guard", "user_guard", "direct_local_owner"):
                                if g in txt:
                                    guards.append(g)
                    for arg in node.args.args + node.args.kwonlyargs:
                        if arg.annotation is not None:
                            txt = ast.unparse(arg.annotation) if hasattr(ast, "unparse") else ""
                            for g in ("admin_guard", "user_guard", "direct_local_owner"):
                                if g in txt and g not in guards:
                                    guards.append(g)
                    ui_callers = fe_calls.get(_norm_route_key(full_path), [])
                    routes.append({
                        "m": method.upper(),
                        "p": full_path,
                        "f": rel,
                        "l": node.lineno,
                        "fn": node.name,
                        "g": guards,
                        **({"ui": ui_callers[:8]} if ui_callers else {}),
                    })

        entry: dict[str, Any] = {
            "d": domain,
            "l": lines_count,
            "p": posture,
            "doc": doc,
        }
        if symbols:
            entry["sym"] = symbols[:25]
        if imports_set:
            entry["imp"] = sorted(imports_set)
        if env_set:
            entry["env"] = sorted(env_set)
        if caps:
            entry["caps"] = dict(sorted(caps.items()))
        if opt_deps:
            entry["opt"] = sorted(opt_deps)
        if os_gates:
            entry["os"] = sorted(set(os_gates))[:12]
        modules[rel] = entry

    # Reverse imports (imported_by)
    rev_imports: dict[str, set[str]] = collections.defaultdict(set)
    for src_rel, info in modules.items():
        for dst_rel in info.get("imp", ()):
            if dst_rel in modules:
                rev_imports[dst_rel].add(src_rel)
    for dst_rel, callers in rev_imports.items():
        modules[dst_rel]["by"] = sorted(callers)

    # Scan tests -> module coverage edges (fast regex + import resolution)
    tests_dir = root / "tests"
    test_files_count = 0
    mod_tests: dict[str, set[str]] = collections.defaultdict(set)
    import_line_re = re.compile(r"^\s*(?:from\s+([a-zA-Z0-9_.]+)\s+import\s+([^\n#]+)|import\s+([a-zA-Z0-9_., ]+))", re.MULTILINE)
    if tests_dir.is_dir():
        for tp in sorted(tests_dir.glob("test_*.py")):
            test_files_count += 1
            trel = tp.relative_to(root).as_posix()
            try:
                ttext = tp.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for m in import_line_re.finditer(ttext):
                frm, names_raw, direct_raw = m.group(1), m.group(2), m.group(3)
                if frm:
                    for hit in _resolve_import(trel, frm, 0, module_map):
                        mod_tests[hit].add(trel)
                    for part in names_raw.split(","):
                        sym = part.strip().split(" as ", 1)[0].strip()
                        if sym:
                            for hit in _resolve_import(trel, f"{frm}.{sym}", 0, module_map):
                                mod_tests[hit].add(trel)
                elif direct_raw:
                    for part in direct_raw.split(","):
                        dmod = part.strip().split(" as ", 1)[0].strip()
                        for hit in _resolve_import(trel, dmod, 0, module_map):
                            mod_tests[hit].add(trel)

    for mrel, tset in mod_tests.items():
        if mrel in modules:
            modules[mrel]["tst"] = sorted(tset)[:20]
            if len(tset) > 20:
                modules[mrel]["tst_n"] = len(tset)

    routes.sort(key=lambda r: (r["p"], r["m"], r["f"], r["l"]))
    skills = _scan_skills(root)
    agents_roster = _scan_agents_roster(root)
    tools = _scan_model_tools(root)

    return {
        "schema": "nerva-ai-graph/1",
        "generated_by": "scripts/ai_graph.py",
        "counts": {
            "modules": len(modules),
            "frontend_files": len(ui_files),
            "routes": len(routes),
            "routes_with_ui_caller": sum(1 for r in routes if r.get("ui")),
            "tools": len(tools),
            "skills": len(skills),
            "agents": len(agents_roster),
            "test_files": test_files_count,
        },
        "agents": agents_roster,
        "skills": skills,
        "tools": tools,
        "frontend": ui_files,
        "routes": routes,
        "modules": dict(sorted(modules.items())),
    }


def _count_tokens(text: str) -> tuple[int, str]:
    """Return conservative token count across modern LLM tokenizers (`max(o200k, cl100k)`)."""
    try:
        import tiktoken  # type: ignore[import-not-found]

        o200k = len(tiktoken.get_encoding("o200k_base").encode(text))
        cl100k = len(tiktoken.get_encoding("cl100k_base").encode(text))
        return max(o200k, cl100k), f"tiktoken max(o200k={o200k}, cl100k={cl100k})"
    except Exception:
        # Safe upper-bound fallback when tiktoken is absent
        est = (len(text.encode("utf-8")) + 2) // 3
        return est, "utf8_bytes/3_upper_bound"


def _shared_spine_and_traps(doc: dict[str, Any], *, is_cloud: bool) -> list[str]:
    c = doc["counts"]
    p_var = _CANON_PFX + "VIDEO_AUTO_PROXY"
    ws_var = _CANON_PFX + "WORKSPACE"
    role_vid = _CANON_PFX + "ROLE_VIDEO_*"
    tier_note = (
        "Complete uncompacted single-file architecture, model tools, full HTTP route table, all first-party Python modules, "
        "and Frontend TS/TSX surface for Cloud context windows. For compact local-model loading, use `docs/AI_MAP.md`."
        if is_cloud else
        "Compact high-signal routing map for local models (Ollama / LM Studio). "
        "For Cloud models with every Python module, Frontend TS/TSX file, and HTTP route expanded, load `docs/AI_MAP_CLOUD.md`."
    )
    lines = [
        f"# {'AI_MAP_CLOUD.md — Full Uncompacted AI Map (Cloud)' if is_cloud else 'AI_MAP.md — Compact Local AI Map'}",
        "",
        f"> **Auto-generated by `python scripts/ai_graph.py build`** (`{c['modules']}` Python modules, `{c.get('frontend_files', 0)}` UI files, `{c['routes']}` HTTP routes, `{c.get('tools', 0)}` model tools, `{c['test_files']}` test files).",
        f"> {tier_note}",
        "",
        "## 0. Fast Query CLI (< 2 KB, ~200 ms)",
        "- `python scripts/ai_graph.py impact <module>` — 1-hop imports, `USED_BY` callers, routes + UI callers, env, `MAX_*` caps, OS gates, and exact `tests/test_*.py`",
        "- `python scripts/ai_graph.py find <term>` — search modules, AST symbols (`file:line`), routes, env vars, skills",
        "- `python scripts/ai_graph.py route <pattern>` — HTTP route -> `router:line`, auth guards, frontend TS/JS callers",
        "- `python scripts/ai_graph.py traps` · `domains` · `stats` · `build [--check]`",
        "- Other compact tools: `python scripts/finish.py status` (finish-line queue) · `python scripts/doctor.py` (install/env/roles) · `python scripts/backlog.py open|show <ID>` · `python scripts/hermes_status.py summary`",
        "",
        "## 1. Execution Spine",
        f"1. **Boot (`START.bat` -> `serve.py` -> `agents/web.py:app`):** `env_provenance.load_hub_env()` folds `{_CANON_PFX}<X>` onto `{_LEGACY_PFX}<X>` (`env_alias.py`), checks loopback/token bind (`boot_guards.py`), starts `Orchestrator` in `lifespan`, mounts `agents/core/routers/*.py`, serves Ledger HUD (`/v2` -> `agents/web/v2/` built from `frontend/src/`).",
        "2. **Chat Turn (`POST /chat`, `/chat/stream`):** `Orchestrator.handle_input[_stream]` (`agents/core/orchestrator.py`) -> `skills/loader.py` -> `detect_llm_control` -> `router.py` (`IntentRouter.classify`) -> `llm/hybrid_router.py` (`select_backend`: LM Studio `:1234` / Ollama `:11434` / consented cloud) -> `agent.py` (`Agent.process` + `tool_rpc.py` + `autonomy/` Action Kernel) -> `memory/manager.py` + `memory/second_brain.py`.",
        "3. **ANDREI OS / 3D Vault Galaxy (`apps/jarvis-os/` & `routers/jarvis_os.py`):** Mounted at `/os` + `/api/os/*` (`user_guard`) or standalone (`apps/jarvis-os/server.py` `:4719`); all vault I/O via `apps/jarvis-os/vault_fs.py` (no symlink/reparse traversal).",
        "",
        "## 2. Critical Reality, Ceilings & Trap Matrix",
        "- **Offline Planners (`generated: False`):** `creative/pipeline.py`, `creative/video_pipeline.py`, `creative/publishing.py`, `routers/creative.py`, `screen_reflex.py` emit plans only; real cloud video gen is `creative/video_generation.py`, local image gen needs ComfyUI (`image_generation_runtime.py`).",
        "- **POSIX-Only on Windows (`win32` refused by design):** `file_checkpoint_history.py` (`checkpoint_*`), `autonomy/jobs_scripts.py` (scheduled Python scripts), `environments/ssh_transport.py` (POSIX remote target).",
        f"- **Video Analysis (`video_analysis.py`):** Opt-in `{role_vid}` (`video_analyze` ToolRPC; inbound chat video ignored). Raw cap `37.5 MB` (`13.5 MB` Gemini binary cap). With `{p_var}=1` + `ffmpeg`, local files up to `2 GiB` auto-transcode to `< 12 MB` `.mp4` and local Ollama (`:11434/v1`) receives sampled JPEG `image_url` frames.",
        "- **Office, Docs & Blender Caps:** `office_export.py` writes data-only `.docx`/`.xlsx` (`**bold**` only) & edits `<= 8 MB` / `200k` XML nodes (no VBA/ActiveX/externalLinks). `document_formats.py` reads `.xlsx/.ods/.odt/.epub/.rtf/.ipynb` (`64 MB` archive cap); PDF OCR needs `tesseract`. `blender_export.py` takes `<= 256 KiB` / `8,192` verts/faces `.obj` (use MCP for full scenes).",
        "- **Browser & Privacy:** `browser_playwright.py` uses a disposable logged-out Chrome profile per session + Action Kernel approval on side effects. `LOCAL_ONLY_AGENTS` (`frigga`, `ultron`, `howard`) never use cloud; `athena` is cloud-only; local->cloud chat switch omits prior turns & Second Brain unless per-send consent is ticked.",
        f"- **Removed / Frozen (2026-11-25):** Removed WorldView, Signal Layer, Argus, House/Hestia, Cameras, and Slack/Discord/SMS/Email/Matrix/ntfy (Telegram kept). Frozen: `mobile/` (`mobile/PARITY.md`), `desktop/src-tauri/`, secondary themes. B2B Workspace (`agents/core/workspace/`) is off unless `{ws_var}=1`.",
        "- **CI Parity Guards:** Add new hub env vars to `HUB_ENV_SUFFIXES` (`env_config.py`) + `.env.example` + run `scripts/gen_env_registry.py` (`test_rb2_env_alias_inventory.py`, `test_h264_env_registry.py`). Mount routes in `agents/core/routers/*.py` (`gen_api_sweep.py`); rebuild `agents/web/v2` on `frontend/` edits; sync test counts via `scripts/status_sync.py`; refresh maps via `python scripts/ai_graph.py build`.",
        "",
    ]
    return lines


def _render_local_map(doc: dict[str, Any], *, hub_n: int = 3, top_mods_n: int = 20, top_routers_n: int = 16) -> str:
    """Compact `< 5,000`-token map optimized for local models (Ollama / LM Studio)."""
    mods = doc["modules"]
    routes = doc["routes"]
    routes_by_file = collections.Counter(r["f"] for r in routes)
    by_dom: dict[str, list[tuple[str, dict[str, Any]]]] = collections.defaultdict(list)
    for path, info in mods.items():
        by_dom[info["d"]].append((path, info))

    lines = _shared_spine_and_traps(doc, is_cloud=False)

    lines.append("## 3. Domain Clusters & Primary Entry Hubs")
    lines.append("| Domain | Mods | LOC | Routes | Top Hub Modules (used_by) |")
    lines.append("|---|---:|---:|---:|---|")
    for dom, items in sorted(by_dom.items(), key=lambda kv: -sum(x[1]["l"] for x in kv[1])):
        loc = sum(i["l"] for _, i in items)
        rc = sum(routes_by_file[p] for p, _ in items)
        hubs = sorted(items, key=lambda kv: (-len(kv[1].get("by", ())), -kv[1]["l"]))[:hub_n]
        hub_txt = ", ".join(f"{Path(p).name}({len(i.get('by', ()))})" for p, i in hubs)
        lines.append(f"| {dom} | {len(items)} | {loc:,} | {rc} | {hub_txt} |")
    lines.append("")

    if top_mods_n > 0:
        lines.append(f"## 4. Top {top_mods_n} Load-Bearing Modules (by Reverse Imports)")
        ranked = sorted(
            ((p, m) for p, m in mods.items() if m["p"] != "vendor" and not p.endswith("/__init__.py")),
            key=lambda kv: (-len(kv[1].get("by", ())), -kv[1]["l"]),
        )[:top_mods_n]
        for p, m in ranked:
            syms = ",".join(s["n"] for s in m.get("sym", ())[:3])
            tst = Path(m["tst"][0]).name if m.get("tst") else "-"
            lines.append(f"- {p} ({m['l']}L, by:{len(m.get('by', ()))}) sym:{syms or '-'} tst:{tst}")
        lines.append("")

    lines.append("## 5. Agents Roster, Model Tools & Bundled Skills")
    if doc["agents"]:
        ag_parts = [f"{a['id']}({a.get('tier','?')}/{a.get('llm_policy','auto')})" for a in doc["agents"]]
        lines.append("- Agents: " + ", ".join(ag_parts))
    if doc.get("tools"):
        tl_parts = [f"{t['n']}({Path(t['f']).name}:{t['l']})" for t in doc["tools"]]
        lines.append("- Registered Model/ToolRPC Tools: " + ", ".join(tl_parts))
    if doc["skills"]:
        sk_parts = [f"{s['name']} ({s['path']})" for s in doc["skills"]]
        lines.append("- Skills: " + ", ".join(sk_parts))
    lines.append("")

    if top_routers_n > 0:
        lines.append("## 6. Top HTTP Routers & Key Frontend Surfaces")
        by_router: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
        for r in routes:
            by_router[r["f"]].append(r)
        for rfile, rlist in sorted(by_router.items(), key=lambda kv: -len(kv[1]))[:top_routers_n]:
            sample_paths = sorted({"/".join(r["p"].split("/")[:4]) for r in rlist})[:2]
            lines.append(f"- {rfile} ({len(rlist)}): {', '.join(sample_paths)}")
        top_ui = sorted(doc.get("frontend", ()), key=lambda u: (-u.get("api_n", 0), -u["l"]))[:12]
        if top_ui:
            lines.append("- Key UI API hubs: " + ", ".join(f"{u['f']}({u['l']}L, apis:{u.get('api_n', 0)})" for u in top_ui))
        lines.append("")
    return "\n".join(lines) + "\n"


def _build_local_map_within_budget(doc: dict[str, Any], budget: int = BUDGET_LOCAL_TOKENS) -> str:
    """Render local map aiming comfortably inside soft *budget* without dropping core sections."""
    for hub_n, top_mods_n, top_routers_n in ((3, 25, 20), (3, 18, 15), (2, 12, 10)):
        candidate = _render_local_map(doc, hub_n=hub_n, top_mods_n=top_mods_n, top_routers_n=top_routers_n)
        toks, _ = _count_tokens(candidate)
        if toks <= budget:
            return candidate
    return _render_local_map(doc, hub_n=2, top_mods_n=12, top_routers_n=10)


def _render_cloud_map(doc: dict[str, Any], *, sym_cap: int = 4, doc_chars: int = 85, show_tst: bool = True) -> str:
    """Complete uncompacted map of all first-party Python modules, HTTP routes, tools, and Frontend files."""
    mods = doc["modules"]
    routes = doc["routes"]
    lines = _shared_spine_and_traps(doc, is_cloud=True)

    lines.append("## 3. Agents Roster, Registered Tools & Bundled Skills")
    for a in doc["agents"]:
        lines.append(f"- {a['id']} tier={a.get('tier','?')} status={a.get('status','active')} policy={a.get('llm_policy','auto')} role={a.get('role','')}")
    if doc.get("tools"):
        lines.append("- Model/ToolRPC Tools: " + ", ".join(f"{t['n']} -> {t['f']}:{t['l']}" for t in doc["tools"]))
    for s in doc["skills"]:
        lines.append(f"- skill {s['name']} ({s['path']}): {s['desc']}")
    lines.append("")

    lines.append(f"## 4. Complete HTTP Route Map ({len(routes)} routes across routers)")
    by_router: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for r in routes:
        by_router[r["f"]].append(r)
    for rfile, rlist in sorted(by_router.items()):
        ui_union = sorted({Path(u).name for r in rlist for u in r.get("ui", ())[:3]})[:6]
        ui_hdr = f" <- ui:{','.join(ui_union)}" if ui_union else ""
        lines.append(f"### {rfile} ({len(rlist)}){ui_hdr}")
        for r in rlist:
            gd = f" [{','.join(r['g'])}]" if r.get("g") else ""
            lines.append(f"- {r['m']} {r['p']} :{r['l']} ({r['fn']}){gd}")
    lines.append("")

    non_vendor = [(p, m) for p, m in mods.items() if m["p"] != "vendor"]
    vendor = [(p, m) for p, m in mods.items() if m["p"] == "vendor"]
    lines.append(f"## 5. Complete First-Party Module Index ({len(non_vendor)} modules)")
    by_dom: dict[str, list[tuple[str, dict[str, Any]]]] = collections.defaultdict(list)
    for p, m in non_vendor:
        by_dom[m["d"]].append((p, m))

    for dom, items in sorted(by_dom.items()):
        loc = sum(m["l"] for _, m in items)
        common_dir = f"agents/core/{dom}/"
        all_share_dir = all(p.startswith(common_dir) for p, _ in items)
        hdr_dir = f" [{common_dir}*]" if all_share_dir else ""
        lines.append(f"### Domain: {dom}{hdr_dir} ({len(items)} modules, {loc:,} LOC)")
        for p, m in items:
            disp = p[len(common_dir):] if all_share_dir else (p[len("agents/core/"):] if p.startswith("agents/core/") else p)
            parts = [f"- {disp} ({m['l']}L)"]
            if m["p"] != "live":
                parts.append(f"[{m['p']}]")
            if m.get("by"):
                parts.append(f"by:{len(m['by'])}")
            if sym_cap > 0 and m.get("sym"):
                stxt = ",".join(f"{s['n']}:{s['l']}" for s in m["sym"][:sym_cap])
                parts.append(f"sym:{stxt}")
            if m.get("env"):
                parts.append(f"env:{','.join(m['env'][:3])}")
            if m.get("opt"):
                parts.append(f"opt:{','.join(m['opt'][:3])}")
            if m.get("caps"):
                interesting = [f"{k}={v}" for k, v in list(m["caps"].items())[:2]]
                parts.append(f"caps:{','.join(interesting)}")
            if show_tst and m.get("tst"):
                total_t = m.get("tst_n", len(m["tst"]))
                extra = f"+{total_t - 1}" if total_t > 1 else ""
                parts.append(f"tst:{Path(m['tst'][0]).stem}{extra}")
            if doc_chars > 0 and m.get("doc"):
                dshort = m["doc"][:doc_chars].rstrip()
                parts.append(f"— {dshort}")
            lines.append(" ".join(parts))
    lines.append("")

    fe_list = doc.get("frontend", [])
    if fe_list:
        fe_loc = sum(u["l"] for u in fe_list)
        lines.append(f"## 6. Complete Frontend TS/TSX & JS Surface ({len(fe_list)} files, {fe_loc:,} LOC)")
        for u in fe_list:
            api_part = f" apis:{','.join(u['apis'][:3])}" + (f"+{u['api_n']-3}" if u.get("api_n", 0) > 3 else "") if u.get("apis") else ""
            lines.append(f"- {u['f']} ({u['l']}L){api_part}")
        lines.append("")

    v_loc = sum(m["l"] for _, m in vendor)
    v_dirs = sorted({"/".join(p.split("/")[:4]) for p, _ in vendor})
    lines.append(f"## 7. Vendored Adapters Summary ({len(vendor)} files, {v_loc:,} LOC)")
    lines.append("- Roots: " + ", ".join(v_dirs))
    lines.append("")
    return "\n".join(lines) + "\n"


def _build_cloud_map_within_budget(doc: dict[str, Any], budget: int = BUDGET_CLOUD_TOKENS) -> str:
    """Render full cloud map aiming inside soft *budget* while ALWAYS retaining test & symbol links."""
    for sym_cap, doc_chars in ((4, 85), (3, 65), (2, 45)):
        candidate = _render_cloud_map(doc, sym_cap=sym_cap, doc_chars=doc_chars, show_tst=True)
        toks, _ = _count_tokens(candidate)
        if toks <= budget:
            return candidate
    return _render_cloud_map(doc, sym_cap=2, doc_chars=45, show_tst=True)


def _render_graph(doc: dict[str, Any]) -> str:
    """Line-oriented compact JSON: one line per module/route for small size and clean git diffs."""
    lines = [
        "{",
        f' "schema": {json.dumps(doc["schema"])},',
        f' "generated_by": {json.dumps(doc["generated_by"])},',
        f' "counts": {json.dumps(doc["counts"], ensure_ascii=False)},',
        f' "agents": {json.dumps(doc["agents"], ensure_ascii=False)},',
        f' "skills": {json.dumps(doc["skills"], ensure_ascii=False)},',
        f' "tools": {json.dumps(doc.get("tools", []), ensure_ascii=False)},',
        f' "frontend": {json.dumps(doc.get("frontend", []), ensure_ascii=False)},',
        ' "routes": [',
    ]
    routes = doc["routes"]
    for i, r in enumerate(routes):
        comma = "," if i + 1 < len(routes) else ""
        lines.append("  " + json.dumps(r, ensure_ascii=False, separators=(",", ":")) + comma)
    lines.append(" ],")
    lines.append(' "modules": {')
    mod_items = list(doc["modules"].items())
    for i, (k, v) in enumerate(mod_items):
        comma = "," if i + 1 < len(mod_items) else ""
        lines.append(f"  {json.dumps(k)}: " + json.dumps(v, ensure_ascii=False, separators=(",", ":")) + comma)
    lines.append(" }")
    lines.append("}")
    return "\n".join(lines) + "\n"


def _load_or_build(root: Path = REPO) -> dict[str, Any]:
    if GRAPH_PATH.is_file():
        return json.loads(GRAPH_PATH.read_text(encoding="utf-8"))
    return build_graph(root)


# ── Query commands ────────────────────────────────────────────────────────────

def cmd_build(args: argparse.Namespace) -> int:
    doc = build_graph(REPO)
    rendered_graph = _render_graph(doc)
    rendered_local = _build_local_map_within_budget(doc, budget=args.local_budget)
    rendered_cloud = _build_cloud_map_within_budget(doc, budget=args.cloud_budget)

    local_toks, local_method = _count_tokens(rendered_local)
    cloud_toks, cloud_method = _count_tokens(rendered_cloud)
    if local_toks > args.local_budget:
        print(f"NOTICE: docs/AI_MAP.md is {local_toks:,} tokens (soft target {args.local_budget:,}; pass --local-budget to adjust)", file=sys.stderr)
    if cloud_toks > args.cloud_budget:
        print(f"NOTICE: docs/AI_MAP_CLOUD.md is {cloud_toks:,} tokens (soft target {args.cloud_budget:,}; pass --cloud-budget to adjust)", file=sys.stderr)

    targets = (
        (GRAPH_PATH, rendered_graph, "docs/ai_graph.json"),
        (LOCAL_MAP_PATH, rendered_local, "docs/AI_MAP.md"),
        (CLOUD_MAP_PATH, rendered_cloud, "docs/AI_MAP_CLOUD.md"),
    )
    if args.check:
        stale = []
        for path, expected, label in targets:
            current = path.read_text(encoding="utf-8") if path.is_file() else ""
            if current != expected:
                stale.append(label)
        if stale:
            print(f"Stale AI navigation artifacts ({', '.join(stale)}): run `python scripts/ai_graph.py build`", file=sys.stderr)
            return 1
        print(f"All AI navigation files in sync (local={local_toks:,} tok [{local_method}], cloud={cloud_toks:,} tok [{cloud_method}]).")
        return 0

    for path, content, _label in targets:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
    c = doc["counts"]
    print(
        f"wrote docs/ai_graph.json, docs/AI_MAP.md ({local_toks:,} tok [{local_method}]), "
        f"and docs/AI_MAP_CLOUD.md ({cloud_toks:,} tok [{cloud_method}]) "
        f"[{c['modules']} py modules, {c.get('frontend_files', 0)} UI files, {c['routes']} routes, {c.get('tools', 0)} tools, {c['test_files']} test files]"
    )
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    g = _load_or_build()
    mods = g["modules"]
    postures = collections.Counter(m["p"] for m in mods.values())
    total_loc = sum(m["l"] for m in mods.values())
    if args.json:
        print(json.dumps({"counts": g["counts"], "total_py_loc": total_loc, "postures": dict(postures)}, indent=2))
        return 0
    c = g["counts"]
    print(f"Nerva AI Graph ({g['schema']})")
    print(f"  Python modules : {c['modules']} ({total_loc:,} LOC)")
    print("  Postures       : " + ", ".join(f"{k}={v}" for k, v in sorted(postures.items())))
    print(f"  HTTP routes    : {c['routes']} ({c['routes_with_ui_caller']} linked to frontend TS/JS callers)")
    print(f"  Test files     : {c['test_files']} (mapped to imported modules)")
    print(f"  Bundled skills : {c['skills']}  |  Agents in roster: {c['agents']}")
    return 0


def cmd_domains(args: argparse.Namespace) -> int:
    g = _load_or_build()
    mods = g["modules"]
    routes_by_file = collections.Counter(r["f"] for r in g["routes"])
    by_dom: dict[str, list[tuple[str, dict[str, Any]]]] = collections.defaultdict(list)
    for path, info in mods.items():
        by_dom[info["d"]].append((path, info))

    rows = []
    for dom, items in sorted(by_dom.items(), key=lambda kv: -sum(x[1]["l"] for x in kv[1])):
        loc = sum(i["l"] for _, i in items)
        rcount = sum(routes_by_file[p] for p, _ in items)
        hubs = sorted(items, key=lambda kv: (-len(kv[1].get("by", ())), -kv[1]["l"]))
        top_hubs = [Path(p).name for p, _ in hubs[:3]]
        rows.append({"domain": dom, "modules": len(items), "loc": loc, "routes": rcount, "hubs": top_hubs})

    if args.json:
        print(json.dumps(rows, indent=2))
        return 0
    print(f"{'DOMAIN':<16} {'MODS':>5} {'LOC':>8} {'ROUTES':>6}  TOP ENTRY / HUB FILES")
    print("-" * 78)
    for r in rows:
        print(f"{r['domain']:<16} {r['modules']:>5} {r['loc']:>8,} {r['routes']:>6}  {', '.join(r['hubs'])}")
    return 0


_MEGA_HUB_EXCLUSIONS = frozenset({
    "agents/web.py",
    "serve.py",
    "agents/core/orchestrator.py",
    "agents/core/app_state.py",
    "agents/core/config.py",
})


def collect_repo_py_paths(root: Path = REPO) -> set[str]:
    """Fast filesystem-only enumeration of tracked Python module paths (<50ms)."""
    found: set[str] = set()
    for base_name in ("agents", "apps/jarvis-os", "scripts"):
        base = root / base_name
        if not base.exists():
            continue
        for p in base.rglob("*.py"):
            rel_parts = p.relative_to(root).parts
            if any(part in _SKIP_DIRS for part in rel_parts):
                continue
            found.add(p.relative_to(root).as_posix())
    if (root / "serve.py").is_file():
        found.add("serve.py")
    return found


def verify_fast(root: Path = REPO, graph_path: Path = GRAPH_PATH) -> dict[str, Any]:
    """Sub-50ms structural drift check comparing disk modules/skills to docs/ai_graph.json."""
    if not graph_path.is_file():
        return {
            "in_sync": False,
            "missing_graph": True,
            "added_modules": sorted(collect_repo_py_paths(root)),
            "removed_modules": [],
            "added_skills": [],
            "removed_skills": [],
        }
    data = json.loads(graph_path.read_text(encoding="utf-8"))
    graph_mods = set(data.get("modules", {}).keys())
    disk_mods = collect_repo_py_paths(root)

    graph_skills = {s["name"] for s in data.get("skills", ()) if "name" in s}
    skills_dir = root / "skills"
    disk_skills = {md.parent.name for md in skills_dir.glob("*/SKILL.md")} if skills_dir.is_dir() else set()

    added_mods = sorted(disk_mods - graph_mods)
    removed_mods = sorted(graph_mods - disk_mods)
    added_skills = sorted(disk_skills - graph_skills)
    removed_skills = sorted(graph_skills - disk_skills)
    in_sync = not (added_mods or removed_mods or added_skills or removed_skills)
    return {
        "in_sync": in_sync,
        "missing_graph": False,
        "module_count": len(disk_mods),
        "skill_count": len(disk_skills),
        "added_modules": added_mods,
        "removed_modules": removed_mods,
        "added_skills": added_skills,
        "removed_skills": removed_skills,
    }


def transitive_tests_for_module(
    chosen: str,
    mods: dict[str, dict[str, Any]],
    *,
    depth: int = 2,
    max_hub_importers: int = 40,
) -> list[str]:
    """Return sorted caller tests reachable in 2..depth hops via `by` edges (excluding direct `tst`)."""
    if depth <= 1 or chosen not in mods:
        return []
    direct = set(mods[chosen].get("tst", ()))
    visited = {chosen}
    frontier = [chosen]
    extra: set[str] = set()
    for hop in range(1, max(1, min(4, depth))):
        next_frontier: list[str] = []
        for mod_name in frontier:
            for caller in mods.get(mod_name, {}).get("by", ()):
                if caller in visited or caller not in mods or caller in _MEGA_HUB_EXCLUSIONS:
                    continue
                visited.add(caller)
                caller_info = mods[caller]
                for tpath in caller_info.get("tst", ()):
                    if tpath not in direct:
                        extra.add(tpath)
                if hop + 1 < depth and len(caller_info.get("by", ())) <= max_hub_importers:
                    next_frontier.append(caller)
        frontier = next_frontier
        if not frontier:
            break
    return sorted(extra)


def cmd_verify_fast(args: argparse.Namespace) -> int:
    report = verify_fast(REPO, GRAPH_PATH)
    if args.json:
        print(json.dumps(report, indent=2))
    elif report["in_sync"]:
        print(
            f"AI graph structural check: IN SYNC "
            f"({report['module_count']} modules, {report['skill_count']} skills)."
        )
    elif report.get("missing_graph"):
        print("AI graph structural check: MISSING docs/ai_graph.json — run `python scripts/ai_graph.py build`", file=sys.stderr)
    else:
        parts = []
        if report["added_modules"]:
            parts.append(f"+{len(report['added_modules'])} new modules ({', '.join(report['added_modules'][:5])})")
        if report["removed_modules"]:
            parts.append(f"-{len(report['removed_modules'])} removed modules ({', '.join(report['removed_modules'][:5])})")
        if report["added_skills"] or report["removed_skills"]:
            parts.append(f"skills +{len(report['added_skills'])}/-{len(report['removed_skills'])}")
        print(
            f"AI graph structural check: DRIFT ({'; '.join(parts)}) — run `python scripts/ai_graph.py build`",
            file=sys.stderr,
        )
    if args.strict and not report["in_sync"]:
        return 1
    return 0


def cmd_impact(args: argparse.Namespace) -> int:
    g = _load_or_build()
    mods = g["modules"]
    target = args.target.replace("\\", "/").strip()
    exact = [p for p in mods if p == target or p.endswith("/" + target) or Path(p).stem == target]
    if not exact:
        exact = [p for p in mods if target.lower() in p.lower()]
    if not exact:
        print(f"No module matching {target!r}", file=sys.stderr)
        return 1
    chosen = sorted(exact, key=lambda p: (0 if p == target else 1 if Path(p).stem == target else 2, len(p)))[0]
    info = mods[chosen]
    file_routes = [r for r in g["routes"] if r["f"] == chosen]
    # Also find routes in router files that directly import `chosen`
    caller_set = set(info.get("by", ()))
    upstream_routes = [r for r in g["routes"] if r["f"] in caller_set][:12]
    depth = getattr(args, "depth", 2)
    trans_tests = transitive_tests_for_module(chosen, mods, depth=depth)

    payload = {
        "module": chosen,
        "other_matches": [p for p in exact if p != chosen][:5],
        **info,
        "direct_routes": file_routes,
        "caller_routes": upstream_routes,
        "transitive_tests": trans_tests,
    }
    if args.json:
        print(json.dumps(payload, indent=2))
        return 0

    print(f"MODULE  : {chosen}  ({info['l']} LOC, domain={info['d']}, posture={info['p']})")
    if payload["other_matches"]:
        print(f"ALSO    : {', '.join(payload['other_matches'])}")
    if info.get("doc"):
        print(f"DOC     : {info['doc']}")
    if info.get("caps"):
        print("CAPS    : " + ", ".join(f"{k}={v}" for k, v in info["caps"].items()))
    if info.get("opt"):
        print("OPT_DEP : " + ", ".join(info["opt"]))
    if info.get("os"):
        print("OS_GATE : lines " + ", ".join(map(str, info["os"])))
    if info.get("env"):
        print("ENV     : " + ", ".join(info["env"]))
    if info.get("sym"):
        print("SYMBOLS : " + ", ".join(f"{s['n']}:{s['l']}" for s in info["sym"][:15]))
    if info.get("imp"):
        print(f"IMPORTS ({len(info['imp'])}): " + ", ".join(info["imp"][:12]) + (" ..." if len(info["imp"]) > 12 else ""))
    if info.get("by"):
        print(f"USED_BY ({len(info['by'])}): " + ", ".join(info["by"][:12]) + (" ..." if len(info["by"]) > 12 else ""))
    if file_routes:
        print(f"ROUTES  ({len(file_routes)}):")
        for r in file_routes[:12]:
            ui = f"  <- UI: {', '.join(r['ui'][:3])}" if r.get("ui") else ""
            gd = f" [{','.join(r['g'])}]" if r.get("g") else ""
            print(f"  {r['m']:<6} {r['p']} ({chosen}:{r['l']} {r['fn']}){gd}{ui}")
    elif upstream_routes:
        print(f"CALLER_ROUTES ({len(upstream_routes)} shown):")
        for r in upstream_routes[:8]:
            ui = f"  <- UI: {', '.join(r['ui'][:2])}" if r.get("ui") else ""
            print(f"  {r['m']:<6} {r['p']} ({r['f']}:{r['l']}){ui}")
    tst = info.get("tst", [])
    total_t = info.get("tst_n", len(tst))
    if tst:
        print(f"TESTS   ({total_t}): " + ", ".join(tst[:10]) + (" ..." if total_t > 10 else ""))
    else:
        print("TESTS   : (no direct import found; run `ai_graph.py find <stem>`)")
    if trans_tests:
        print(
            f"CALLER_TESTS ({len(trans_tests)}, depth={depth}): "
            + ", ".join(trans_tests[:10])
            + (" ..." if len(trans_tests) > 10 else "")
        )
    return 0


def cmd_find(args: argparse.Namespace) -> int:
    g = _load_or_build()
    q = args.query.lower()
    limit = args.limit

    mod_hits = [
        (p, m) for p, m in g["modules"].items()
        if q in p.lower() or q in m.get("doc", "").lower()
    ][:limit]
    sym_hits = [
        (p, s) for p, m in g["modules"].items() for s in m.get("sym", ())
        if q in s["n"].lower()
    ][:limit]
    route_hits = [
        r for r in g["routes"]
        if q in r["p"].lower() or q in r["fn"].lower() or any(q in u.lower() for u in r.get("ui", ()))
    ][:limit]
    env_hits = [
        (p, e) for p, m in g["modules"].items() for e in m.get("env", ())
        if q in e.lower()
    ][:limit]
    skill_hits = [
        s for s in g["skills"]
        if q in s["name"].lower() or q in s["desc"].lower()
    ][:limit]

    if args.json:
        print(json.dumps({
            "modules": [p for p, _ in mod_hits],
            "symbols": [{"file": p, **s} for p, s in sym_hits],
            "routes": route_hits,
            "env": [{"file": p, "var": e} for p, e in env_hits],
            "skills": skill_hits,
        }, indent=2))
        return 0

    if mod_hits:
        print(f"=== MODULES ({len(mod_hits)}) ===")
        for p, m in mod_hits:
            flag = f" [{m['p']}]" if m["p"] != "live" else ""
            print(f"  {p} ({m['l']}L){flag} — {m.get('doc', '')[:90]}")
    if sym_hits:
        print(f"=== SYMBOLS ({len(sym_hits)}) ===")
        for p, s in sym_hits:
            print(f"  {p}:{s['l']}  [{s['k']}] {s['n']}")
    if route_hits:
        print(f"=== ROUTES ({len(route_hits)}) ===")
        for r in route_hits:
            ui = f" <- {', '.join(r['ui'][:2])}" if r.get("ui") else ""
            print(f"  {r['m']:<6} {r['p']}  -> {r['f']}:{r['l']} ({r['fn']}){ui}")
    if env_hits:
        print(f"=== ENV READERS ({len(env_hits)}) ===")
        for p, e in env_hits:
            print(f"  {e}  <- {p}")
    if skill_hits:
        print(f"=== SKILLS ({len(skill_hits)}) ===")
        for s in skill_hits:
            print(f"  {s['name']} ({s['path']}) — {s['desc'][:90]}")
    if not (mod_hits or sym_hits or route_hits or env_hits or skill_hits):
        print(f"No matches in graph for {args.query!r}.")
    return 0


def cmd_route(args: argparse.Namespace) -> int:
    g = _load_or_build()
    q = args.pattern.lower()
    hits = [r for r in g["routes"] if q in r["p"].lower() or q in r["f"].lower() or q in r["fn"].lower()][: args.limit]
    if args.json:
        print(json.dumps(hits, indent=2))
        return 0
    if not hits:
        print(f"No routes matching {args.pattern!r}.")
        return 0
    for r in hits:
        gd = f" [{','.join(r['g'])}]" if r.get("g") else ""
        print(f"{r['m']:<6} {r['p']}{gd}  ->  {r['f']}:{r['l']} ({r['fn']})")
        if r.get("ui"):
            print(f"       UI callers: {', '.join(r['ui'])}")
    return 0


def cmd_traps(args: argparse.Namespace) -> int:
    g = _load_or_build()
    mods = g["modules"]
    planners = [(p, m) for p, m in mods.items() if m["p"] == "planner_only"]
    posix_only = [(p, m) for p, m in mods.items() if m["p"] == "posix_only"]
    opt_mods = [(p, m) for p, m in mods.items() if m.get("opt") and m["p"] != "vendor"]
    capped = [
        (p, m) for p, m in mods.items()
        if m["p"] != "vendor" and any(k.endswith(("BYTES", "VERTICES", "FACES", "PAGES", "MB")) for k in m.get("caps", {}))
    ]
    if args.json:
        print(json.dumps({
            "planner_only": [p for p, _ in planners],
            "posix_only": [p for p, _ in posix_only],
            "optional_deps": {p: m["opt"] for p, m in opt_mods},
            "hard_byte_or_geometry_caps": {p: m["caps"] for p, m in capped},
        }, indent=2))
        return 0
    print("=== 1. OFFLINE PLANNERS (plan JSON only, do NOT render/execute media) ===")
    for p, m in planners:
        print(f"  {p} — {m.get('doc', '')}")
    print("\n=== 2. POSIX-ONLY MODULES (refuse Windows win32 by design) ===")
    for p, m in posix_only:
        print(f"  {p} — {m.get('doc', '')}")
    print("\n=== 3. OPTIONAL PYTHON PACKAGES (graceful fallback / disabled if missing in .venv) ===")
    for p, m in opt_mods[:25]:
        print(f"  {p}: {', '.join(m['opt'])}")
    print("\n=== 4. NOTABLE HARD BYTE / GEOMETRY / PAGE CEILINGS ===")
    for p, m in capped[:25]:
        interesting = {k: v for k, v in m["caps"].items() if k.endswith(("BYTES", "VERTICES", "FACES", "PAGES", "MB"))}
        print(f"  {p}: " + ", ".join(f"{k}={v}" for k, v in interesting.items()))
    return 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            with contextlib.suppress(Exception):
                stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_build = sub.add_parser("build", help="build or verify docs/ai_graph.json, docs/AI_MAP.md, and docs/AI_MAP_CLOUD.md")
    p_build.add_argument("--check", action="store_true", help="exit 1 if generated AI navigation files are stale")
    p_build.add_argument("--local-budget", type=int, default=BUDGET_LOCAL_TOKENS, help="soft token target for docs/AI_MAP.md")
    p_build.add_argument("--cloud-budget", type=int, default=BUDGET_CLOUD_TOKENS, help="soft token target for docs/AI_MAP_CLOUD.md")
    p_build.set_defaults(func=cmd_build)

    p_stats = sub.add_parser("stats", help="summary counts of modules, routes, skills, tests")
    p_stats.add_argument("--json", action="store_true")
    p_stats.set_defaults(func=cmd_stats)

    p_dom = sub.add_parser("domains", help="domain clusters and top hub files")
    p_dom.add_argument("--json", action="store_true")
    p_dom.set_defaults(func=cmd_domains)

    p_find = sub.add_parser("find", help="search modules, symbols, routes, env vars, and skills")
    p_find.add_argument("query", help="case-insensitive substring")
    p_find.add_argument("--limit", type=int, default=15)
    p_find.add_argument("--json", action="store_true")
    p_find.set_defaults(func=cmd_find)

    p_imp = sub.add_parser("impact", help="1-hop imports, callers, routes, env, limits, and direct+2-hop tests for a module")
    p_imp.add_argument("target", help="module path or stem (e.g. video_analysis or agents/core/memory/second_brain.py)")
    p_imp.add_argument("--depth", type=int, default=2, help="caller hop depth for transitive tests (default: 2)")
    p_imp.add_argument("--json", action="store_true")
    p_imp.set_defaults(func=cmd_impact)

    p_vf = sub.add_parser("verify-fast", help="sub-50ms structural freshness check of docs/ai_graph.json vs disk")
    p_vf.add_argument("--strict", action="store_true", help="exit 1 if modules or skills drifted since last build")
    p_vf.add_argument("--json", action="store_true")
    p_vf.set_defaults(func=cmd_verify_fast)

    p_rt = sub.add_parser("route", help="lookup HTTP routes, guards, handlers, and frontend TS/JS callers")
    p_rt.add_argument("pattern", help="route path or handler substring (e.g. /api/os/brain or canvas)")
    p_rt.add_argument("--limit", type=int, default=20)
    p_rt.add_argument("--json", action="store_true")
    p_rt.set_defaults(func=cmd_route)

    p_traps = sub.add_parser("traps", help="list planner-only, POSIX-only, optional-dep, and hard-capped modules")
    p_traps.add_argument("--json", action="store_true")
    p_traps.set_defaults(func=cmd_traps)

    ns = parser.parse_args(argv)
    return ns.func(ns)


if __name__ == "__main__":
    raise SystemExit(main())
