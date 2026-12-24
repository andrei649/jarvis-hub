"""The graphics-card runbook can be followed from PowerShell on Windows.

``docs/GPU_RUNBOOK.md`` gave commands for a POSIX shell (``export``, ``printf``, a ``*.jsonl``
only bash expands), left the GGUF step without commands, and told the owner to set two
variables nothing reads. There is no PowerShell and no graphics card here, so these tests
take the commands out of the page and check what this repository answers for: the settings
exist, the ``nerva`` commands work, the training file is made from a real full-turn export,
and the hub picks the model the page registers. The two Python programs in the page are run
as they stand, with stand-ins for the training libraries.
"""

import fnmatch
import io
import json
import re
import runpy
import shlex
import sys
import threading
import types
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from agents.cli import nerva
from agents.core import settings_db, trajectory
from agents.core.llm.hybrid_router import HybridRouter

ROOT = Path(__file__).resolve().parent.parent
RUNBOOK = (ROOT / "docs" / "GPU_RUNBOOK.md").read_text(encoding="utf-8")
SECTIONS = ("H12.14", "H13.3", "H22.4")
FENCE = re.compile(r"^( *)```([^\n]*)\n(.*?)^\1```$", re.S | re.M)
#: Read by the Ollama server when it starts (https://docs.ollama.com/faq), not by Nerva.
OLLAMA_SERVER = {"OLLAMA_NUM_PARALLEL", "OLLAMA_KEEP_ALIVE", "OLLAMA_FLASH_ATTENTION", "OLLAMA_KV_CACHE_TYPE"}
CARD_GB = 24.0


def _section(item: str) -> str:
    found = re.search(rf"^## {re.escape(item)} .*?(?=^## )", RUNBOOK, re.S | re.M)
    assert found, f"no section {item}"
    return found[0]


def _blocks(item: str) -> list[tuple[str, str]]:
    return [(language.strip(), re.sub(rf"^{indent}", "", body, flags=re.M))
            for indent, language, body in FENCE.findall(_section(item))]


def _commands(item: str) -> list[str]:
    """The commands of a section: here-strings and comments out, continued lines joined."""
    text = "\n".join(body for _language, body in _blocks(item))
    text = re.sub(r"^@'\n.*?^'@", "@''@", text, flags=re.S | re.M)
    text = re.sub(r"`\n\s*", " ", text)
    return [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]


def _args(command: str, **variables: str) -> list[str]:
    """The arguments a native program gets for one runbook command."""
    for name, value in variables.items():
        command = command.replace(f"$({name}.Name)", value).replace(f"${name}", value)
    return shlex.split(command.replace("\\", "/"))


def _one(item: str, needle: str) -> str:
    found = [command for command in _commands(item) if needle in command]
    assert len(found) == 1, found
    return found[0]


# ── the shell ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("item", SECTIONS)
def test_every_command_block_of_the_section_is_powershell(item):
    assert {language for language, _body in _blocks(item)} == {"powershell"}


@pytest.mark.parametrize("item", SECTIONS)
def test_no_command_needs_a_posix_shell(item):
    for command in _commands(item):
        assert not re.match(r"(export|printf|source|cat|sudo)\b", command), command
        assert "&&" not in command and not command.endswith("\\"), command
        assert not re.search(r"(?<![\"'])~/", command), command
        if "*." in command:  # PowerShell hands a pattern to a program as it is written
            assert "Get-ChildItem" in command, command


def test_pytorch_comes_from_the_index_that_has_the_graphics_card_builds():
    assert "--index-url https://download.pytorch.org/whl/cu" in _one("H12.14", "pip install torch")
    assert "torch.cuda.is_available()" in _section("H12.14")


def test_the_gguf_step_has_its_commands_in_order():
    commands = "\n".join(_commands("H12.14"))
    steps = [commands.index(step) for step in (
        "convert_hf_to_gguf.py", "\nllama-quantize ", "\nollama pull ", "| Set-Content -Encoding utf8 \"$work\\Modelfile\"",
        "\nollama create jarvis-agentic")]
    assert steps == sorted(steps)


