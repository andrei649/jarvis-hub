"""DRA-62: a tester measures one local model on one card with one command. H13.3: the same command
compares a load with a draft model against one without. H22.4: it shows if two requests overlap.

Every test runs the command itself (``main()``, once as a separate process) against a fake
Ollama or LM Studio on loopback, which reports known counts and times.
"""

import contextlib
import io
import json
import os
import re
import shlex
import socket
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from scripts import bench_local_model as bench

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "bench_local_model.py"
GB = 10**9
RTX_3060_TI = "NVIDIA GeForce RTX 3060 Ti, 8192, 7100, 560.94\n"


class _QuietServer(ThreadingHTTPServer):
    """The command may hang up in the middle of a reply; the fake must not print that as its own error."""

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)


class Fake:
    """A model server that keeps its own time: ``now`` moves only when a reply says so."""

    def __init__(self, kind="ollama"):
        self.kind, self.now, self.read_clock = kind, 100.0, threading.Event()
        self.requests, self.prompts, self.bodies = [], [], []
        self.first_token = [0.25]               # seconds, one for each prompt, the last one repeats
        self.counts = [(200, 4 * GB)]           # tokens and nanoseconds, the same way
        self.lines = None                       # replaces the reply to a measured prompt
        self.status, self.redirect = 200, None
        self.reply_extra = {}
        self.texts = [("Hm", "A bicycle")]      # thoughts and answer, one for each prompt, the last one repeats
        self.answer_seconds = [50.0]            # from the first token to the end, the same way
        self.slots = None                       # requests served at once: 1 or 2, for the overlap tests
        self.calls, self.turn, self.told = 0, threading.Lock(), threading.Condition()
        self.both = threading.Barrier(2, action=self._write_together)
        self.installed = [{"name": "qwen2.5:7b", "size": 4_683_087_332,
                           "details": {"quantization_level": "Q4_K_M", "parameter_size": "7.6B"}}]
        self.running = [{"name": "qwen2.5:7b", "size": 6 * GB, "size_vram": 6 * GB, "context_length": 4096,
                         "details": {"quantization_level": "Q4_K_M"}}]
        self.lm_models = [{"id": "qwen2.5-7b-instruct", "type": "llm", "quantization": "Q4_K_M", "state": "loaded",
                           "loaded_context_length": 8192, "max_context_length": 32768}]
        self.lm_sizes = [{"key": "qwen2.5-7b-instruct", "size_bytes": 4_683_087_332}]
        self.served = [{"id": "qwen3-14b", "object": "model", "owned_by": "llamacpp",
                        "meta": {"n_ctx": 16384, "size": 9_001_752_960, "ftype": "Q4_K - Medium"}}]
        self.also_lists_tags = False            # llama-server answered Ollama's list too, until late 2026
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args):
                return

            def _json(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                if outer.redirect:
                    self.send_header("Location", outer.redirect)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):  # noqa: N802
                outer.requests.append(("GET", self.path))
                if outer.redirect:
                    self._json(307, {})
                elif (outer.kind, self.path) in (("ollama", "/api/tags"), ("ollama", "/api/ps")):
                    self._json(200, {"models": outer.installed if self.path == "/api/tags" else outer.running})
                elif (outer.kind, self.path) == ("ollama", "/api/version"):
                    self._json(200, {"version": "0.13.5"})
                elif (outer.kind, self.path) == ("lm", "/api/v0/models"):
                    self._json(200, {"object": "list", "data": outer.lm_models})
                elif (outer.kind, self.path) == ("lm", "/api/v1/models"):
                    self._json(200, {"models": outer.lm_sizes})
                elif (outer.kind, self.path) == ("openai", "/v1/models") or (
                        outer.kind == "openai" and outer.also_lists_tags and self.path == "/api/tags"):
                    self._json(200, {"object": "list", "data": outer.served,
                                     "models": [{"name": row["id"]} for row in outer.served]})
                else:
                    self._json(200 if outer.kind == "lm" else 404, {"error": "Unexpected endpoint or method."})

            def do_POST(self):  # noqa: N802
                outer.requests.append(("POST", self.path))
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                nth = len(outer.prompts)
                outer.bodies.append(body)
                delay = outer.first_token[min(nth, len(outer.first_token) - 1)]
                tokens, nanoseconds = outer.counts[min(nth, len(outer.counts) - 1)]
                thought, answer = outer.texts[min(nth, len(outer.texts) - 1)]
                seconds = outer.answer_seconds[min(nth, len(outer.answer_seconds) - 1)]
                if outer.kind != "ollama":
                    outer.now += delay + seconds
                if outer.kind == "openai":
                    outer.prompts.append(body["messages"])
                    self._json(outer.status, {
                        "model": body["model"], "usage": {"completion_tokens": tokens},
                        "choices": [{"message": {"content": answer, "reasoning_content": thought}}],
                        **outer.reply_extra})
                    return
                if outer.kind == "lm":
                    outer.prompts.append(body["messages"])
                    self._json(outer.status, {
                        "model": body["model"], "choices": [{"message": {"content": answer, "reasoning_content": thought}}],
                        "usage": {"completion_tokens": tokens},
                        "stats": {"tokens_per_second": tokens / (nanoseconds / GB), "time_to_first_token": delay},
                        "model_info": {"quant": "Q4_K_M", "context_length": 8192},
                        "runtime": {"name": "llama.cpp-win-x86_64-nvidia-cuda-avx2", "version": "1.50.2"},
                        **outer.reply_extra})
                    return
                outer.prompts.append(body["prompt"])
                if outer.status != 200:
                    self._json(outer.status, {"error": "model requires more system memory"})
                    return
                self.send_response(200)
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                if outer.slots:
                    self._overlap(outer, nth, {"done": True, "eval_count": tokens, "eval_duration": nanoseconds})
                elif outer.lines is not None:
                    for line in outer.lines:
                        self._line(line)
                else:
                    outer.read_clock.clear()
                    self._line({"response": "", "done": False})         # nothing written yet
                    outer.now += delay
                    self._line({"response": "", "thinking": thought or None, "done": False})
                    if not thought:
                        self._line({"response": answer[:1], "done": False})
                        answer = answer[1:]
                    outer.read_clock.wait(5)                            # the bench noted the first token
                    outer.now += seconds
                    self._line({"response": answer, "done": False})
                    self._line({"response": "", "done": True, "eval_count": tokens, "eval_duration": nanoseconds,
                                "load_duration": 30_000_000, **outer.reply_extra})
                self.wfile.write(b"0\r\n\r\n")

            def _overlap(self, outer, nth, end):
                """The bench loads the model, then asks one alone and two together, again and again.
                It reads the clock three times a request: start, first token, end."""
                loaded, turn = nth > 0, (nth - 1) % 3
                read = 3 + 9 * ((nth - 1) // 3) if loaded else 0        # clock readings before this round
                if not loaded or turn == 0:
                    self._line({"response": "A"})
                    outer.until(read + 2)
                    outer.now += 4.0
                    self._line(end)
                elif outer.slots == 2:
                    self._line({"response": "A"})
                    outer.pair_read = read + 3 + 4                      # two starts and two first tokens
                    outer.both.wait(5)
                    self._line(end)
                else:
                    outer.until(read + 3 + 2)                           # both were sent
                    with outer.turn:
                        read = outer.calls
                        self._line({"response": "A"})
                        outer.until(read + 1)
                        outer.now += 4.0
                        self._line(end)
                        outer.until(read + 2)

            def _line(self, body):
                data = json.dumps(body).encode() + b"\n"
                self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
                self.wfile.flush()

        self.server = _QuietServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def clock(self):
        value = self.now
        self.read_clock.set()
        with self.told:
            self.calls += 1
            self.told.notify_all()
        return value

    def until(self, calls):
        with self.told:
            assert self.told.wait_for(lambda: self.calls >= calls, 5), (self.calls, calls)

    def _write_together(self):
        self.until(self.pair_read)
        self.now += 5.0

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def fake(monkeypatch, tmp_path):
    servers = []

    def start(kind="ollama"):
        server = Fake(kind)
        servers.append(server)
        monkeypatch.setattr(bench, "_clock", lambda: sum(one.clock() for one in servers))
        return server

    monkeypatch.setattr(bench, "_nvidia_smi", lambda: RTX_3060_TI)
    monkeypatch.chdir(tmp_path)
    yield start
    for server in servers:
        server.close()


def _run(capsys, server, *extra, model="qwen2.5:7b"):
    code = bench.main(["--model", model, "--url", server.url, *extra])
    said = capsys.readouterr()
    written = sorted(Path.cwd().glob("*.json"))
    return code, said, [json.loads(path.read_text(encoding="utf-8")) for path in written]


def _row(said):
    return next(line for line in said.out.splitlines() if line.startswith("| "))


def test_known_counts_and_times_give_the_finished_row_and_the_json_file(fake, capsys):
    server = fake()
    code, said, (record,) = _run(capsys, server)
    assert code == 0, said.err
    assert _row(said) == (
        "| **8 GB** (NVIDIA GeForce RTX 3060 Ti, driver 560.94) | `qwen2.5:7b` Q4_K_M, `ctx=4096` "
        "| **250 ms** p50 (250 ms p95) | **50.0 tok/s** p50 | off | 100% GPU; comfortable to chat |")
    assert record["cards"] == [{"name": "NVIDIA GeForce RTX 3060 Ti", "vram_mb": 8192, "driver": "560.94"}]
    assert record["model"] == "qwen2.5:7b" and record["quantization"] == "Q4_K_M"
    assert record["context_length"] == 4096
    assert record["first_token_ms"] == {"p50": 250.0, "p95": 250.0}
    assert record["tokens_per_second"] == {"p50": 50.0, "min": 50.0, "max": 50.0}
    assert record["gpu"] == {"label": "all on the GPU", "percent": 100, "at_most": False, "source": "Ollama"}
    assert record["table_row"] == _row(said)
    assert record["server"] == {"name": "Ollama", "version": "0.13.5"}


def test_the_row_fits_the_table_of_the_benchmarks_page(fake, capsys):
    page = (REPO / "docs/HARDWARE_BENCHMARKS.md").read_text(encoding="utf-8")
    header = next(line for line in page.splitlines() if line.startswith("| VRAM tier"))
    server = fake()
    server.installed[0]["name"] = server.running[0]["name"] = "odd|name:7b"
    _, said, _ = _run(capsys, server, model="odd|name:7b")
    row = _row(said)
    assert len(re.split(r"(?<!\\)\|", row)) == len(header.split("|"))
    assert re.match(r"^\| \*\*(\d+ GB|CPU-only)\*\*", row)          # as the page's own test reads a tier


def test_p50_and_p95_come_from_the_measured_runs_and_not_from_the_loading_one(fake, capsys):
    server = fake()
    server.first_token = [90.0, *(n / 100 for n in range(20, 0, -1))]           # 200 ms down to 10 ms
    server.counts = [(200, 100 * GB), *([(200, 4 * GB)] * 10), *([(200, 5 * GB)] * 10)]
    code, said, (record,) = _run(capsys, server, "--runs", "20")
    assert code == 0, said.err
    assert record["first_token_ms"] == {"p50": 105.0, "p95": 190.0}
    assert record["tokens_per_second"] == {"p50": 45.0, "min": 40.0, "max": 50.0}
    assert len(record["runs"]) == 20
    assert "differ by more than 10%" in said.err


def test_every_prompt_is_the_same_fixed_text(fake, capsys):
    server = fake()
    _, _, (record,) = _run(capsys, server, "--runs", "3")
    assert set(server.prompts) == {bench.PROMPT} and len(server.prompts) == 4
    assert record["prompt"] == bench.PROMPT
    assert all(body == server.bodies[0] for body in server.bodies)


@pytest.mark.parametrize(("on_card", "percent", "said_in_row"), [
    (3_720_000_000, 62, "**split: 62% GPU / 38% CPU**"),
    (5_999_999_999, 99, "**split: 99% GPU / 1% CPU**"),             # never rounded up to all of it
    (1, 1, "**split: 1% GPU / 99% CPU**"),
])
def test_a_model_split_between_gpu_and_cpu_is_labelled_as_split(fake, capsys, on_card, percent, said_in_row):
    server = fake()
    server.running[0]["size_vram"] = on_card
    code, said, (record,) = _run(capsys, server)
    assert code == 0
    assert said_in_row in _row(said) and "100% GPU" not in _row(said)
    assert record["gpu"] == {"label": "split", "percent": percent, "at_most": False, "source": "Ollama"}


def test_a_model_that_ran_on_the_processor_is_a_cpu_only_row(fake, capsys):
    server = fake()
    server.running[0]["size_vram"] = 0
    server.counts = [(100, 20 * GB)]
    _, said, (record,) = _run(capsys, server)
    assert _row(said).startswith("| **CPU-only** (") and "| 100% CPU; usable, slow |" in _row(said)
    assert record["gpu"]["percent"] == 0 and record["cards"]


def test_a_computer_without_a_card_is_not_asked_for_its_name(fake, capsys, monkeypatch):
    monkeypatch.setattr(bench, "_nvidia_smi", lambda: "")
    monkeypatch.setattr(bench, "_other_card", list)
    server = fake()
    server.running[0]["size_vram"] = 0
    code, said, _ = _run(capsys, server)
    assert code == 0 and _row(said).startswith("| **CPU-only** (")
    assert "--card" not in said.err


def test_a_share_ollama_does_not_report_is_not_called_all_on_the_gpu(fake, capsys):
    server = fake()
    server.running = []
    code, said, (record,) = _run(capsys, server)
    assert code == 0
    assert record["gpu"]["percent"] is None and "GPU share not reported" in _row(said)
    assert "100% GPU" not in _row(said)


def test_a_second_loaded_model_is_named_in_the_deep_slot_column(fake, capsys):
    server = fake()
    server.running.append({"name": "gemma2:27b", "size": GB, "size_vram": GB})
    _, said, (record,) = _run(capsys, server)
    assert "| 1 other model loaded |" in _row(said) and record["other_models_loaded"] == 1


@pytest.mark.parametrize("mode", [[], ["--overlap"], ["--compare"], ["--compare", "--url", "http://127.0.0.1:1", "--compare-url"]],
                         ids=["measure", "overlap", "compare", "second load"])
@pytest.mark.parametrize("url", [
    "http://192.168.1.20:11434", "http://10.0.0.5:11434", "http://ollama.example:11434", "https://ollama.com",
    "http://127.0.0.1.example.com:11434", "http://127.0.0.1@evil.example:11434", "http://0.0.0.0:11434",
    "http://[::ffff:8.8.8.8]:11434", "http://localhost.example:11434", "file:///etc/hosts", "", "11434",
    "http://127.0.0.1:99999", "http://[::1",
])
def test_an_address_that_is_not_this_computer_is_refused_before_any_connection(monkeypatch, capsys, tmp_path, url, mode):
    def no_network(*args, **_kwargs):
        raise AssertionError(f"a connection was tried: {args}")

    for name in ("create_connection", "getaddrinfo"):
        monkeypatch.setattr(socket, name, no_network)
    monkeypatch.chdir(tmp_path)
    argv = [*mode, url] if "--compare-url" in mode else [*mode, "--url", url]
    assert bench.main(["--model", "qwen2.5:7b", *argv]) == 1
    said = capsys.readouterr()
    assert "only this computer" in said.err and not said.out
    assert not list(tmp_path.iterdir())


def test_neither_a_proxy_nor_a_redirect_takes_a_request_elsewhere(fake, capsys, monkeypatch):
    server, other = fake(), fake()
    for name in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, other.url)
    server.redirect = f"{other.url}/api/tags"
    code, said, written = _run(capsys, server)
    assert code == 1 and "Traceback" not in said.err
    assert server.requests and not other.requests and not written


