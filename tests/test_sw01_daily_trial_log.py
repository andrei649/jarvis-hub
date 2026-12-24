"""SW-01 — the owner records a task result with one local command, and only the owner has it.

``nerva trial`` runs through its real entry point; a Nerva row asks one really booted hub.
"""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import threading
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.cli import nerva as cli
from agents.cli.client import HubClient, HubUnavailable
from agents.cli.nerva import EXIT_AUTH, EXIT_OK, EXIT_USAGE, Context, main
from agents.core.paths import data_root
from tests.private_file_permissions import assert_private_file

REPO = Path(__file__).resolve().parent.parent
OWNER = "sw01-owner"
MODEL = "synthetic/hub-model"


def no_hub(environ):
    raise HubUnavailable("http://127.0.0.1:9", "refused")


def nerva(*words, hub=no_hub, environ=None):
    out, err = io.StringIO(), io.StringIO()
    context = Context(environ=dict(os.environ if environ is None else environ), out=out, err=err, inp=io.StringIO(),
                      client_factory=hub)
    return SimpleNamespace(code=main([str(word) for word in words], context=context), out=out.getvalue(),
                           err=err.getvalue())


def row(task="T1", product="other", *more, result="ok", minutes=5, retries=0, interventions=0, lost=0, wrong=0):
    typed = ("--build", "rival-0.1", "--used-profile", "rival-main", "--model", "rival-model") if product == "other" else ()
    return ("trial", "record", "--task", task, "--product", product, "--result", result, "--minutes", minutes,
            "--retries", retries, "--interventions", interventions, "--lost-context", lost, "--wrong-destination", wrong,
            *typed, *more)


@pytest.fixture(scope="module")
def parser():
    return cli.build_parser()                      # the real one, built once: it takes longer than a command


@pytest.fixture(autouse=True)
def folder(parser, monkeypatch):
    monkeypatch.setattr(cli, "build_parser", lambda: parser)
    path = data_root() / "trial"
    shutil.rmtree(path, ignore_errors=True)
    yield path
    shutil.rmtree(path, ignore_errors=True)


class _Wire:
    """The CLI's own HTTP client, dialling the booted application."""

    def __init__(self, client):
        self.client = client

    def __call__(self, request, timeout=None):
        got = self.client.request(request.get_method(), request.full_url.removeprefix("http://127.0.0.1:8080"),
                                  content=request.data, headers=dict(request.header_items()))
        if got.status_code >= 400:
            raise urllib.error.HTTPError(request.full_url, got.status_code, "refused", got.headers, io.BytesIO(got.content))
        body = io.BytesIO(got.content)
        body.headers = got.headers
        return body


@pytest.fixture(scope="module")
def booted():
    from fastapi.testclient import TestClient

    import agents.web as web

    patch = pytest.MonkeyPatch()
    patch.setattr(web, "ADMIN_TOKEN", OWNER)
    with TestClient(web.app) as client:
        yield SimpleNamespace(client=client, web=web)
    patch.undo()


@pytest.fixture
def hub(booted, monkeypatch):
    monkeypatch.setattr(booted.web.orch.llm_router, "_detected_model", MODEL)
    return SimpleNamespace(web=booted.web, dial=lambda environ, token=OWNER: HubClient(
        "http://127.0.0.1:8080", admin_token=token, opener=_Wire(booted.client)))


def test_five_baseline_rows_survive_a_restart_and_none_of_them_is_in_the_support_bundle(folder, hub):
    for task in ("T1", "T2", "T3", "T4", "T5"):
        done = nerva(*row(task, "other", "--input", f"rival-input-{task.lower()}", *(["--interrupted"] if task == "T3" else []),
                          minutes=70000 + int(task[1])))
        assert done.code == EXIT_OK, done.err
        assert f"recorded #{task[1]}" in done.out
    before = json.loads(nerva("trial", "list", "--json").out)
    assert [(at["task"], at["interrupted"]) for at in before] == [
        ("T1", False), ("T2", False), ("T3", True), ("T4", False), ("T5", False)]

    # A new process, as after closing the terminal or restarting the computer.
    fresh = subprocess.run([sys.executable, str(REPO / "scripts" / "nerva.py"), "trial", "list", "--json"],  # nosec B603
                           env={**os.environ, "PYTHONIOENCODING": "utf-8"}, cwd=REPO, capture_output=True, text=True, timeout=60)
    assert fresh.returncode == 0, fresh.stderr
    assert json.loads(fresh.stdout) == before

    assert (folder / "daily.jsonl").exists()
    for words, dial in ((("--logs", "500"), hub.dial), (("--json",), hub.dial), (("--offline", "--json", "--logs", "500"), no_hub)):
        bundle = nerva("support", "bundle", *words, hub=dial)
        assert bundle.code == EXIT_OK, bundle.err
        assert "Nerva " in bundle.out or '"meta"' in bundle.out
        for kept in ("rival-", "7000", "daily.jsonl"):
            assert kept not in bundle.out, kept