# ── the settings ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("item", SECTIONS)
def test_every_variable_the_section_names_is_read(item):
    registry = json.loads((ROOT / "agents/core/env_registry.json").read_text(encoding="utf-8"))
    model_code = "".join(path.read_text(encoding="utf-8") for path in (ROOT / "agents/core/llm").glob("*.py"))
    names = set(re.findall(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b", _section(item)))
    names = {name for name in names if not re.fullmatch(r"Q\d_.*", name)} - OLLAMA_SERVER  # Q4_K_M: a file size
    assert not {name for name in names if name.startswith("HOWARD_")}
    for name in names:
        name = re.sub("^JARVIS_", "NERVA_", name)  # two spellings of one variable
        in_family = any(fnmatch.fnmatch(name, family) for family in registry["families"])
        assert name in registry["entries"] or (
            in_family and f'"{name.replace("NERVA_", "JARVIS_", 1)}"' in model_code), name


@pytest.mark.parametrize("item", SECTIONS)
def test_every_admin_setting_the_section_names_exists(item):
    known = {f"{row['category']}.{row['key']}" for row in settings_db.DEFAULTS}
    assert set(re.findall(r"\bllm\.[a-z_]+", _section(item)))  <= known


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False, raising=False)
    settings_db.init_db(force=True)


@pytest.fixture
def ollama():
    """An Ollama that has the runbook's model: it lists a model with its tag, newest first."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"models": [{"name": "qwen3:0.6b"}, {"name": "jarvis-agentic:latest"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    thread.join()
    server.server_close()


async def test_the_hub_uses_the_new_model_after_the_runbooks_settings(store, ollama, monkeypatch):
    for name in ("JARVIS_OLLAMA_URL", "JARVIS_LM_STUDIO_URL", "GEMINI_API_KEY", "GEMINI_API_KEYS",
                 "ANTHROPIC_API_KEY", "ANTHROPIC_API_KEYS"):
        monkeypatch.delenv(name, raising=False)
    settings_db.put_category("llm", {"ollama_url": ollama})
    commands = [command for command in _commands("H12.14") if " config set " in command]
    assert len(commands) == 4
    for command in commands:
        out, err = io.StringIO(), io.StringIO()
        argv = _args(command, maxTokens="16384")
        assert argv[:4] == ["&", "$py", "-m", "agents.cli"]
        code = nerva.main(argv[4:], context=nerva.Context(environ={}, out=out, err=err))
        assert code == nerva.EXIT_OK, err.getvalue()

    router = HybridRouter()
    try:
        await router.detect()
        assert router.active_model == "jarvis-agentic:latest"
        assert router._local_model == "jarvis-agentic:latest"
        assert router._backend.num_ctx == 16384
        # Howard's own setting: he answers with the new model, and there is nothing to note.
        assert router.select_backend("howard", "hi")[1:] == ("jarvis-agentic:latest", "ollama-howard")
        assert router.howard_note() == ""
    finally:
        await router.aclose()


# ── the data and the training ────────────────────────────────────────────────


def _turn(reply: str) -> trajectory.TrajectoryRecorder:
    turn = trajectory.TrajectoryRecorder(agent_id="jarvis", model="m", system="You are Nerva.", prompt="call mom at 6pm")
    turn.note_tools([{"type": "function", "function": {
        "name": "reminder_create", "description": "Set a reminder",
        "parameters": {"type": "object", "properties": {"when": {"type": "string"}}}}}])
    turn.note_message({"role": "assistant", "content": "", "tool_calls": [
        {"id": "c1", "function": {"name": "reminder_create", "arguments": '{"when": "18:00"}'}}]})
    turn.note_message({"role": "tool", "tool_call_id": "c1", "content": "saved"})
    turn.finish(reply)
    return turn


class _Tokenizer:
    """One token for each word; the template writes what a chat template is given."""

    @classmethod
    def from_pretrained(cls, base):
        assert base == "tiny-base"
        return cls()

    def apply_chat_template(self, messages, tools=None, tokenize=True):
        assert tokenize is False
        return json.dumps({"tools": tools, "messages": messages}, ensure_ascii=False) + "\n"

    def __call__(self, text):
        return {"input_ids": text.split()}


def _library(monkeypatch, name, **members):
    module = types.ModuleType(name)
    vars(module).update(members)
    monkeypatch.setitem(sys.modules, name, module)


def test_the_data_folder_command_finds_the_saved_turns(store, tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))
    command = re.fullmatch(r"\$dataRoot = \(& \$py -m agents\.cli (.*?) \| Out-String \| ConvertFrom-Json\)\.data_root",
                           _one("H12.14", "$dataRoot ="))
    out = io.StringIO()
    context = nerva.Context(environ={"JARVIS_HOME": str(tmp_path / "data")}, out=out, err=io.StringIO())
    assert nerva.main(command[1].split(), context=context) == nerva.EXIT_OK
    assert Path(json.loads(out.getvalue())["data_root"]) / "trajectories" == trajectory.trajectory_dir()


def test_a_full_turn_export_becomes_the_training_file_and_is_trained_whole(tmp_path, monkeypatch):
    """The export, the preparation and the training, each with the command the page gives."""
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))
    # A line separator is legal inside a JSON string and must not split the row.
    trajectory.save("sess-1", _turn("Done, 18:00.\u2028Anything else?"))
    trajectory.save("sess-1", _turn("word " * 500))
    work = tmp_path / "work"
    (work / "exports").mkdir(parents=True)
    saved = list((tmp_path / "data" / "trajectories").glob("*.jsonl"))
    assert [path.stem for path in saved] == ["sess-1"]
    assert '"$dataRoot\\trajectories\\*.jsonl"' in _one("H12.14", "foreach ($file in")

    class Client:
        def get(self, path):
            assert path == "/sessions/sess-1/trajectories?format=messages&completed_only=true"
            return {"trajectories": trajectory.export("sess-1", fmt="messages", completed_only=True),
                    "capture_enabled": True}

    command = _one("H12.14", "sessions export").replace("$file.BaseName", "sess-1").replace("$($file.Name)", "sess-1.jsonl")
    argv = _args(command, work=str(work))
    context = nerva.Context(environ={}, out=io.StringIO(), err=io.StringIO(), _client=Client())
    assert nerva.main(argv[4:], context=context) == nerva.EXIT_OK

    program = next(body for _language, body in _blocks("H12.14") if body.startswith("@'\nimport json"))
    source, rest = re.fullmatch(r"@'\n(.*?)^'@ \| Set-Content -Encoding ascii \"\$work\\render.py\"\n(.*)",
                                program, re.S | re.M).groups()
    assert source.isascii()
    (work / "render.py").write_text(source, encoding="ascii")
    _library(monkeypatch, "transformers", AutoTokenizer=_Tokenizer, AutoModelForCausalLM=types.SimpleNamespace(
        from_pretrained=lambda base: f"model of {base}"))
    argv = _args(rest, train="python", work=str(work), base="tiny-base", maxTokens="200")
    printed = io.StringIO()
    monkeypatch.setattr(sys, "stdout", printed)
    monkeypatch.setattr(sys, "argv", argv[2:])
    runpy.run_path(argv[2], run_name="__main__")
    assert printed.getvalue().startswith("1 of 2 turns fit in 200 tokens; the longest has ")
    (row,) = [json.loads(line) for line in (work / "sft.jsonl").read_text(encoding="utf-8").split("\n") if line]
    text = row["text"]
    assert text == text.rstrip()
    for part in ("You are Nerva.", "Set a reminder", "18:00", "saved", "Done, 18:00."):
        assert part in text

    trained = {}

    class Trainer:
        def __init__(self, **given):
            trained.update(given)

        def train(self):
            trained["ran"] = True

        def save_model(self, out):
            trained["out"] = out

    _library(monkeypatch, "torch")
    _library(monkeypatch, "datasets", Dataset=types.SimpleNamespace(from_list=list))
    _library(monkeypatch, "trl", SFTConfig=lambda **given: given, SFTTrainer=Trainer)
    monkeypatch.delitem(sys.modules, "sft_grpo", raising=False)
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.chdir(ROOT)
    argv = _args(_one("H12.14", "sft_grpo.run_sft"), train="python", work=str(work), base="tiny-base", maxTokens="200")
    assert argv[:3] == ["&", "python", "-c"]
    monkeypatch.setattr(sys, "argv", ["-c", *argv[4:]])
    exec(compile(argv[3], "runbook", "exec"), {"__name__": "__main__"})  # noqa: S102 — our own page
    monkeypatch.delitem(sys.modules, "sft_grpo", raising=False)
    assert trained["ran"] and trained["out"] == (work / "ft-jarvis").as_posix()
    assert trained["train_dataset"] == [row] and trained["model"] == "model of tiny-base"
    assert trained["args"]["max_length"] == 200  # the library's default of 1,024 cuts the answer off


def test_the_learning_log_commands_are_ones_the_two_programs_accept(tmp_path, monkeypatch):
    log = tmp_path / "jarvis.jsonl"
    log.write_text('{"task": "hi", "response": "hello", "success": true}\n', encoding="utf-8")
    prepare = _args(_one("H12.14", "prepare_data.py"), logs=str(log), work=str(tmp_path))
    monkeypatch.setattr(sys, "argv", prepare[2:])
    runpy.run_path(str(ROOT / prepare[2]), run_name="__main__")
    assert json.loads((tmp_path / "pairs.jsonl").read_text(encoding="utf-8"))["messages"][1]["content"] == "hello"

    train = _args(_one("H12.14", "--data"), work=str(tmp_path), base="tiny-base")
    program = runpy.run_path(str(ROOT / train[2]))
    asked = []
    program["main"].__globals__["run_sft"] = lambda *args, **options: asked.append((args, options))
    monkeypatch.setattr(sys, "argv", train[2:])
    program["main"]()
    assert asked == [((f"{tmp_path.as_posix()}/pairs.jsonl", "tiny-base", f"{tmp_path.as_posix()}/ft-jarvis"),
                      {"epochs": 1})]


def test_the_full_turn_export_is_named_as_the_data_source():
    section = _section("H12.14")
    assert f'$env:{trajectory.ENV_FLAG} = "1"' in section
    assert "full-turn session export" in section
    assert section.index("sessions export") < section.index("prepare_data.py")
    assert f"{trajectory.MAX_TEXT_CHARS:,} characters" in section
    assert f"{trajectory.MAX_SESSION_BYTES // 2**20} MB" in section
    assert f"last {trajectory.MAX_EXPORT_RECORDS:,} turns" in section


# ── the limits and what is not known ─────────────────────────────────────────


def _rows(item: str) -> list[list[str]]:
    lines = re.findall(r"^\| (?!Base model|Target )(.*) \|$", _section(item), re.M)
    return [[cell.strip() for cell in line.split(" | ")] for line in lines]


def _number(cell: str) -> float:
    return float(re.match(r"[\d.]+", cell)[0])


def test_the_training_memory_table_adds_up_and_says_what_does_not_fit():
    rows = _rows("H12.14")
    assert [row[0] for row in rows] == ["`Qwen/Qwen3-0.6B`", "`Qwen/Qwen3-1.7B`", "`Qwen/Qwen3-4B`"]
    for _model, parameters, memory, verdict in rows:
        assert _number(memory) == pytest.approx(_number(parameters) * 8, abs=0.1)
        assert ("does not fit" in verdict) == (_number(memory) > CARD_GB)
    # From each model's config.json: hidden size, layers, MLP size, attention heads. A shared word table counts once.
    shapes = [(1024, 28, 3072, 16), (2048, 28, 6144, 16), (2560, 36, 9728, 32)]
    for (_model, parameters, *_rest), (hidden, layers, mlp, heads) in zip(rows, shapes, strict=True):
        attention = 2 * hidden * 128 * (heads + 8) + 2 * 128
        counted = 151_936 * hidden + layers * (attention + 3 * hidden * mlp + 2 * hidden) + hidden
        assert _number(parameters) == pytest.approx(counted / 1e9, abs=0.005)
    # The page starts with a model that fits, not with the program's own default.
    assert '$base = "Qwen/Qwen3-0.6B"' in _section("H12.14")


def test_the_draft_model_memory_table_adds_up_and_says_what_does_not_fit():
    rows = _rows("H13.3")
    assert len(rows) == 2
    for _target, weights, draft, context, total, verdict in rows:
        assert _number(total) == pytest.approx(_number(weights) + _number(draft) + _number(context), abs=0.11)
        assert ("does not fit" in verdict) == (_number(total) > CARD_GB)


def test_the_speed_check_names_the_model_and_the_address_of_each_server():
    """The block is written for llama.cpp; the list above it changes what another server needs."""
    served, verify = _section("H13.3").split("### Verify", 1)
    llama, vllm, lm_studio = (served.split(f"### Option {letter} ", 1)[1].split("\n### ", 1)[0] for letter in "ABC")
    alias, port = re.search(r"--alias (\S+) --port (\d+)", llama).groups()
    assert f'\n$model = "{alias}"\n$server = "http://localhost:{port}"\n' in verify
    assert "--model $model --url $server --compare\n" in verify
    model, same_port = re.search(r"^model: (\S+)\nport: (\d+)$", vllm, re.M).groups()
    assert f'`$model = "{model}"`' in verify and same_port == port
    assert re.search(r"^speculative-config:\n(?:  .+\n){3}(?! )", vllm, re.M), "the three lines to take out"
    name = re.search(r"--identifier (\S+)", lm_studio)[1]
    address = re.search(r"http://127\.0\.0\.1:(\d+)/v1", lm_studio)[1]
    assert f'`$model = "{name}"` and `$server = "http://localhost:{address}"`' in verify


def test_the_concurrency_section_says_what_a_second_request_costs():
    assert "multiplies the context memory" in _section("H22.4")


def test_the_page_says_what_was_not_run():
    assert re.search(r"\*\*Not run:\*\* anything on Windows", RUNBOOK)