def test_a_model_that_is_not_installed_is_not_downloaded(fake, capsys):
    server = fake()
    code, said, written = _run(capsys, server, model="llama3.1:8b")
    assert code == 1 and not written
    assert "ollama pull llama3.1:8b" in said.err and "downloads nothing" in said.err
    assert "qwen2.5:7b" in said.err                                  # what is installed
    assert {method for method, _ in server.requests} == {"GET"}


def test_a_measurement_only_reads_lists_and_asks_for_answers(fake, capsys):
    server = fake()
    _run(capsys, server)
    assert set(server.requests) == {("GET", "/api/tags"), ("GET", "/api/version"), ("GET", "/api/ps"),
                                    ("POST", "/api/generate")}


@pytest.mark.parametrize("row", [
    {"name": "gpt-oss:120b-cloud"},
    {"name": "qwen3-coder:cloud"},
    {"name": "mine:latest", "remote_host": "https://ollama.com:443", "remote_model": "gpt-oss:120b"},
])
def test_a_model_that_ollama_runs_in_its_cloud_is_refused_before_the_prompt(fake, capsys, row):
    server = fake()
    server.installed.append(row)
    code, said, written = _run(capsys, server, model=row["name"])
    assert code == 1 and not server.prompts and not written
    assert "not on this computer" in said.err


