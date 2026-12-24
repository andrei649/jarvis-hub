"""H500 — the HUD's half of the known-compromised release warning, and the pins beside the
hub's own packages.

tests/test_h500_compromised_releases.py pins the catalogue, the start-up warning and the
doctor. This file pins what the security posture panel reads and does:

* ``GET /api/security/posture`` lists a recorded release wherever Nerva would run it: the
  hub's interpreter, the saved command of an MCP server, an extension's declared pin;
* ``POST /api/security/advisories/ack`` acknowledges exactly the row shown. The hub then
  starts quietly, the row stays listed, and the same release in another place warns;
* the acknowledgement is the admin's, and a refusal says why and changes nothing.
"""

from __future__ import annotations

import contextlib
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "agents"))

from agents.core import settings_db  # noqa: E402
from agents.core.security import dep_audit  # noqa: E402

LITELLM, MISTRAL = "litellm-2026-03", "mistralai-2026-05"
ADMIN = {"X-Admin-Token": "t"}


@pytest.fixture
def box(tmp_path, monkeypatch):
    """The hub's routes over an empty profile: *install* and *servers* change the box."""
    from fastapi.testclient import TestClient

    from agents import web
    from agents.core.routers import security

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False, raising=False)
    settings_db.init_db(force=True)
    orch = SimpleNamespace(skills=None, sandbox=None, get_setting=lambda k, d=None: d, _runtime_settings={})
    monkeypatch.setattr(security, "get_orch", lambda: orch)
    monkeypatch.setattr(web, "ADMIN_TOKEN", "t")
    installed: list = []
    monkeypatch.setattr(dep_audit, "_catalog_distributions", lambda catalog, path=None: [
        SimpleNamespace(metadata={"Name": name}, version=version) for name, version in installed])
    client = TestClient(web.app)

    def servers(*commands):
        with contextlib.closing(settings_db.get_conn()) as conn, conn:
            conn.execute("UPDATE settings SET value=? WHERE category='mcp' AND key='servers'", (json.dumps(
                [{"name": name, "transport": "stdio", "command": command} for name, command in commands]),))

    def posture():
        reply = client.get("/api/security/posture", headers=ADMIN)
        assert reply.status_code == 200, reply.text
        return reply.json()["advisories"]

    def ack(row, **changes):
        body = {key: row[key] for key in ("id", "package", "version", "surface", "origin")} | changes
        return client.post("/api/security/advisories/ack", json=body, headers=ADMIN)

    return SimpleNamespace(client=client, installed=installed, servers=servers, posture=posture, ack=ack,
                           home=tmp_path, store=tmp_path.joinpath(*dep_audit.ADVISORY_ACK_FILE),
                           start=lambda: dep_audit.log_startup_advisories(force=True))


def test_the_panel_acknowledges_a_release_and_the_next_start_is_quiet_but_it_stays_listed(box):
    box.installed.append(("litellm", "1.82.8"))
    (row,) = box.posture()["hits"]
    assert row["acknowledged"] is False and row["surface"] == "installed"
    assert len(box.start()) == 1

    reply = box.ack(row)

    assert reply.status_code == 200 and reply.json()["status"] == "acknowledged"
    assert box.start() == []                                          # each later start reads the file
    after = box.posture()
    assert after["status"] == "warn" and after["unacknowledged"] == 0
    assert after["hits"] == [{**row, "acknowledged": True}]


def test_only_the_admin_acknowledges(box):
    box.installed.append(("litellm", "1.82.8"))
    (row,) = box.posture()["hits"]
    body = {key: row[key] for key in ("id", "package", "version", "surface", "origin")}
    assert box.client.post("/api/security/advisories/ack", json=body).status_code == 401
    assert box.client.post("/api/security/advisories/ack", json=body,
                           headers={"X-Admin-Token": "wrong"}).status_code in (401, 403)
    assert not box.store.exists() and len(box.start()) == 1


def test_a_row_that_changed_since_it_was_shown_is_not_acknowledged(box):
    box.installed.append(("litellm", "1.82.7"))
    (row,) = box.posture()["hits"]
    box.installed[:] = [("litellm", "1.82.8")]                        # the other compromised release
    reply = box.ack(row)
    assert reply.status_code == 409 and "reload" in reply.json()["error"]
    assert not box.store.exists() and len(box.start()) == 1

    assert box.ack(row, id="no-such-advisory").status_code == 404
    assert box.ack(row, version="").status_code == 422
    assert box.ack(row, surface="everything").status_code == 422
    assert box.ack(row, note="x").status_code == 422
    assert not box.store.exists()


def test_an_acknowledgement_that_cannot_be_kept_is_refused_and_the_warning_stays(box, monkeypatch):
    box.installed.append(("litellm", "1.82.8"))
    (row,) = box.posture()["hits"]
    box.store.parent.mkdir(parents=True, exist_ok=True)
    box.store.write_text("{not json", encoding="utf-8")
    reply = box.ack(row)
    assert reply.status_code == 503 and "advisory_acks.json" in reply.json()["error"]
    assert box.store.read_text(encoding="utf-8") == "{not json" and len(box.start()) == 1

    box.store.unlink()

    def full(*args, **kwargs):
        raise OSError("no space left on device")

    monkeypatch.setattr("agents.core.persistence.json_store.atomic_write_json", full)
    reply = box.ack(row)
    assert reply.status_code == 503 and "stays on" in reply.json()["error"]
    assert box.posture()["hits"][0]["acknowledged"] is False