def test_a_nerva_row_takes_build_profile_and_model_from_the_running_hub(hub):
    from agents import __version__
    from agents.core.routers.status import _STARTUP_REVISION

    done = nerva(*row("T1", "nerva"), "--json", hub=hub.dial)
    assert done.code == EXIT_OK, done.err
    made = json.loads(done.out)
    assert made["build"] == "+".join(filter(None, (__version__, _STARTUP_REVISION)))
    assert (made["profile"], made["model"], made["typed"]) == ("default", MODEL, [])


def test_a_hub_of_another_profile_is_refused_and_the_way_out_named(hub, monkeypatch, folder):
    # setitem: undoing a setattr on a Starlette State drops the key instead of restoring it.
    monkeypatch.setitem(hub.web.app.state._state, "runtime_profile", ("studio", "named"))
    done = nerva(*row("T1", "nerva"), hub=hub.dial)
    assert done.code == EXIT_USAGE and "nerva -p studio trial record" in done.err
    assert not folder.exists()


def test_a_hub_older_than_the_files_on_disk_is_recorded_as_the_one_that_ran(hub, monkeypatch):
    from agents.core.routers import status

    monkeypatch.setattr(status, "_STARTUP_REVISION", "0" * 12)
    done = nerva(*row("T1", "nerva"), "--json", hub=hub.dial)
    assert json.loads(done.out)["build"].endswith("+" + "0" * 12) and "not the build that is running" in done.err


def test_what_the_hub_cannot_say_is_asked_for_and_marked_as_typed(hub, monkeypatch):
    monkeypatch.setattr(hub.web.orch.llm_router, "_detected_model", None)
    refused = nerva(*row("T1", "nerva"), hub=hub.dial)
    assert refused.code == EXIT_USAGE and "Type --model" in refused.err
    done = nerva(*row("T1", "nerva"), "--model", "small", "--json", hub=hub.dial)
    assert json.loads(done.out)["typed"] == ["model"]


def test_a_typed_model_that_differs_from_the_hubs_is_kept_and_said(hub):
    done = nerva(*row("T1", "nerva"), "--model", "pinned", "--json", hub=hub.dial)
    assert (json.loads(done.out)["model"], json.loads(done.out)["typed"]) == ("pinned", ["model"])
    assert MODEL in done.err


def test_a_run_of_an_earlier_day_says_that_the_hub_answered_for_today(hub):
    late = nerva(*row("T1", "nerva"), "--day", "2026-12-01", "--build", "older", hub=hub.dial)
    assert late.code == EXIT_OK and "as it runs now, not on 2026-12-01: profile, model." in late.err
    assert "as it runs now" not in nerva(*row("T1", "nerva"), hub=hub.dial).err


def test_a_stranger_to_the_hub_records_nothing(hub, folder, monkeypatch):
    from agents.core.routers._deps import user_guard

    hub.web.app.dependency_overrides.pop(user_guard, None)             # tests/conftest.py admits everybody
    monkeypatch.setattr(hub.web, "USER_TOKEN", "sw01-user")
    assert nerva(*row("T1", "nerva"), hub=lambda environ: hub.dial(environ, token="wrong")).code == EXIT_AUTH
    assert not folder.exists()


def test_a_run_that_took_the_hub_down_can_still_be_recorded(folder):
    refused = nerva(*row("T1", "nerva", result="failed"))
    assert refused.code == EXIT_USAGE and "--build, --used-profile and --model" in refused.err and not folder.exists()
    done = nerva(*row("T1", "nerva", result="failed"), "--build", "1", "--used-profile", "default", "--model", "m", "--json")
    assert done.code == EXIT_OK and json.loads(done.out)["typed"] == ["build", "profile", "model"]