def test_a_reply_that_names_a_remote_model_is_no_measurement(fake, capsys):
    server = fake()
    server.reply_extra = {"remote_host": "https://ollama.com:443"}
    code, said, written = _run(capsys, server)
    assert code == 1 and "not on this computer" in said.err and not written
    assert len(server.prompts) == 1


def test_the_result_names_neither_the_user_nor_the_computer_nor_a_folder(fake, capsys, monkeypatch, tmp_path):
    for name in ("LOGNAME", "USER", "LNAME", "USERNAME"):
        monkeypatch.setenv(name, "Ioana-P")
    monkeypatch.setattr(socket, "gethostname", lambda: "IOANA-DESK.lan")
    home = tmp_path / "home" / "ioana.popescu"
    home.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    server = fake()
    name = "ioana-p/desk-ioana-desk-ioana.popescu:7b"
    server.installed[0]["name"] = server.running[0]["name"] = name
    server.running[0]["details"]["parent_model"] = r"C:\Users\ioana-p\models\x.gguf"
    code, said, _ = _run(capsys, server, model=name)
    assert code == 0, said.err
    path = next(Path.cwd().glob("*.json"))
    everything = " ".join([said.out, said.err, path.name, path.read_text(encoding="utf-8")]).lower()
    for private in ("ioana", "desk.lan", str(tmp_path).lower(), "users", ".gguf", server.url):
        assert private not in everything, private


