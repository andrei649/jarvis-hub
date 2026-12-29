"""H355: every manifest Nerva publishes can be installed: read, keys asked, checked, tools chosen.

The 66 shipped manifests go through the owner's routes against a stand-in for the vendors'
servers. ``test_h549_mcp_reviewed_install.py`` covers a local server in a process of its own.
"""

from __future__ import annotations

import json

import httpx

from agents.core.mcp import catalog as cat
from tests import test_mcp_g9_catalog_oauth as g9
from tests.test_mcp_g9_catalog_oauth import _HDR, hub, world  # noqa: F401 - fixtures

TYPED = {"n8n-official": {"N8N_MCP_SERVER_URL": "https://n8n.example.test/mcp"}, "asana": {"ASANA_CLIENT_ID": "cid-1"}}


def _vendor(request: httpx.Request) -> httpx.Response:
    """Any vendor's MCP server: two tools, one of them marked read-only."""
    if request.method != "POST":
        return httpx.Response(405)
    body = json.loads(request.content)
    if "id" not in body:
        return httpx.Response(202)
    result = {"initialize": {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                             "serverInfo": {"name": "vendor", "version": "1"}},
              "tools/list": {"tools": [
                  {"name": "look", "description": "Looks.", "inputSchema": {"type": "object"},
                   "annotations": {"readOnlyHint": True}},
                  {"name": "write", "description": "Writes.", "inputSchema": {"type": "object"}}]}}
    return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": result.get(body["method"], {})})


def test_every_published_manifest_is_checked_before_it_is_saved(hub, world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(world, "handle", _vendor)
    # One entry is a program on the owner's own machine (http://127.0.0.1:8000).
    monkeypatch.setattr(g9, "_public", lambda host, *, mode: (
        ["127.0.0.1" if host == "127.0.0.1" else "93.184.216.34"], None))

    def post(path, body):
        answer = hub.client.post("/api/admin/mcp" + path, json=body, headers=_HDR)
        assert answer.status_code == 200, (body, answer.text)
        return answer.json()

    entries = hub.client.get("/api/admin/mcp/catalog", headers=_HDR).json()["entries"]
    assert len(entries) == 66 and {e["status"] for e in entries} == {"ok"}
    installed, sign_in, asked = [], [], []
    for entry in entries:
        ask = {"name": entry["name"], "inputs": TYPED.get(entry["name"], {})}
        plan = post("/catalog/preview", ask)["plan"]
        assert not plan["needs"] and plan["trust"] == "read-only", plan["name"]
        typed = {row["name"]: "typed-by-the-owner" for row in plan["secrets"]}
        asked += typed
        ask["confirm"] = plan["digest"]
        review = post("/catalog/reviews", {**ask, "secrets": typed})["review"]
        if review["state"] == "sign_in":
            sign_in.append(entry["name"])
            continue
        assert review["state"] == "ready", review
        # Ticked at first: what may be called, unless the manifest names the vendor's tools to take.
        assert [(t["name"], t["suggested"]) for t in review["tools"]] == [
            ("look", plan["tools_allow"] is None), ("write", False)]
        done = post("/catalog/install", {**ask, "review": review["id"], "listing": review["listing"], "tools": ["look"]})
        assert done["connected"] is True
        installed.append(entry["name"])
    # Ten need no account and are now installed with the chosen tool; the others ask for the
    # sign-in, and none of those was saved.
    assert (len(installed), len(sign_in)) == (10, 56) and asked == ["ASANA_CLIENT_SECRET"]
    assert set(sign_in) == {e["name"] for e in entries if e["auth"] == "oauth"}
    assert [row["name"] for row in hub.saved[-1]] == installed == list(hub.orch.mcp.servers)
    assert all(row["tools_selected"] == ["look"] for row in hub.saved[-1])
    assert "typed-by-the-owner" not in json.dumps(hub.saved) and cat._real_store().names() == []
