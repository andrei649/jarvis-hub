"""H645: the published list of outbound rules names modules and tests that exist, and no module
of the hub starts a program without a decision about its network."""

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_every_outbound_rule_names_a_module_and_a_test_that_exist():
    text = (ROOT / "docs" / "EGRESS_INVARIANTS.md").read_text(encoding="utf-8")
    rows = re.findall(r"^\| `([a-z0-9-]+)` \| .+ \| `(\S+)` \| `(\S+)::(\S+)` \|$", text, re.M)
    assert len(rows) >= 18 and len({row[0] for row in rows}) == len(rows)
    for name, module, file, test in rows:
        assert (ROOT / module).is_file(), name
        tree = ast.parse((ROOT / file).read_text(encoding="utf-8"))
        assert test in {node.name for node in ast.walk(tree)
                        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}, name


#: Modules that start a program and do not send it through ``child_network``, by reason. The
#: agent does not write their command, nor a file in its project that makes them run or fetch
#: something; ``docs/EGRESS_INVARIANTS.md`` says to the owner that these are not held.
NOT_HELD = {
    "a container or a bubblewrap sandbox without a network": """
        acquisition/sandbox_profile.py codeintel/lsp/confine.py
        codeintel/lsp/confine_macos.py codeintel/lsp/confine_windows.py detached_kernel.py
        environments/docker_session.py session_kernels.py
        webhook_transform.py""",
    "a fixed question to this machine, or a worker of the hub's own code": """
        code_context.py desktop_drivers/windows_system.py environment_probe.py file_tools.py hardware.py host_probe.py
        kanban/upstream/kanban_db_dispatch.py kanban/upstream/sqlite_runtime.py macos_tcc_anchor.py
        mcp/process_guard.py observability/local_live_reality.py power.py profile_bundle_import.py service_status.py
        skills/package_scan.py voice/cue.py web_benchmark.py workspace/extract.py
        workspace/extract_process.py workspace/ocr_parts.py""",
    "a media tool on a local file, which may be no playlist or manifest (local_media)": """
        blender_preview.py channels/audio_container.py channels/inbound_video.py
        creative/video_renderer.py desktop_drivers/capture.py video_analysis.py""",
    "the timer of the operating system, told when the hub is needed": """
        autonomy/jobs_wake.py""",
    "a way to start that local_transport.py hands to the gate, with a terminal around the program": """
        environments/pseudo_terminal.py""",
    "the hub's own update, or a command the owner runs": """
        hermes_runtime/distribution.py hub_update.py hub_update_apply.py hub_update_repair.py uninstall.py uninstall_app.py""",
    "the ssh client to a hub of the owner's, whose address the hub checks first and which runs no command": """
        hub_gateway_link.py""",
    "a program the owner chose for one job": """
        autonomy/remediation.py desktop_host.py memory/vault_sync.py security/secret_sources/bitwarden.py
        security/secret_sources/command.py security/secret_sources/onepassword.py security/secret_sources/registry.py
        voice/local_providers.py""",
    "a fixed program of the desktop, given one checked path as an argument": """
        os_reveal.py os_trash.py""",
    "not a start: a text about one, a patch of one, or arguments for one": """
        code_guidance.py observability/media_reality.py observability/operator_reality.py remote_kernel.py
        skills/threat_rules.py""",
}
#: Every mention of a start in a module that also uses the gate, counted: one more is a new
#: program, and somebody decides about its network before raising the number here.
BESIDE_THE_GATE = {
    "codeintel/lsp/client.py": 2,  # under bubblewrap without a network; Windows' own taskkill
    "environments/limit_launch.py": 1,  # becomes the program that local_transport.py had the gate start
    "environments/local_transport.py": 2,  # handed to the gate as the way to start; Windows' own taskkill
    "host_programs.py": 1,  # the class whose defaults it sets on Windows; it starts nothing
    "environments/ssh_transport.py": 1,  # the ssh client, once refuse_elsewhere has let it through
    "hermes_runtime/process.py": 2,  # a type; the worker, once refuse_unless_open has let it through
    "memory/second_brain.py": 2,  # a type; the copilot, a program the owner chose
    "sandbox.py": 9,  # the docker and wasm command lines, text of a program for inside the container, a test worker
    "security/child_network.py": 8,  # the gate itself
    "security/child_network_launch.py": 1,  # the gate itself
    "worktrees.py": 1,  # a type
}
STARTS = re.compile(r"subprocess\.(run|Popen|check_output|check_call|call)\b|create_subprocess_(exec|shell)\b"
                    r"|\bos\.(exec[lv]|spawn|posix_spawn|system|popen)|OwnedJobProcess\.spawn"
                    r"|\bsubprocess_(exec|shell)\(|from subprocess import|\bpty\.|\bmultiprocessing\b|\bos\.fork")


def _code(text: str) -> str:
    """*text* without its comments and docstrings, which may speak of a start."""
    lines = text.splitlines(keepends=True)
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            lines[node.lineno - 1:node.end_lineno] = ["pass\n"] + ["\n"] * (node.end_lineno - node.lineno)
    return re.sub(r"(^|\s)#[^\"'\n]*$", "", "".join(lines), flags=re.M)


def test_a_module_that_starts_a_program_is_behind_the_gate_or_says_why_not():
    core = ROOT / "agents" / "core"
    starts, gated, beside = set(), set(), {}
    for path in core.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        name = path.relative_to(core).as_posix()
        code = _code(text) if STARTS.search(text) else ""
        if STARTS.search(code):
            starts.add(name)
        if "child_network" in text:  # the launcher included
            gated.add(name)
            if found := len(STARTS.findall(code)):
                beside[name] = found
    listed = {name for names in NOT_HELD.values() for name in names.split()}
    unknown = starts - gated - listed
    assert not unknown, (f"{sorted(unknown)} start a program. If the agent or anyone outside can decide what it "
                         "runs, start it with child_network; else add the module here with the reason")
    assert not listed - starts, "a module in this list starts nothing any more"
    assert not listed & gated, "a module in this list goes through the gate now"
    assert beside == BESIDE_THE_GATE, "a module that uses the gate starts one more, or one fewer, program beside it"


def test_each_use_of_ffmpeg_names_the_kinds_of_file_it_may_open():
    """By content, not by name: a manifest called clip.mp4 would fetch what it lists."""
    core = ROOT / "agents" / "core"
    checked = 0
    for path in core.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "ffmpeg" not in text.lower():
            continue
        for at in (found.start() for found in re.finditer(r"""["']-i["'],""", text)):
            checked += 1
            assert re.search(r"\*LOCAL_INPUT, $|-f\", demuxer, $", text[at - 40:at]), path
        for found in re.finditer(r"\[ffprobe,", text):
            assert "*LOCAL_INPUT" in text[found.start():found.start() + 80], path
    assert checked >= 6