def test_a_model_name_that_is_a_path_keeps_only_its_file_name(fake, capsys):
    server = fake("lm")
    server.lm_models[0]["id"] = "C:\\Models\\private folder\\qwen.gguf"
    code, said, (record,) = _run(capsys, server, model="C:\\Models\\private folder\\qwen.gguf")
    assert code == 0, said.err
    assert record["model"] == "qwen.gguf" and "private folder" not in said.out + said.err


@pytest.mark.parametrize(("error", "shown"), [
    (r"unable to load model: C:\Users\some one\.ollama\blobs\sha256-1 (out of memory)",
     "unable to load model: sha256-1 (out of memory)"),
    ("open path=/home/some one/x.gguf", "open path=x.gguf"),
    ("open:/home/some one/x.gguf", "open:x.gguf"),
    ("open [/home/some one/x.gguf]", "open [x.gguf]"),
    ("open file:///home/some one/x.gguf", "open file://x.gguf"),
    ("no answer from https://registry.example/v2", "no answer from https://registry.example/v2"),
])
def test_a_folder_in_the_servers_error_is_left_out_and_the_reason_stays(fake, capsys, error, shown):
    server = fake()
    server.lines = [{"error": error}]
    _, said, _ = _run(capsys, server)
    assert f"Ollama failed: {shown}\n" in said.err


def test_a_second_run_keeps_the_first_file(fake, capsys):
    server = fake()
    _run(capsys, server)
    first = {path: path.read_bytes() for path in Path.cwd().glob("*.json")}
    server.counts = [(200, 8 * GB)]
    _, _, records = _run(capsys, server)
    assert len(records) == 2
    assert all(path.read_bytes() == data for path, data in first.items())


def test_the_file_goes_where_the_tester_says(fake, capsys, tmp_path):
    server, target = fake(), tmp_path / "out" / "mine.json"
    code, said, written = _run(capsys, server, "--json-out", str(target))
    assert code == 1 and "folder" in said.err and not server.prompts and not written     # said before it measures
    target.parent.mkdir()
    code, said, _ = _run(capsys, server, "--json-out", str(target))
    assert code == 0 and json.loads(target.read_text(encoding="utf-8"))["table_row"] == _row(said)


@pytest.mark.parametrize(("lines", "why"), [
    ([{"response": "A", "done": False}, {"error": "llama runner process has terminated"}], "has terminated"),
    ([{"response": "A", "done": False}], "stopped before"),
    ([{"response": "A", "done": False}, {"done": True}], "did not report"),
    ([{"response": "A", "done": False}, {"done": True, "eval_count": 200, "eval_duration": 0}], "did not report"),
    ([{"response": "A", "done": False}, {"done": True, "eval_count": True, "eval_duration": 5}], "did not report"),
    ([{"response": "A", "done": False}, {"done": True, "eval_count": 3, "eval_duration": GB}], "too short"),
    ([{"response": "", "done": False}, {"done": True, "eval_count": 200, "eval_duration": GB}], "no text"),
    (["not an object"], "cannot read"),
])
def test_an_answer_that_cannot_be_timed_gives_no_numbers(fake, capsys, lines, why):
    server = fake()
    server.lines = lines
    code, said, written = _run(capsys, server)
    assert code == 1 and why in said.err and "Traceback" not in said.err
    assert not said.out.strip() and not written


def test_the_servers_own_reason_is_passed_on(fake, capsys):
    server = fake()
    server.status = 500
    code, said, _ = _run(capsys, server)
    assert code == 1 and "requires more system memory" in said.err


def test_no_server_running_says_what_to_start(capsys, monkeypatch, tmp_path):
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    monkeypatch.chdir(tmp_path)
    assert bench.main(["--model", "qwen2.5:7b", "--url", f"http://localhost:{port}"]) == 1
    assert "Start Ollama or LM Studio" in capsys.readouterr().err


