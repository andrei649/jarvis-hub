"""0.66 SaaS Connector Breadth — white-collar suite request builders.

Pure builders (Linear/Asana/Trello/Todoist/ClickUp/Sheets/M365): validated catalog, host
allowlist, secrets only at execute-time ({{secret:...}} handles in drafts), no network.
"""
import sys
from pathlib import Path

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from core import writeback_connectors as wc  # noqa: E402, I001


def test_catalog_covers_the_white_collar_suite():
    targets = {c["target"] for c in wc.catalog()}
    assert {"linear", "asana", "trello", "todoist", "clickup", "gsheets", "m365"} <= targets


def test_draft_carries_secret_handle_never_a_token():
    d = wc.draft_task_payload("linear", "create_issue",
                              {"team_id": "T1", "title": "Fix bug"})
    assert d["ok"] is True and d["kind"] == "connector.linear.create_issue"
    assert d["credential_ref"] == "{{secret:linear_token}}"     # handle, not a credential


def test_unknown_action_and_missing_fields_are_refused_with_reason():
    bad = wc.draft_task_payload("linear", "delete_everything", {})
    assert bad["ok"] is False and "unknown connector action" in bad["reason"]
    missing = wc.draft_task_payload("asana", "create_task", {"project_id": "P"})
    assert missing["ok"] is False and "name" in missing["reason"]


@pytest.mark.parametrize("target,action,fields,host", [
    ("linear", "create_issue", {"team_id": "T", "title": "t"}, "api.linear.app"),
    ("asana", "create_task", {"project_id": "P", "name": "n"}, "app.asana.com"),
    ("trello", "create_card", {"list_id": "L", "name": "n"}, "api.trello.com"),
    ("todoist", "create_task", {"content": "c"}, "api.todoist.com"),
    ("clickup", "create_task", {"list_id": "L", "name": "n"}, "api.clickup.com"),
    ("gsheets", "append_row", {"spreadsheet_id": "S", "range": "A1", "values": ["x"]},
     "sheets.googleapis.com"),
    ("m365", "create_draft", {"subject": "s", "body": "b", "to": "a@b.c"},
     "graph.microsoft.com"),
])
def test_every_builder_targets_its_allowlisted_host(target, action, fields, host):
    req = wc.build_connector_request(target, action, fields, {"token": "tok", "api_key": "k"})
    assert host in req["url"]
    assert req["method"] == "POST"
    assert "json" in req


def test_linear_builds_graphql_mutation_with_variables():
    req = wc.build_connector_request("linear", "create_issue",
                                     {"team_id": "T9", "title": "Ship it",
                                      "description": "detail"}, {"token": "lin_x"})
    assert "issueCreate" in req["json"]["query"]
    assert req["json"]["variables"]["input"] == {"teamId": "T9", "title": "Ship it",
                                                 "description": "detail"}
    assert req["headers"]["Authorization"] == "lin_x"


def test_trello_auth_uses_structured_params_not_a_loggable_url():
    req = wc.build_connector_request("trello", "create_card",
                                     {"list_id": "L1", "name": "card"},
                                     {"token": "tt", "api_key": "kk"})
    assert req["url"] == "https://api.trello.com/1/cards"
    assert req["params"] == {"idList": "L1", "key": "kk", "token": "tt"}
    assert "?" not in req["url"]


def test_sheets_appends_a_single_sanitized_row():
    req = wc.build_connector_request("gsheets", "append_row",
                                     {"spreadsheet_id": "S1", "range": "Sheet1!A1",
                                      "values": ["a", 2, None]}, {"token": "g"})
    assert req["json"] == {"values": [["a", "2", ""]]}
    assert ":append?valueInputOption=RAW" in req["url"]


def test_m365_draft_builds_recipients_from_str_or_list():
    one = wc.build_connector_request("m365", "create_draft",
                                     {"subject": "s", "body": "b", "to": "x@y.z"},
                                     {"token": "m"})
    assert one["json"]["toRecipients"] == [{"emailAddress": {"address": "x@y.z"}}]
    many = wc.build_connector_request("m365", "create_draft",
                                      {"subject": "s", "body": "b",
                                       "to": ["a@b.c", "d@e.f"]}, {"token": "m"})
    assert len(many["json"]["toRecipients"]) == 2


def test_builder_refuses_invalid_draft():
    with pytest.raises(ValueError):
        wc.build_connector_request("linear", "create_issue", {"title": "no team"}, {})


def test_raw_secret_override_is_refused():
    d = wc.draft_task_payload(
        "linear",
        "create_issue",
        {"team_id": "T1", "title": "Fix bug"},
        secret_handle="sk-live-raw",
    )
    assert d == {"ok": False, "reason": "invalid credential reference"}


def test_draft_descriptor_is_explicitly_ask_tier_but_not_enqueued():
    d = wc.draft_task_payload(
        "linear", "create_issue", {"team_id": "T1", "title": "Fix bug"}
    )
    assert d["risk_tier"] == 2
    assert d["autonomy_level"] == "ask"
    assert d["requires_approval"] is True
    assert d["queued"] is False


