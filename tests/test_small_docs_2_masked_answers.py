"""A long answer is masked beside the hub's other work, and more known keys are found (small-docs-2).

The real decision inbox over the approval queue on disk (the rig of
``test_h491_child_waits_for_the_owner``)."""

from __future__ import annotations

import asyncio
import json
import threading
import time

import pytest

from agents.core.security import log_redaction
from agents.core.security.store_scrub import scrub_stored_text
from agents.core.web_helpers import shown_json
from tests.test_h491_child_waits_for_the_owner import _http, boot  # noqa: F401 — a fixture

#: Made of parts, so that no scanner takes this file for one that holds a key.
RUN = "aB3dE6gH9jK2mN5pQ8sT" + "1vW4yZ7bC0fG3iJ6kL9n"
KEYS = {"gitlab_token": "glpat-" + RUN[:20], "huggingface_token": "hf_" + RUN[:34],
        "npm_token": "npm_" + RUN[:36], "nvidia_key": "nvapi-" + RUN}


@pytest.mark.parametrize("path", ["/autonomy/tasks", "/autonomy/approvals", "/autonomy/status"])
async def test_the_hub_answers_others_while_a_long_list_is_masked(boot, monkeypatch, path):  # noqa: F811
    hub = boot()
    for n in range(20):
        hub.queue.enqueue("jarvis", "note", f"Note {n}", {"text": f"{'plain words ' * 40}{KEYS['npm_token']}"})
    scrub, seen, beats = log_redaction.scrub_record, [], []

    def slow(record):
        seen.append(threading.get_ident())
        time.sleep(0.2)
        return scrub(record)

    async def beat():
        while True:
            beats.append(time.monotonic())
            await asyncio.sleep(0.005)

    monkeypatch.setattr(log_redaction, "scrub_record", slow)
    beating = asyncio.create_task(beat())
    try:
        answer = await _http(hub, monkeypatch, "GET", path)
    finally:
        beating.cancel()
    assert answer.status_code == 200 and int(answer.headers["content-length"]) == len(answer.content)
    assert KEYS["npm_token"] not in answer.text and answer.text.count("[REDACTED:npm_token]") >= 20
    assert "no-store" in answer.headers["cache-control"] and answer.json()
    assert seen and threading.get_ident() not in seen, "masked on the event loop"
    assert max(b - a for a, b in zip(beats, beats[1:], strict=False)) < 0.15


def test_whoever_reads_the_answer_before_it_is_sent_gets_the_masked_one():
    record = {"rows": [{"text": f"{'x ' * 200}{KEYS['gitlab_token']}"} for _ in range(20)]}
    answer = shown_json(record, 201)
    record["rows"].clear()                                  # what the route made is what is sent
    assert "content-length" not in answer.headers or int(answer.headers["content-length"]) == len(answer.body)
    body = json.loads(answer.body)
    assert len(body["rows"]) == 20 and KEYS["gitlab_token"].encode() not in answer.body
    assert int(answer.headers["content-length"]) == len(answer.body) and answer.status_code == 201


@pytest.mark.parametrize("kind", KEYS)
def test_a_known_key_that_stands_alone_is_found_in_a_sentence_and_inside_json(kind):
    key = KEYS[kind]
    assert scrub_stored_text(f"use {key} here") == f"use [REDACTED:{kind}] here"
    nested = json.dumps({"log": json.dumps({"line": f"ran\n{key}"})})
    assert key not in scrub_stored_text(nested) and json.loads(json.loads(scrub_stored_text(nested))["log"])


@pytest.mark.parametrize("before,word,after", [
    ("DefaultEndpointsProtocol=https;AccountName=a;AccountKey=", "zebra4471", ""),
    ("parola wifi: ", "zebra4471", ""), ("Parola de la router: ", "zebra4471", ""),
    ("echo ", "zebrastripe", " | sudo -S apt update"), ("printf '%s\\n' '", "zebra stripe", "' | sudo -kS ls"),
    ("echo ", "zebrastripe", " | sudo -u root -S ls"), ("echo ", "zebrastripe", " | sudo --stdin ls")])
def test_a_value_whose_place_says_what_it_is_is_masked(before, word, after):
    shown = scrub_stored_text(before + word + after)
    assert word not in shown and shown.startswith(before) and shown.endswith(after)


@pytest.mark.parametrize("text", [
    "hf_hub_download_the_whole_repository_now", "npm_config_registry_of_the_whole_company_here",
    "parola wifi: vezi eticheta", "echo $PW | sudo -S ls", "echo done | sudo tee /etc/x", "account key: the name"])
def test_what_only_looks_like_one_stays(text):
    assert scrub_stored_text(text) == text