def test_without_an_address_both_usual_ports_are_asked_and_the_server_with_the_model_answers(fake, capsys, monkeypatch):
    assert bench.DEFAULT_URLS == ("http://127.0.0.1:11434", "http://127.0.0.1:1234")
    ollama, studio = fake(), fake("lm")
    monkeypatch.setattr(bench, "DEFAULT_URLS", (ollama.url, studio.url))
    assert bench.main(["--model", "Qwen2.5-7B-Instruct", "--runs", "3"]) == 0
    assert not ollama.prompts and len(studio.prompts) == 4
    capsys.readouterr()
    assert bench.main(["--model", "absent"]) == 1
    said = capsys.readouterr().err
    assert "Ollama: qwen2.5:7b" in said and "LM Studio: qwen2.5-7b-instruct" in said


def test_the_name_localhost_is_dialled_as_127_0_0_1_and_never_looked_up(fake, capsys, monkeypatch):
    server, real, asked = fake(), socket.getaddrinfo, set()
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, *rest, **named: asked.add(host) or real(host, *rest, **named))
    server.url = server.url.replace("127.0.0.1", "localhost") + "/v1/"
    code, said, _ = _run(capsys, server)
    assert code == 0, said.err
    assert "localhost" not in asked


def test_a_stopped_measurement_writes_nothing(fake, capsys, monkeypatch):
    def stop():
        raise KeyboardInterrupt

    server = fake()
    monkeypatch.setattr(bench, "_clock", stop)
    code, said, written = _run(capsys, server)
    assert code == 130 and not written and not said.out


# LM Studio

def test_lm_studio_gives_the_same_row_from_its_own_numbers(fake, capsys):
    server = fake("lm")
    code, said, (record,) = _run(capsys, server, "--gpu-layers", "28/28", model="qwen2.5-7b-instruct")
    assert code == 0, said.err
    assert _row(said) == (
        "| **8 GB** (NVIDIA GeForce RTX 3060 Ti, driver 560.94) | `qwen2.5-7b-instruct` Q4_K_M, `ctx=8192` "
        "| **250 ms** p50 (250 ms p95) | **50.0 tok/s** p50 | off | 100% GPU; comfortable to chat |")
    assert record["gpu"]["source"] == "typed by the tester"
    assert record["server"] == {"name": "LM Studio", "runtime": "llama.cpp-win-x86_64-nvidia-cuda-avx2 1.50.2"}
    assert set(server.requests) == {("GET", "/api/v0/models"), ("GET", "/api/v1/models"), ("GET", "/api/tags"),
                                    ("POST", "/api/v0/chat/completions")}
    assert "LM Link" in said.err


def test_lm_studio_without_a_share_says_so_and_how_to_add_it(fake, capsys):
    code, said, (record,) = _run(capsys, fake("lm"), model="qwen2.5-7b-instruct")
    assert code == 0 and "GPU share not reported" in _row(said) and record["gpu"]["percent"] is None
    assert "--gpu-layers" in said.err


@pytest.mark.parametrize(("typed", "size", "percent", "said_in_row"), [
    ([], 14_200_000_000, 52, "at most 52% GPU**"),      # the card held 7100 MiB, the file has 14.2 GB
    (["--gpu-layers", "48/48"], 14_200_000_000, 52, "at most 52% GPU**"),       # the card wins over what was typed
    (["--gpu-layers", "12/48"], 14_200_000_000, 25, "25% GPU / 75% CPU**"),
    (["--gpu-layers", "14/28"], 4_683_087_332, 50, "50% GPU / 50% CPU**"),
])
def test_a_split_lm_studio_model_is_labelled_as_split(fake, capsys, typed, size, percent, said_in_row):
    server = fake("lm")
    server.lm_sizes[0]["size_bytes"] = size
    _, said, (record,) = _run(capsys, server, *typed, model="qwen2.5-7b-instruct")
    assert record["gpu"]["label"] == "split" and record["gpu"]["percent"] == percent
    assert f"**split: {said_in_row}" in _row(said) and "100% GPU" not in _row(said)


def test_another_model_answering_is_no_measurement(fake, capsys):
    server = fake("lm")
    server.reply_extra = {"model": "phi-4"}
    code, said, written = _run(capsys, server, model="qwen2.5-7b-instruct")
    assert code == 1 and "phi-4" in said.err and not written


def test_an_lm_studio_model_that_is_missing_is_not_downloaded(fake, capsys):
    server = fake("lm")
    code, said, _ = _run(capsys, server, model="gemma-2-27b-it")
    assert code == 1 and "downloads nothing" in said.err and "qwen2.5-7b-instruct" in said.err
    assert not server.prompts


# The card

@pytest.mark.parametrize(("smi", "tier"), [
    ("NVIDIA GeForce RTX 3080, 12288, 9000, 560.94\n", "**12 GB** (NVIDIA GeForce RTX 3080, driver 560.94)"),
    ("NVIDIA GeForce RTX 4080, 16376, 9000, 560.94\n", "**16 GB** (NVIDIA GeForce RTX 4080, driver 560.94)"),
    ("A, 8192, 100, 5\nB, 12288, 100, 5\n", "**8 GB + 12 GB** (A + B, driver 5)"),
    ("NVIDIA GB10, [N/A], [N/A], 580.1\n", "**VRAM not reported** (NVIDIA GB10, driver 580.1)"),
])
def test_the_row_names_the_card_the_driver_reports(fake, capsys, monkeypatch, smi, tier):
    monkeypatch.setattr(bench, "_nvidia_smi", lambda: smi)
    _, said, _ = _run(capsys, fake())
    assert _row(said).startswith(f"| {tier} |")


