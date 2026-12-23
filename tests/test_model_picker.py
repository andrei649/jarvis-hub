"""One owner menu, with a single reviewed write to the serving hub."""

import io
import json

import pytest

from agents.cli import nerva
from agents.cli.client import HubError
from agents.model_details import clean_details

SIGNED = "/api/admin/llm/provider-selection"
CUSTOM = "/api/admin/llm/custom-endpoints"


class Hub:
    base_url = "http://localhost:8765"

    def __init__(self):
        self.writes = []
        self.failure = None
        self.runtime = {"profile": "work", "scope": "named", "startup_revision": "a"}
        self.data = {
            "/api/status/runtime": self.runtime,
            "/api/models/local": {
                "models": [
                    {"id": "same", "provider": "ollama", "active": True},
                    {"id": "missing", "provider": "lm-studio", "available": False},
                ]
            },
            CUSTOM: {
                "choice_epoch": 7,
                "endpoints": [
                    {
                        "key": "lab",
                        "identity": "custom:lab",
                        "host": "lab.example:444",
                        "model": "same",
                        "data_policy": "unknown",
                        "destination_class": "public",
                        "revision": 4,
                        "auth_type": "bearer",
                        "credential_configured": True,
                        "secret": "never-display",
                    },
                ],
            },
            SIGNED + "?choices=true": {
                "revision": 6,
                "choices": [
                    {
                        "provider": "vendor",
                        "model": "same",
                        "package_hash": "a" * 64,
                        "host": "vendor.example",
                        "data_policy": "no-training",
                        "active": False,
                    },
                ],
            },
        }

    def get(self, path):
        if path not in self.data:
            raise HubError(404, "not found")   # a hub older than this route
        return self.data[path]

    def request(self, method, path, body):
        self.writes.append((method, path, body))
        if self.failure:
            raise self.failure
        if path == SIGNED:
            return dict(body, status="selected", revision=7)
        if path.startswith(CUSTOM):
            return {"active": "custom:" + path.split("/")[-2], "revision": 4, "choice_epoch": 8}
        return {"ok": True, "provider": "ollama", "active": "same"}


def run(hub, *args, answers=""):
    out, err = io.StringIO(), io.StringIO()
    ctx = nerva.Context(
        environ={"JARVIS_PROFILE": "work"},
        inp=io.StringIO(answers),
        out=out,
        err=err,
        client_factory=lambda _: hub,
    )
    code = nerva.main(["model", *args], context=ctx)
    return code, out.getvalue(), err.getvalue()


def test_list_distinguishes_same_model_and_keeps_secrets_out():
    hub = Hub()
    hub.base_url = "https://[::1]:444/private-path"
    code, out, err = run(hub, "--json")
    assert code == 0, err
    assert json.loads(out)["hub"] == "https://[::1]:444"
    assert json.loads(out)["scope"] == "named" and "private-path" not in out
    assert [row["kind"] for row in json.loads(out)["choices"]] == ["local", "custom", "signed"]
    assert "never-display" not in out and "missing" not in out and not hub.writes


def test_local_details_are_shown_in_list_review_and_json_without_extra_fields():
    hub = Hub()
    hub.data["/api/models/local"]["models"][0]["details"] = {
        "context_tokens": 4096,
        "max_context_tokens": 32768,
        "size_bytes": 7340032,
        "vram_bytes": 0,
        "parameters": "7B",
        "quantization": "Q4_K_M",
        "vision": False,
        "tool_use": True,
        "private_path": "never-display",
    }
    code, out, err = run(hub, "--json")
    assert code == 0, err
    local = json.loads(out)["choices"][0]
    assert local["details"] == {
        "context_tokens": 4096,
        "max_context_tokens": 32768,
        "size_bytes": 7340032,
        "vram_bytes": 0,
        "parameters": "7B",
        "quantization": "Q4_K_M",
        "vision": False,
        "tool_use": True,
    }
    assert "never-display" not in out
    code, out, err = run(hub, "--pick", answers="1\nno\n")
    assert code == 0, err
    assert "loaded context 4096 tokens" in out and "max context 32768 tokens" in out
    assert "7.00 MiB (7340032 bytes)" in out
    assert "VRAM 0 bytes" in out and "vision no" in out and "tool training yes" in out
    assert json.dumps(local, ensure_ascii=False) in out
    assert "never-display" not in out and not hub.writes


def test_partial_or_invalid_local_details_do_not_invent_values_or_print_controls():
    hub = Hub()
    row = hub.data["/api/models/local"]["models"][0]
    row["details"] = {
        "max_context_tokens": 8192,
        "context_tokens": True,
        "size_bytes": -1,
        "vram_bytes": "0",
        "parameters": "bad\x1b[2J",
        "quantization": "Q8",
        "vision": "false",
        "tool_use": False,
    }
    code, out, err = run(hub, "--json")
    assert code == 0, err
    assert json.loads(out)["choices"][0]["details"] == {
        "max_context_tokens": 8192, "quantization": "Q8", "tool_use": False
    }
    code, out, err = run(hub)
    assert code == 0, err
    assert "max context 8192 tokens" in out and "tool training no" in out
    assert "context True" not in out and "\x1b" not in out
    del row["details"]
    code, out, err = run(hub, "--json")
    assert code == 0, err
    assert "details" not in json.loads(out)["choices"][0]


