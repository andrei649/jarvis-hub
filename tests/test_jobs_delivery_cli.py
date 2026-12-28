"""Owner delivery commands keep recovery explicit and report uncertain outcomes honestly."""

import io
import json

from agents.cli.client import HubError
from agents.cli.nerva import EXIT_FAILED, EXIT_OK, EXIT_USAGE, Context, main


class Hub:
    def __init__(self):
        self.calls = []
        self.conflict = False
        self.post_status = "unknown"
        self.legacy = False

    def get(self, path):
        self.calls.append(("GET", path, None))
        if path == "/api/jobs/deliveries/7":
            return {"revision": "rev-1", "text": "first\n\x1b[31mred\x1b[0m\nlast"}
        return {"deliveries": [{"id": 7, "job_id": "daily", "run_id": -1 if self.legacy else 12, "target": "owner-chat",
                                "status": "unsent", "attempts": 0, "revision": "rev-1",
                                "can_retry": True, "can_acknowledge": True}], "next_before": 7}

    def post(self, path, body):
        self.calls.append(("POST", path, body))
        if self.conflict:
            raise HubError(409, "stale revision")
        return {"delivery": {"id": 7, "status": self.post_status, "revision": "rev-2"}}


def run(hub, *args):
    out, err = io.StringIO(), io.StringIO()
    code = main(["jobs", "deliveries", *args], context=Context(
        environ={}, out=out, err=err, client_factory=lambda _env: hub))
    return code, out.getvalue(), err.getvalue()


def test_list_filters_and_cursor_and_json():
    hub = Hub()
    code, out, _ = run(hub, "list", "--job-id", "daily", "--before", "9", "--limit", "20")
    assert code == EXIT_OK
    assert hub.calls[-1] == ("GET", "/api/jobs/deliveries?limit=20&open_only=true&before=9&job_id=daily", None)
    assert "run #12" in out and "revision rev-1" in out and "--before 7" in out
    code, out, _ = run(hub, "list", "--all", "--json")
    assert code == EXIT_OK and json.loads(out)["deliveries"][0]["id"] == 7
    assert "open_only=false" in hub.calls[-1][1]
    assert run(hub, "list", "--limit", "0")[0] == EXIT_USAGE
    hub.legacy = True
    code, out, _ = run(hub, "list")
    assert code == EXIT_OK and "legacy hold" in out and "run #-1" not in out


def test_retry_requires_revision_and_does_not_claim_arrival():
    hub = Hub()
    assert run(hub, "retry", "7")[0] == EXIT_USAGE
    assert run(hub, "retry", "0", "--revision", "rev-1")[0] == EXIT_USAGE
    code, out, _ = run(hub, "retry", "7", "--revision", "rev-1")
    assert code == EXIT_FAILED and "unknown" in out and "before assuming arrival" in out
    assert hub.calls == [("POST", "/api/jobs/deliveries/7", {"action": "retry", "revision": "rev-1"})]
    code, out, _ = run(hub, "acknowledge", "7", "--revision", "rev-2", "--json")
    assert code == EXIT_FAILED and json.loads(out)["delivery"]["status"] == "unknown"
    assert hub.calls[-1][2] == {"action": "acknowledge", "revision": "rev-2"}
    hub.post_status = "sent"
    assert run(hub, "retry", "7", "--revision", "rev-2", "--json")[0] == EXIT_OK
    hub.post_status = "acknowledged"
    code, out, _ = run(hub, "acknowledge", "7", "--revision", "rev-2")
    assert code == EXIT_OK and "saved copy discarded" in out


def test_show_output_is_on_demand_and_terminal_safe():
    hub = Hub()
    assert run(hub, "show", "0")[0] == EXIT_USAGE
    code, out, _ = run(hub, "show", "7")
    assert code == EXIT_OK and out.startswith("first\n") and "last\n" in out and "\x1b" not in out
    assert hub.calls == [("GET", "/api/jobs/deliveries/7", None)]
    code, out, _ = run(hub, "show", "7", "--json")
    assert code == EXIT_OK and json.loads(out)["text"].startswith("first\n")


def test_conflict_requires_fresh_review():
    hub = Hub()
    hub.conflict = True
    code, _, err = run(hub, "retry", "7", "--revision", "old")
    assert code == EXIT_FAILED and "list again" in err