def test_a_card_nobody_can_read_is_typed_by_the_tester(fake, capsys, monkeypatch):
    monkeypatch.setattr(bench, "_nvidia_smi", lambda: "")
    monkeypatch.setattr(bench, "_other_card", list)
    server = fake()
    _, said, _ = _run(capsys, server)
    assert _row(said).startswith("| **card not detected** |") and "--card" in said.err
    code, said, records = _run(capsys, server, "--card", "Radeon RX 7800 XT", "--vram-gb", "16")
    assert code == 0 and _row(said).startswith("| **16 GB** (Radeon RX 7800 XT, driver not reported) |")
    assert any(r["cards"] and r["cards"][0]["source"] == "typed by the tester" for r in records)


def test_an_apple_chip_is_not_filed_under_a_graphics_card_tier(fake, capsys, monkeypatch):
    from agents.core import hardware

    monkeypatch.setattr(bench, "_nvidia_smi", lambda: "")
    monkeypatch.setattr(hardware, "detect_gpu", lambda *_a, **_k: {
        "name": "Apple Silicon (unified memory)", "kind": "apple", "vram_total_mb": 18432,
        "unified_memory_total_mb": 24576, "measured": True})
    _, said, _ = _run(capsys, fake())
    assert _row(said).startswith("| **24 GB unified memory** (Apple Silicon")


# With and without a draft model

SAME = "A bicycle stays upright because it steers into the fall."


def _pair(fake, kind="openai", with_seconds=3.75, without_seconds=7.75):
    """Two loads on two ports: 200 tokens in 4 seconds with the draft model, in 8 without."""
    drafted, plain = fake(kind), fake(kind)
    for server, seconds in ((drafted, with_seconds), (plain, without_seconds)):
        server.texts, server.answer_seconds = [("", SAME)], [seconds]
    return drafted, plain


def _compare(capsys, drafted, plain, *extra, model="qwen3-14b"):
    code = bench.main(["--model", model, "--url", drafted.url, "--compare", "--compare-url", plain.url, *extra])
    said = capsys.readouterr()
    return code, said, json.loads(said.out) if said.out else None


class _Keyboard:
    """Each Enter first does what the owner does before pressing it; then nobody is there."""

    def __init__(self, *steps):
        self.steps = list(steps)

    def readline(self):
        if not self.steps:
            return ""
        self.steps.pop(0)()
        return "\n"


@pytest.mark.parametrize(("kind", "model"), [("openai", "qwen3-14b"), ("lm", "qwen2.5-7b-instruct"), ("ollama", "qwen2.5:7b")])
def test_compare_reports_identical_text_and_the_right_speed_ratio(fake, capsys, kind, model):
    code, said, result = _compare(capsys, *_pair(fake, kind), model=model)
    assert code == 0, said.err
    assert result["identical"] is True and result["speed_ratio"] == 2.0 and result["verdict"].startswith("helps")
    assert result["with_draft"]["tokens_per_second"] == {"p50": 50.0, "min": 50.0, "max": 50.0}
    assert result["without_draft"]["tokens_per_second"]["p50"] == 25.0
    assert result["same_characters"] == result["with_draft"]["characters"] == len(SAME)
    assert result["cards"][0]["name"] == "NVIDIA GeForce RTX 3060 Ti"
    assert not list(Path.cwd().iterdir())                           # only printed


@pytest.mark.parametrize("other", [("", SAME[:-5] + "wind."), ("", SAME + " Yes."), ("Hm", SAME), (SAME, "")])
def test_compare_reports_a_difference_when_one_reply_differs(fake, capsys, other):
    drafted, plain = _pair(fake)
    drafted.texts = [("", SAME)] * 3 + [other]                      # the loading answer, two counted ones, the third
    code, said, result = _compare(capsys, drafted, plain)
    assert code == 0, said.err
    assert result["identical"] is False and result["speed_ratio"] == 2.0
    assert "helps" not in result["verdict"]
    assert result["with_draft"]["same_text_every_time"] is False and result["without_draft"]["same_text_every_time"] is True


def test_a_load_that_always_writes_another_text_is_a_difference_and_the_place_is_given(fake, capsys):
    drafted, plain = _pair(fake)
    drafted.texts = [("", SAME[:9] + "?" + SAME[10:])]
    _, _, result = _compare(capsys, drafted, plain)
    assert result["identical"] is False and result["same_characters"] == 9
    assert result["verdict"].startswith("do not use it")
    assert result["with_draft"]["same_text_every_time"] is True


@pytest.mark.parametrize(("seconds", "ratio", "verdict"), [
    ([9.75], 0.8, "slower"),
    ([7.75], 1.0, "no clear difference"),
    ([3.75, 3.75, 9.75, 3.75], 2.0, "no clear difference"),         # one counted answer was slower than without
    ([7.55], 1.03, "no clear difference"),
])
def test_the_verdict_follows_every_counted_answer_and_not_only_the_middle_one(fake, capsys, seconds, ratio, verdict):
    drafted, plain = _pair(fake)
    drafted.answer_seconds = seconds
    _, _, result = _compare(capsys, drafted, plain)
    assert result["identical"] is True and result["speed_ratio"] == ratio
    assert result["verdict"].startswith(verdict)


def test_both_loads_get_the_same_prompt_at_temperature_0(fake, capsys):
    drafted, plain = _pair(fake)
    _compare(capsys, drafted, plain, "--runs", "4")
    assert len(drafted.bodies) == len(plain.bodies) == 5
    assert all(body == drafted.bodies[0] for body in drafted.bodies + plain.bodies)
    assert drafted.bodies[0]["temperature"] == 0 and drafted.prompts[0][0]["content"] == bench.PROMPT


