"""Small defects that reviews of other work had found on 2026-12-24, each with the case that shows it."""
from __future__ import annotations

import asyncio
import json
import math
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from agents import web
from tests.test_chat_reply_language_routing import chat_hub  # noqa: F401

REPO = Path(__file__).resolve().parents[1]


# ── the health check asks the model servers the hub uses ─────────────────────


@pytest.mark.parametrize("ollama, asked, restart", [
    ("http://localhost:11434", ("localhost", 11434), True), ("http://127.0.0.1:11500", ("127.0.0.1", 11500), False),
    ("http://192.168.1.9:11434", ("192.168.1.9", 11434), False), ("https://models.example.com", ("models.example.com", 443), False),
])
def test_the_health_check_asks_where_the_model_server_is_and_restarts_only_the_one_here(monkeypatch, ollama, asked, restart):
    from agents.core.autonomy.observer import ServiceProbe, default_probes

    monkeypatch.setattr("agents.core.llm.local_model_inventory.hub_server_urls", lambda: {"lm-studio": "http://localhost:1234", "ollama": ollama})
    # An Ollama that is not installed here is not reported as down; this test is about where it is asked.
    monkeypatch.setattr("agents.core.autonomy.observer.shutil.which", lambda name: f"/usr/bin/{name}")
    (probe,) = [probe for probe in default_probes() if isinstance(probe, ServiceProbe)]
    seen = []
    probe._is_listening = lambda host, port: seen.append((host, port)) and False
    signals = {signal.key: signal for signal in probe()}
    assert asked in seen and ("localhost", 1234) in seen
    down = signals["service.ollama"]
    assert f"{asked[0]}:{asked[1]}" in down.detail and bool(down.remediation) is restart


def test_the_health_check_goes_on_when_the_address_cannot_be_read(monkeypatch):
    from agents.core.autonomy.observer import ServiceProbe, ServiceSpec

    def broken():
        raise RuntimeError("no settings")

    probe = ServiceProbe([ServiceSpec("ollama", 11434, where=broken)], checker=lambda host, port: (host, port) == ("127.0.0.1", 11434))
    (signal,) = probe()
    assert signal.healthy


# ── what the host's microphone recorded ──────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True])
async def test_a_recording_of_the_hosts_microphone_is_gone_once_it_was_heard(tmp_path, monkeypatch, fails):
    from agents.core.voice import pipeline

    monkeypatch.setattr(pipeline, "TEMP_DIR", tmp_path)
    left, taken, other = tmp_path / "input_1.wav", tmp_path / "input_2.wav", tmp_path / "response.wav"
    for path in (left, taken, other):
        path.write_bytes(b"RIFF")

    async def transcribe(path):
        assert Path(path).is_file()
        if fails:
            raise RuntimeError("no model")
        return "[silence]"

    async def nothing():
        pass

    voice = pipeline.VoicePipeline.__new__(pipeline.VoicePipeline)
    voice.detector = SimpleNamespace(running=True, start=nothing)
    voice.stt, voice.on_transcription = SimpleNamespace(transcribe_async=transcribe), None
    voice._record_audio = lambda: asyncio.sleep(0, str(taken))
    if fails:
        with pytest.raises(RuntimeError):
            await voice._capture_and_process("nerva")
    else:
        await voice._capture_and_process("nerva")
    assert not taken.exists() and left.exists()
    await voice.start()
    assert not left.exists() and other.exists()


# ── the market pages ─────────────────────────────────────────────────────────


@pytest.fixture
def market(tmp_path, monkeypatch):
    from agents.core.market import watchlist_store

    monkeypatch.setattr(web, "ADMIN_TOKEN", "")
    monkeypatch.setattr(watchlist_store, "_DEFAULT_FILE", tmp_path / "watchlist.json")
    return TestClient(web.app, raise_server_exceptions=False)


def _post(client, path, text: str):
    return client.post(path, content=text, headers={"content-type": "application/json"})


@pytest.mark.parametrize("low", ["NaN", "Infinity", "-1e400", "1e300"])
def test_a_limit_that_is_no_usable_number_is_refused_and_the_list_still_reads(market, low):
    refused = _post(market, "/api/market/watchlist/saved", f'{{"symbol": "AAPL", "low": {low}}}')
    assert refused.status_code == 422
    assert _post(market, "/api/market/watchlist/saved", '{"symbol": "AAPL", "low": 100}').status_code == 200
    assert market.get("/api/market/watchlist/saved").json()["watches"][0]["low"] == 100