def test_local_details_bounds_and_short_labels():
    assert clean_details({
        "context_tokens": 0,
        "max_context_tokens": 2**53,
        "size_bytes": 2**53 - 1,
        "vram_bytes": 0,
        "parameters": "https://example.test/7B",
        "quantization": "Q" * 33,
        "vision": 1,
        "tool_use": False,
    }) == {"size_bytes": 2**53 - 1, "vram_bytes": 0, "tool_use": False}
    assert clean_details(None) == {}


@pytest.mark.parametrize("answers", ["", "1\n", "2\nno\n", "3\nyes\n"])
def test_no_selection_or_incomplete_acknowledgement_never_writes(answers):
    hub = Hub()
    run(hub, "--pick", answers=answers)
    assert not hub.writes


def test_local_switch_does_not_change_cloud_preferences():
    hub = Hub()
    code, _, err = run(hub, "--pick", answers="1\nselect\n")
    assert code == 0, err
    assert hub.writes == [
        ("POST", "/api/models/local/switch", {"provider": "ollama", "model": "same"})
    ]


def test_named_endpoint_requires_explicit_destination_and_policy_grant():
    hub = Hub()
    code, out, err = run(hub, "--pick", answers="2\nselect\n")
    assert not hub.writes
    code, out, err = run(hub, "--pick", answers="2\naccept\n")
    assert code == 0, err
    assert "lab.example:444" in out and "unknown" in out and "never-display" not in out
    assert hub.writes == [
        (
            "PUT",
            CUSTOM + "/lab/activate",
            {
                "expected_revision": 4,
                "expected_choice_epoch": 7,
                "acknowledge_unknown_price": True,
                "acknowledge_data_policy": True,
                "grant_destination": True,
            },
        )
    ]


def test_signed_choice_uses_reviewed_hash_and_revision_even_after_clear():
    hub = Hub()
    code, out, err = run(hub, "--pick", answers="3\naccept\n")
    assert code == 0, err
    assert "a" * 64 in out
    assert hub.writes == [
        (
            "PUT",
            SIGNED,
            {
                "provider": "vendor",
                "package_hash": "a" * 64,
                "model": "same",
                "expected_revision": 6,
                "acknowledge_unknown_price": True,
                "acknowledge_data_policy": False,
            },
        )
    ]


def test_stale_selection_is_never_retried_or_reported_as_success():
    hub = Hub()
    hub.failure = HubError(409, "private failure detail")
    code, out, err = run(hub, "--pick", answers="3\naccept\n")
    assert code != 0 and len(hub.writes) == 1
    assert "409" in err and "private failure detail" not in out + err


def test_wrong_profile_and_unsafe_labels_cannot_be_selected():
    hub = Hub()
    hub.runtime["profile"] = "other"
    assert run(hub, "--pick", answers="1\nselect\n")[0] != 0
    assert not hub.writes
    hub.runtime["profile"] = "work"
    hub.data[CUSTOM]["endpoints"][0]["model"] = "misleading\x1b[2J"
    code, out, err = run(hub, "--pick", answers="2\naccept\n")
    assert code != 0 and not hub.writes and "\x1b" not in out + err


def test_older_signed_catalog_and_missing_custom_credentials_leave_local_usable():
    hub = Hub()
    hub.data[SIGNED + "?choices=true"] = {"status": "unselected"}
    hub.data[CUSTOM]["endpoints"][0]["credential_configured"] = False
    code, out, err = run(hub, "--pick", answers="1\nselect\n")
    assert code == 0, err
    assert "signed" in out and "lab.example" not in out
    assert len(hub.writes) == 1


def test_dotted_key_is_an_exact_endpoint_segment():
    hub = Hub()
    hub.data[CUSTOM]["endpoints"][0].update(key="lab.one", identity="custom:lab.one")
    code, _, err = run(hub, "--pick", answers="2\naccept\n")
    assert code == 0, err
    assert hub.writes[0][1] == CUSTOM + "/lab.one/activate"


def test_profile_change_while_reviewing_aborts_before_activation():
    hub = Hub()
    reads = iter([hub.runtime, {**hub.runtime, "profile": "other"}])
    hub.get = lambda path: next(reads) if path == "/api/status/runtime" else hub.data[path]
    code, _, _ = run(hub, "--pick", answers="3\naccept\n")
    assert code != 0 and not hub.writes


def test_mismatched_receipt_is_uncertain_and_never_retried():
    hub = Hub()
    original = hub.request
    hub.request = lambda *args: dict(original(*args), active="other")
    code, _, err = run(hub, "--pick", answers="1\nselect\n")
    assert code != 0 and "unconfirmed" in err and len(hub.writes) == 1