def test_one_address_is_measured_before_and_after_the_owner_loads_the_model_again(fake, capsys, monkeypatch):
    """A card holds one of the two loads, so the second one takes the place of the first."""
    server = fake("openai")
    server.texts, server.answer_seconds = [("", SAME)], [3.75]
    served = server.served

    def stop():
        assert len(server.prompts) == 4                             # the first load is done
        server.served = []

    def start_plain():
        server.served, server.answer_seconds = served, [7.75]

    monkeypatch.setattr(sys, "stdin", _Keyboard(stop, start_plain))
    code = bench.main(["--model", "qwen3-14b", "--url", server.url, "--compare"])
    said = capsys.readouterr()
    assert code == 0, said.err
    assert json.loads(said.out)["speed_ratio"] == 2.0 and len(server.prompts) == 8
    assert said.err.count("press Enter") == 2                       # too early once: said, and asked again


def test_the_second_load_can_have_its_own_name(fake, capsys, monkeypatch):
    server = fake("lm")
    server.lm_models = [{"id": name, "type": "llm", "state": "loaded"} for name in ("nerva-spec", "nerva-plain")]
    monkeypatch.setattr(sys, "stdin", _Keyboard())
    code = bench.main(["--model", "nerva-spec", "--url", server.url, "--compare", "nerva-plain"])
    said = capsys.readouterr()
    assert code == 0, said.err
    assert [body["model"] for body in server.bodies] == ["nerva-spec"] * 4 + ["nerva-plain"] * 4
    result = json.loads(said.out)
    assert result["without_draft"]["model"] == "nerva-plain" and "1 other model" in said.err


def test_without_a_second_load_there_is_no_result(fake, capsys, monkeypatch):
    server = fake("openai")
    monkeypatch.setattr(sys, "stdin", _Keyboard())
    code = bench.main(["--model", "qwen3-14b", "--url", server.url, "--compare", "--json-out", "x.json"])
    said = capsys.readouterr()
    assert code == 1 and not said.out and not list(Path.cwd().iterdir())
    assert "--compare-url" in said.err and "Traceback" not in said.err


@pytest.mark.parametrize(("kind", "model", "reported"), [
    ("openai", "qwen3-14b", {"timings": {"draft_n": 90, "draft_n_accepted": 60}}),
    ("lm", "qwen2.5-7b-instruct", {"stats": {"tokens_per_second": 50, "time_to_first_token": 0.2,
                                             "total_draft_tokens_count": 90, "accepted_draft_tokens_count": 60}}),
])
def test_a_second_load_that_still_has_the_draft_model_is_refused(fake, capsys, kind, model, reported):
    drafted, plain = _pair(fake, kind)
    drafted.reply_extra = reported
    code, said, result = _compare(capsys, drafted, plain, model=model)
    assert code == 0 and result["with_draft"]["draft_tokens"] == {"proposed": 270, "accepted": 180}      # of the three counted answers
    assert result["without_draft"]["draft_tokens"] is None
    plain.reply_extra = reported
    plain.prompts.clear()
    code, said, result = _compare(capsys, drafted, plain, model=model)
    assert code == 1 and result is None and len(plain.prompts) == 1
    assert "still uses a draft model" in said.err


def test_a_first_load_that_shows_no_draft_tokens_is_pointed_out(fake, capsys):
    _, said, result = _compare(capsys, *_pair(fake))
    assert result["with_draft"]["draft_tokens"] is None and "did not report any draft tokens" in said.err


def test_llama_server_is_not_taken_for_ollama_when_it_answers_ollamas_list(fake, capsys):
    drafted, plain = _pair(fake)
    drafted.also_lists_tags = plain.also_lists_tags = True
    code, said, result = _compare(capsys, drafted, plain)
    assert code == 0, said.err
    assert result["with_draft"]["server"]["name"] == "llama.cpp"
    assert result["with_draft"]["context_length"] == 16384
    assert result["with_draft"]["gpu"] == {
        "label": "split", "percent": 83, "at_most": True,
        "source": "memory in use on the card against the size of the model file"}


def test_a_gateway_that_can_send_the_prompt_elsewhere_gets_none(fake, capsys):
    drafted, plain = _pair(fake)
    drafted.served[0]["owned_by"] = "openai"
    code, said, result = _compare(capsys, drafted, plain)
    assert code == 1 and result is None and not drafted.prompts and "llama.cpp or vLLM" in said.err


@pytest.mark.parametrize(("change", "why"), [
    ({"choices": []}, "no text"), ({"choices": [{"message": {"content": ""}}]}, "no text"),
    ({"usage": None}, "did not report"), ({"usage": {"completion_tokens": 3}}, "too short"),
    ({"error": {"message": "out of memory"}}, "out of memory"),
])
def test_a_reply_that_cannot_be_compared_gives_no_result(fake, capsys, change, why):
    drafted, plain = _pair(fake)
    plain.reply_extra = change
    code, said, result = _compare(capsys, drafted, plain)
    assert code == 1 and result is None and why in said.err and "Traceback" not in said.err


# Two requests at once