def test_required_text_fields_reject_false_and_zero():
    false_title = wc.validate_draft(
        "linear", "create_issue", {"team_id": "T", "title": False}
    )
    zero_title = wc.validate_draft(
        "linear", "create_issue", {"team_id": "T", "title": 0}
    )
    empty_values = wc.validate_draft(
        "gsheets",
        "append_row",
        {"spreadsheet_id": "S", "range": "A1", "values": []},
    )
    assert false_title["ok"] is False
    assert zero_title["ok"] is False
    assert empty_values["ok"] is False


def test_draft_fields_are_bounded_before_entering_approval_queue():
    d = wc.draft_task_payload(
        "linear",
        "create_issue",
        {"team_id": "T", "title": "x" * 5000, "description": "d" * 50000},
    )
    assert len(d["fields"]["title"]) == wc._STR_CAP
    assert len(d["fields"]["description"]) == wc._LONG_CAP


class _StopsAfterHundred(list):
    def __iter__(self):
        yield from range(100)
        raise AssertionError("connector copied past its field bound")


def test_draft_sanitization_consumes_only_bounded_row_values():
    values = _StopsAfterHundred(range(101))
    d = wc.draft_task_payload(
        "gsheets",
        "append_row",
        {"spreadsheet_id": "S", "range": "A1", "values": values},
    )
    assert len(d["fields"]["values"]) == 100


def test_trello_descriptor_names_both_execute_time_credentials():
    d = wc.draft_task_payload(
        "trello", "create_card", {"list_id": "L", "name": "card"}
    )
    assert d["credential_refs"] == {
        "token": "{{secret:trello_token}}",
        "api_key": "{{secret:trello_api_key}}",
    }


@pytest.mark.asyncio
async def test_two_connector_accounts_and_delayed_client_return_routing():
    from types import SimpleNamespace

    from core.security.secret_broker import SecretBroker
    from core.writeback import WriteBackBroker

    secrets = SecretBroker()
    secrets.put("linear_work_token", "lin_work_secret_1")
    secrets.put("linear_personal_token", "lin_personal_secret_2")
    enqueued: dict[int, dict] = {}
    calls: list[dict] = []

    def enqueue(agent, kind, title, *, payload, risk_tier, autonomy_level, origin):
        tid = len(enqueued) + 1
        enqueued[tid] = {"id": tid, "kind": kind, "payload": payload, "status": "proposed"}
        return tid

    class RecordingClient:
        async def write(self, target: str, action: str, fields: dict, credentials: dict) -> dict:
            calls.append({"target": target, "action": action, "fields": dict(fields), "token": credentials.get("token")})
            return {"ok": True, "id": f"issue-{len(calls)}"}

    broker = WriteBackBroker(enqueue=enqueue, secret_broker=secrets, client=RecordingClient())

    # Invalid account identifier is refused fail-closed before enqueueing.
    bad = broker.request(
        "linear", "create_issue", {"team_id": "T1", "title": "Bad"},
        account_id="../leak", return_to={"client_id": "web-a", "session_id": "chat-1"},
    )
    assert bad["ok"] is False and bad["reason"] == "invalid_account_id"

    # Offer two synthetic accounts from Client A; cancel first choice ("work") and approve only second ("personal").
    first = broker.request(
        "linear", "create_issue", {"team_id": "T1", "title": "First choice"},
        account_id="work", return_to={"client_id": "web-a", "session_id": "chat-1"},
    )
    second = broker.request(
        "linear", "create_issue", {"team_id": "T1", "title": "Second choice"},
        account_id="personal", return_to={"client_id": "web-a", "session_id": "chat-1"},
    )
    assert first["ok"] is True and second["ok"] is True
    assert enqueued[first["task_id"]]["payload"]["credential_ref"] == "{{secret:linear_work_token}}"
    assert enqueued[second["task_id"]]["payload"]["credential_ref"] == "{{secret:linear_personal_token}}"
    assert "lin_work_secret_1" not in str(enqueued) and "lin_personal_secret_2" not in str(enqueued)

    # Cancel first choice -> never executed; execute approved second choice -> uses personal account & returns to web-a/chat-1.
    enqueued[first["task_id"]]["status"] = "rejected"
    task2 = enqueued[second["task_id"]]
    out_a = await broker.execute(SimpleNamespace(kind=task2["kind"], payload=task2["payload"]))
    assert out_a["status"] == "ok"
    assert out_a["account_id"] == "personal"
    assert out_a["return_to"] == {"client_id": "web-a", "session_id": "chat-1"}
    assert len(calls) == 1 and calls[0]["token"] == "lin_personal_secret_2"
    assert calls[0]["fields"]["title"] == "Second choice"

    # Repeat from Client B on "work" account -> delayed result routes exclusively to web-b/chat-2.
    third = broker.request(
        "linear", "create_issue", {"team_id": "T2", "title": "From client B"},
        account_id="work", return_to={"client_id": "web-b", "session_id": "chat-2"},
    )
    task3 = enqueued[third["task_id"]]
    out_b = await broker.execute(SimpleNamespace(kind=task3["kind"], payload=task3["payload"]))
    assert out_b["status"] == "ok"
    assert out_b["account_id"] == "work"
    assert out_b["return_to"] == {"client_id": "web-b", "session_id": "chat-2"}
    assert len(calls) == 2 and calls[1]["token"] == "lin_work_secret_1"