def test_a_list_that_an_earlier_version_broke_reads_again(market, tmp_path):
    (tmp_path / "watchlist.json").write_text('[{"symbol": "AAPL", "low": NaN, "high": 5.0}, {"symbol": "MSFT", "low": 1.0, "high": Infinity}]', encoding="utf-8")
    rows = market.get("/api/market/watchlist/saved")
    assert rows.status_code == 200
    assert [(row["symbol"], row["low"], row["high"]) for row in rows.json()["watches"]] == [("AAPL", None, 5.0), ("MSFT", 1.0, None)]


def test_positions_that_no_sum_could_hold_are_not_valued_and_large_ones_add_up(market):
    huge = '{"positions": [{"symbol": "A", "qty": 1e300, "price": 1e300}, {"symbol": "B", "qty": 2, "price": 3}]}'
    answer = _post(market, "/api/market/brief", huge)
    assert answer.status_code == 200 and (answer.json()["snapshot"]["net_worth"], answer.json()["snapshot"]["count"]) == (6, 1)
    many = json.dumps({"positions": [{"symbol": f"S{n}", "qty": 1e100, "price": 1e100} for n in range(1000)]})
    answer = _post(market, "/api/market/brief", many)
    assert answer.status_code == 200 and math.isfinite(answer.json()["snapshot"]["net_worth"])


def test_the_time_of_the_quotes_is_that_of_the_oldest():
    from agents.core.plugins.stock_quotes import _parse_stooq_csv

    rows = "Symbol,Date,Time,Close\nAAPL.US,2026-12-24,22:00:09,250.1\nVUAA.UK,2026-12-23,17:35:00,101.2\nX.US,N/D,N/D,N/D\n"
    quotes, as_of = _parse_stooq_csv(rows)
    assert len(quotes) == 2 and as_of == "2026-12-23 17:35:00"


# ── text of a feed on the map page ───────────────────────────────────────────


def test_the_map_page_writes_nothing_of_its_feed_unescaped():
    page = (REPO / "agents" / "web" / "system_map.html").read_text(encoding="utf-8")
    painted = page[page.index("function paint(feed){"):page.index('document.getElementById("cards").innerHTML')]
    written = re.findall(r"\$\{([^`]*?)\}(?=[^`]*`)", painted.replace("\n", " "))
    assert written and all(part.startswith(("esc(", "rows", "info.evidence?")) for part in written), written


# ── a reply without the notes for the hub ────────────────────────────────────


@pytest.mark.parametrize("reply, shown", [
    ("Here is the plan.\n\n[learn: plan a trip | look, book | plan_trip]", "Here is the plan."),
    ("Done. [learn: sort [a] list | read [x], sort | sort_list] [handoff: friday]", "Done."),
    ("See [learn: this] in the middle, and [a link]", "See [learn: this] in the middle, and [a link]"),
    ("The list is [1, 2]", "The list is [1, 2]"), ("[learn: only a note]", ""), ("open [learn: never closed", "open [learn: never closed"),
])
def test_a_note_for_the_hub_at_the_end_is_no_part_of_the_answer(reply, shown):
    from agents.core.plan_commands import without_end_notes

    assert without_end_notes(reply) == shown


# ── names in a diff ──────────────────────────────────────────────────────────


@pytest.mark.parametrize("line, names", [
    ('diff --git "a/we\\"ird.py" "b/we\\"ird.py"', ('we"ird.py', 'we"ird.py')),
    ('diff --git "a/\\303\\256n rom\\303\\242n\\304\\203.py" "b/\\303\\256n rom\\303\\242n\\304\\203.py"', ("în română.py", "în română.py")),
    ('diff --git a/plain.py "b/tab\\there.py"', ("plain.py", "tab\there.py")), ('diff --git "a/back\\\\slash" b/plain', ("back\\slash", "plain")),
    ("diff --git a/two words.py b/two words.py", ("two words.py", "two words.py")), ("diff --git a/old.py b/new.py", ("old.py", "new.py")),
])
def test_a_changed_file_has_its_name_whatever_git_quotes(line, names):
    from agents.core.routers.code_review import parse_unified_diff

    (file,) = parse_unified_diff(f"{line}\n@@ -1 +1 @@\n-a\n+b\n")["files"]
    assert (file["old_path"], file["path"]) == names and file["additions"] == file["deletions"] == 1