def test_the_log_is_the_owners_alone_and_lies_in_the_selected_profile(tmp_path):
    environ = {"JARVIS_HOME": str(tmp_path / "install")}
    studio = tmp_path / "install-profiles" / "studio"
    absent = nerva("-p", "studio", *row(), environ=environ)
    assert absent.code == EXIT_USAGE and "nerva profile create studio" in absent.err and not studio.exists()
    studio.mkdir(parents=True)
    old = os.umask(0)
    try:
        done = nerva("-p", "studio", *row(), environ=environ)
    finally:
        os.umask(old)
    assert done.code == EXIT_OK, done.err
    assert "applies to profile: studio" in done.err
    assert_private_file(studio / "trial" / "daily.jsonl")
    assert not (tmp_path / "install").exists()
    assert "T1" not in nerva("trial", "list", environ=environ).out


@pytest.mark.parametrize(("flag", "value"), [
    ("--input", "Summarise my bank letter"), ("--input", "Zusammenfassung"), ("--input", "é"), ("--model", "a b"),
    ("--build", "x" * 65), ("--model", "sk-ant-api03-" + "A1b2" * 20), ("--task", "T100"), ("--task", "write to Ana"),
    ("--minutes", "-1"), ("--minutes", "nan"), ("--minutes", "1e9"), ("--retries", "1.5"), ("--retries", "\u0663"),
    ("--cost", "3,20"), ("--day", "2999-01-01"), ("--day", "2026-02-30"), ("--day", "20261201"),
    ("--incident", "it told Ana"), ("--result", "maybe"),
])
def test_no_text_key_or_odd_number_gets_into_a_row(folder, flag, value):
    done = nerva(*row(), f"{flag}={value}")
    assert done.code == EXIT_USAGE, done.out
    assert not folder.exists()
    assert "A1b2" not in done.err


@pytest.mark.parametrize("missing", ["--interventions", "--lost-context", "--wrong-destination", "--retries", "--minutes"])
def test_a_count_left_out_is_asked_for_and_never_taken_as_zero(folder, missing):
    words = list(row())
    at = words.index(missing)
    done = nerva(*words[:at], *words[at + 2:])
    assert done.code == EXIT_USAGE and not folder.exists()


def test_the_other_products_build_profile_and_model_must_be_typed(folder):
    words = list(row())
    at = words.index("--model")
    done = nerva(*words[:at], *words[at + 2:])
    assert done.code == EXIT_USAGE and "--used-profile" in done.err and not folder.exists()


def test_two_windows_recording_at_once_lose_no_row():
    codes = []
    threads = [threading.Thread(target=lambda: codes.append(nerva(*row()).code)) for _ in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert codes == [EXIT_OK] * 12
    assert [at["id"] for at in json.loads(nerva("trial", "list", "--json").out)] == list(range(1, 13))


@pytest.mark.parametrize("damage", [b'{"id": 2, "kind": "run"', b"[" * 200_000], ids=["cut off", "nested"])
def test_a_damaged_log_is_neither_half_read_nor_overwritten(folder, damage):
    nerva(*row())
    log = folder / "daily.jsonl"
    log.write_bytes(log.read_bytes() + damage)
    damaged = log.read_bytes()
    for words in (row(), ("trial", "list"), ("trial", "report"), ("trial", "remove", "1")):
        done = nerva(*words)
        assert done.code == EXIT_USAGE and "line 2" in done.err and not done.out, words
    assert log.read_bytes() == damaged


def test_a_withdrawn_row_stops_counting_but_stays_visible():
    nerva(*row("T1"))
    nerva(*row("T2"))
    assert nerva("trial", "remove", "1").code == EXIT_OK
    assert "T1" not in nerva("trial", "list").out
    assert "[withdrawn]" in nerva("trial", "list", "--all").out
    again = nerva("trial", "remove", "1")
    assert again.code == EXIT_USAGE and "withdrawn before" in again.err
    assert nerva("trial", "remove", "3").code == EXIT_USAGE            # the withdrawal itself is no row