def test_two_acknowledgements_at_once_are_both_kept(box):
    box.installed += [("litellm", "1.82.7"), ("litellm", "1.82.8"), ("mistralai", "2.4.6")]
    rows = box.posture()["hits"]
    with ThreadPoolExecutor(3) as pool:
        replies = list(pool.map(box.ack, rows))
    assert [r.status_code for r in replies] == [200, 200, 200]
    assert box.posture()["unacknowledged"] == 0


@pytest.mark.parametrize("command", [
    "uvx litellm==1.82.7",
    "uvx litellm@1.82.7",
    "uvx --from 'litellm[proxy]==1.82.7' litellm",
    "uvx --with=LiteLLM==1.82.7 some-server==1.0",
    "/usr/local/bin/uv run --with litellm==1.82.7 server.py",
    "uvx --from https://files.example/litellm-1.82.7-py3-none-any.whl litellm",
    "uvx litellm==1.82.7 --root /srv/npm",                 # a folder is not the launcher
    "uvx --directory /work/yarn litellm@1.82.7",
    "uvx --with litellm==1.82.7 mcp-proxy npx -y @acme/server@1.0.0",
    'uvx "litellm"==1.82.7',                                # read as it is run: quotes joined
    "uvx litellm==v1.82.7",
    "uvx -wlitellm==1.82.7 some-server",
])
def test_a_recorded_release_pinned_by_an_mcp_server_is_warned_like_an_installed_one(box, command):
    box.servers(("office tools", command))
    posture = box.posture()
    (row,) = posture["hits"]
    assert (posture["status"], row["id"], row["package"], row["version"]) == ("warn", LITELLM, "litellm", "1.82.7")
    assert (row["surface"], row["origin"], row["where"]) == ("mcp", "office tools", "MCP server office tools")
    assert "office tools" in row["remediation"][0] and "pip uninstall" not in row["remediation"][0]
    (line,) = box.start()
    assert line.startswith("litellm==1.82.7 is pinned by MCP server office tools and is a known-compromised release")


@pytest.mark.parametrize("command", [
    "uvx litellm==1.82.9", "uvx litellm", "uvx litellm@latest", "uvx not-litellm==1.82.7",
    "uvx litellm-extras==1.82.7", "npx -y litellm@1.82.7", "npx -y @acme/litellm@1.82.7", "uvx litellm==1.82.70",
    "cmd /c npx.cmd -y litellm@1.82.7",
])
def test_another_release_or_another_package_is_not_a_hit(box, command):
    box.servers(("tools", command))
    assert box.posture()["hits"] == [] and box.posture()["status"] == "ok" and box.start() == []


def test_an_acknowledgement_in_one_place_does_not_quiet_the_same_release_in_another(box):
    box.servers(("one", "uvx litellm==1.82.7"), ("two", "uvx litellm==1.82.7"))
    first, second = box.posture()["hits"]
    assert box.ack(first).status_code == 200
    assert [row["acknowledged"] for row in box.posture()["hits"]] == [True, False]
    box.installed.append(("litellm", "1.82.7"))                       # now in the hub as well
    lines = box.start()
    assert len(lines) == 2 and lines[0].startswith("litellm==1.82.7 is installed")
    assert "MCP server two" in lines[1]
    # `nerva doctor --ack <id>` names the incident, so it covers every place it is in now.
    outcome = dep_audit.acknowledge(LITELLM, data_root=box.home)
    assert outcome["status"] == "acknowledged" and box.start() == []


def test_a_release_an_extension_declares_is_warned(box):
    from agents.core.extensions import manifest_catalog as mc

    manifest = mc.ExtensionManifest("sample", "1.0.0", (), (), (), (), (), (("mistralai", "2.4.6"),))
    path = box.home / "extensions" / "manifest_catalog.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"catalog_version": mc.CATALOG_VERSION, "rows": [mc._row(manifest)]}),
                    encoding="utf-8")
    (row,) = box.posture()["hits"]
    assert (row["id"], row["surface"], row["where"]) == (MISTRAL, "extension", "extension sample")


def test_pins_that_cannot_be_read_are_unknown_never_clean(box):
    with contextlib.closing(settings_db.get_conn()) as conn, conn:
        conn.execute("UPDATE settings SET value='{broken' WHERE category='mcp' AND key='servers'")
    posture = box.posture()
    assert posture["status"] == "unknown" and posture["hits"] == []
    (line,) = box.start()
    assert "MCP servers" in line and "unknown" in line


def test_the_doctor_names_the_server_that_pins_the_release(box):
    from scripts import doctor

    box.servers(("tools", "uvx litellm==1.82.7"))
    check = doctor.check_installed_advisories(box.home / "no-checkout", {"JARVIS_HOME": str(box.home)})
    assert (check.status, check.reason) == (doctor.WARN, "compromised_version_installed")
    assert check.detail.startswith("litellm==1.82.7 (pinned by MCP server tools) (litellm-2026-03, critical)")


def test_without_a_data_root_an_installed_release_is_still_named(box, monkeypatch):
    def none():
        raise RuntimeError("no data root")

    box.installed.append(("litellm", "1.82.8"))
    monkeypatch.setattr("agents.core.paths.data_root", none)
    assert [row["package"] for row in box.posture()["hits"]] == ["litellm"]
    assert any(line.startswith("litellm==1.82.8 is installed") for line in box.start())