@pytest.mark.parametrize(("slots", "overlap", "ratio"), [(2, True, 1.25), (1, False, 2.0)])
def test_overlap_tells_two_requests_written_together_from_two_that_wait(fake, capsys, slots, overlap, ratio):
    server = fake()
    server.slots = slots                                            # one takes 4 s; two take 5 s together, or 8 s in turn
    code, said, written = _run(capsys, server, "--overlap")
    assert code == 0, said.err
    result = json.loads(said.out)
    assert result["overlap"] is overlap and result["time_ratio"] == ratio
    assert result["one_request_seconds"] == 4.0 and result["two_requests_seconds"] == 4.0 * ratio
    assert [round_["overlap"] for round_ in result["rounds"]] == [overlap] * 3
    assert result["model"] == "qwen2.5:7b" and result["gpu"]["percent"] == 100 and not written
    assert ("OLLAMA_NUM_PARALLEL" in said.err) is not overlap
    assert len(server.prompts) == 1 + 3 * 3
    assert not any("keep_alive" in body for body in server.bodies)  # the owner's OLLAMA_KEEP_ALIVE stays in force


def test_overlap_is_a_question_for_ollama_only(fake, capsys):
    server = fake("lm")
    code, said, _ = _run(capsys, server, "--overlap", model="qwen2.5-7b-instruct")
    assert code == 1 and "Start Ollama and repeat" in said.err and not server.prompts


def test_a_failure_of_one_of_the_two_requests_is_no_result(fake, capsys):
    server = fake()
    server.lines = [{"response": "A"}, {"done": True, "eval_count": 200, "eval_duration": GB}]
    ask, asked = bench.Ollama.ask, []

    def third_fails(self, row):
        asked.append(row)
        if len(asked) == 3:
            server.lines = [{"error": "llama runner process has terminated"}]
        return ask(self, row)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(bench.Ollama, "ask", third_fails)
        code, said, _ = _run(capsys, server, "--overlap")
    assert code == 1 and not said.out and "has terminated" in said.err


@pytest.mark.parametrize("argv", [["--compare", "--overlap"], ["--compare-url", "http://127.0.0.1:1"],
                                  ["--compare", "--runs", "2"]])
def test_options_that_do_not_go_together_are_refused(argv, capsys):
    with pytest.raises(SystemExit) as stopped:
        bench.main(["--model", "m", *argv])
    assert stopped.value.code == 2 and capsys.readouterr().err


def test_a_comparison_names_neither_a_folder_nor_the_address_and_is_also_written_when_asked(fake, capsys, tmp_path):
    drafted, plain = _pair(fake)
    drafted.served[0]["id"] = plain.served[0]["id"] = "/home/some one/qwen.gguf"
    code, said, result = _compare(capsys, drafted, plain, "--json-out", "mine.json", model="/home/some one/qwen.gguf")
    assert code == 0, said.err
    assert json.loads((tmp_path / "mine.json").read_text(encoding="utf-8")) == result
    assert result["with_draft"]["model"] == "qwen.gguf"
    for private in ("some one", drafted.url, plain.url):
        assert private not in said.out + said.err


@pytest.mark.parametrize(("section", "kind", "expected"), [("H13.3", "openai", "speed_ratio"), ("H22.4", "ollama", "time_ratio")])
def test_the_command_of_the_runbook_gives_the_answer(fake, capsys, monkeypatch, section, kind, expected):
    page = (REPO / "docs/GPU_RUNBOOK.md").read_text(encoding="utf-8").split(f"## {section} ", 1)[1].split("\n## ", 1)[0]
    (command,) = [line.strip() for line in page.splitlines() if "bench_local_model.py --" in line]
    names = dict(re.findall(r'^ *\$(\w+) = "([^"]+)"', page, re.M))
    server = fake(kind)
    server.slots = 2 if kind == "ollama" else None
    server.installed[0]["name"] = server.served[0]["id"] = names["model"]
    argv = [server.url if part == "$server" else names[part[1:]] if part[0] == "$" else part for part in shlex.split(command.replace("\\", "/"))]
    assert argv[:2] == ["./.venv/Scripts/python.exe", "scripts/bench_local_model.py"]
    monkeypatch.setattr(bench, "DEFAULT_URLS", (server.url,))
    monkeypatch.setattr(sys, "stdin", io.StringIO("\n"))
    assert bench.main(argv[2:]) == 0
    assert json.loads(capsys.readouterr().out)[expected]


def test_the_command_runs_from_any_folder_with_nothing_but_python(tmp_path):
    """The exact command of the guide, as its own process, without any installed package."""
    server = Fake()
    server.read_clock.set()
    server.read_clock.clear = lambda: None                          # this process has its own clock
    env = {key: value for key, value in os.environ.items() if key in ("SYSTEMROOT", "TEMP", "TMP", "HOME", "USERPROFILE")}
    programs = tmp_path / "programs"
    programs.mkdir()
    smi, card = programs / "nvidia-smi", "Test card"
    if os.name == "posix":                                          # the driver's program, as the script starts it
        card = "NVIDIA GeForce RTX 3060 Ti"
        smi.write_text(f'#!/bin/sh\ncase "$1" in *name,memory.total,memory.used,driver_version) echo "{RTX_3060_TI.strip()}";; esac\n',
                       encoding="utf-8")
        smi.chmod(0o755)
    try:
        done = subprocess.run(
            [sys.executable, "-S", str(SCRIPT), "--model", "qwen2.5:7b", "--url", server.url, "--runs", "3",
             "--card", "Test card", "--vram-gb", "8"],
            cwd=tmp_path, env={**env, "PATH": str(programs)}, capture_output=True, text=True, encoding="utf-8", timeout=25)
    finally:
        with contextlib.suppress(OSError):
            server.close()
    assert done.returncode == 0, done.stderr
    record = json.loads(next(tmp_path.glob("*.json")).read_text(encoding="utf-8"))
    assert record["tokens_per_second"]["p50"] == 50.0 and record["table_row"] in done.stdout
    assert record["table_row"].startswith(f"| **8 GB** ({card}, driver ")
    assert str(tmp_path) not in done.stdout + json.dumps(record)