# ── a feed that nests its entries ────────────────────────────────────────────


def test_a_feed_with_entries_inside_entries_is_read_in_a_moment():
    from agents.core.digest import feed_entries

    deep = "<item><title>t</title><description>d" * 400 + "</description></item>" * 400
    wide = "".join(f"<item><title>story {n}</title></item>" for n in range(3))
    started = time.process_time()
    entries = feed_entries(f"<rss><channel>{wide}{deep}</channel></rss>")
    assert time.process_time() - started < 2 and [entry["title"] for entry in entries] == ["story 0", "story 1", "story 2", "t"]


# ── who rewrites a note ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_a_note_is_not_given_to_an_agent_that_keeps_failing(monkeypatch):
    from agents.core.routers import notes

    async def classify(_prompt, _agents):
        return SimpleNamespace(target_agents=["friday", "steve"], context={})

    monkeypatch.setattr(notes.agent_overrides, "is_on", lambda *_a: True)
    orch = SimpleNamespace(router=SimpleNamespace(classify_deterministic=classify), agents={"friday": 1, "steve": 1},
                           _route_candidates=lambda intent: [agent for agent in intent.target_agents if agent != "friday"])
    assert await notes._single_writer(orch, "x") == "steve"


# ── where a failure sends the owner ──────────────────────────────────────────


def test_a_failure_of_the_owners_own_endpoint_points_to_the_page_that_has_it():
    from agents.core import agent_readiness as ready
    from agents.core.llm.base import ENDPOINT_FAILURE_PREFIX

    assert ready._failure(f"{ENDPOINT_FAILURE_PREFIX}401]", "jarvis")[2] == "custom-endpoints"
    assert ready._failure("[Claude API error: 401]", "jarvis")[2] == "auth-profiles"
    spent = SimpleNamespace(auth_pool=SimpleNamespace(status=lambda: {"exhausted": True, "profiles": [{"reason": "rejected"}]}))
    router = SimpleNamespace(_claude_backend=None, _gemini_backend=None, _compatible_provider_id="my-own-server")
    assert ready._cloud_key(router, spent)["fix"]["path"] == "/v2/console/custom-endpoints"
    router._compatible_provider_id = "openrouter"
    assert ready._cloud_key(router, spent)["fix"]["path"] == "/v2/console/auth-profiles"


# ── a reply that is read in a terminal ───────────────────────────────────────


@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
def test_the_model_is_told_when_its_reply_is_read_in_a_terminal(chat_hub, monkeypatch, path):  # noqa: F811
    """The terminal's own client says so; what the model is told changes, and nothing the turn may do."""
    from agents.cli.client import HubClient
    from agents.core import session_runtime
    from agents.core.operating_guidance import build_operating_guidance

    client = HubClient("http://127.0.0.1:1")
    assert "X-Nerva-Terminal" not in client._headers()
    client.shows_text = True
    told = []

    def listened(real):
        def seen(*args, **more):
            told.append(session_runtime.in_terminal())
            return real(*args, **more)
        return seen

    for name in ("handle_input", "handle_input_stream"):
        monkeypatch.setattr(web.orch, name, listened(getattr(web.orch, name)), raising=False)
    http = TestClient(web.app)
    for headers in (client._headers(), {}):
        answer = http.post(path, json={"message": "hello"}, headers=headers)
        assert answer.status_code == 200 and "synthetic answer" in answer.text, answer.text
    assert told == [True, False] and not session_runtime.in_terminal()
    assert "plain terminal" in build_operating_guidance(model="m", surface="cli")
    assert "plain terminal" not in build_operating_guidance(model="m", surface="web")


def test_the_token_vocabulary_is_not_fetched_before_the_way_out_is_known(tmp_path):
    """Importing the hub's modules reads no declaration of a proxy and asks the network for nothing."""
    code = ("import agents.core.outbound as o; o.download = lambda *a, **k: print('FETCHED'); "
            "import agents.core.orchestrator; from agents.core.llm import tokenizer; print(tokenizer._ENCODING is tokenizer._UNREAD)")
    done = subprocess.run([sys.executable, "-c", code], cwd=REPO, capture_output=True, text=True, timeout=120,
                          env={**os.environ, "JARVIS_HOME": str(tmp_path / "data"), "TMPDIR": str(tmp_path)})
    assert done.stdout.split() == ["True"], done.stderr[-2000:]
