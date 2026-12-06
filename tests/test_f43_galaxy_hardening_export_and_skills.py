"""Regression tests for Wave 5 (F43):

- Standalone Galaxy server (`apps/jarvis-os/server.py`) private atomic `save_config`,
  `openrouterUrl` / `elevenlabsVoiceId` validation, `_NoRedirect` outbound provider calls,
  bounded `_read_json` (413/400), and standalone `/api/local-map` + `/?view=local`.
- Portable Galaxy bundle (`apps/jarvis-os/export_for_windows.py`) sibling module completeness
  (`local_map.py`, `vault_index.py`) and `VaultFs` symlink/`*.local.md` filtering.
- Bundled skills (`skills/pm/main.py` `JARVIS_HOME` isolation & `0o600` DB permissions,
  `skills/system_monitor/main.py` `shell=False` recovery execution).
"""

from __future__ import annotations

import http.client
import importlib.util
import json
import os
import stat
import subprocess
import sys
import threading
import urllib.error
import zipfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
GALAXY_DIR = REPO / "apps" / "jarvis-os"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return mod


def test_galaxy_save_config_validates_before_write_and_persists_privately(tmp_path, monkeypatch):
    engine = _load_module("test_f43_galaxy_server_cfg", GALAXY_DIR / "server.py")
    cfg_path = tmp_path / "private_cfg.json"
    monkeypatch.setattr(engine, "CONFIG_PATH", cfg_path)

    with pytest.raises(ValueError, match="openrouterUrl"):
        engine.save_config({"openrouterUrl": "file:///etc/passwd"})
    assert not cfg_path.exists()

    with pytest.raises(ValueError, match="openrouterUrl"):
        engine.save_config({"openrouterUrl": "https://user:secret@example.com/v1/chat"})
    assert not cfg_path.exists()

    with pytest.raises(ValueError, match="elevenlabsVoiceId"):
        engine.save_config({"elevenlabsVoiceId": "../account?admin=1"})
    assert not cfg_path.exists()

    saved = engine.save_config({
        "openrouterUrl": "https://openrouter.ai/api/v1/chat/completions",
        "elevenlabsVoiceId": "voice_ok-01",
        "openaiKey": "sk-test-123",
    })
    assert saved["elevenlabsVoiceId"] == "voice_ok-01"
    assert cfg_path.is_file()
    if os.name != "nt":
        assert stat.S_IMODE(cfg_path.stat().st_mode) == 0o600


def test_galaxy_outbound_providers_refuse_file_urls_and_redirects(monkeypatch):
    engine = _load_module("test_f43_galaxy_server_net", GALAXY_DIR / "server.py")

    with pytest.raises(ValueError, match="http\\(s\\) URL"):
        engine._call_openai_compatible("hello", "file:///etc/hosts", "sk-1", "gpt-4o", "custom")

    class _FakeOpener:
        def open(self, req, timeout=None):
            raise urllib.error.HTTPError(req.full_url, 302, "Redirect refused", {}, None)

    monkeypatch.setattr(engine.urllib.request, "build_opener", lambda *_args: _FakeOpener())
    monkeypatch.setattr(
        engine.urllib.request,
        "urlopen",
        lambda *_a, **_kw: pytest.fail("raw urlopen called instead of _model_opener"),
    )

    with pytest.raises(urllib.error.HTTPError) as exc_info:
        engine._call_anthropic_api("hello", "sonnet", "sk-ant-test")
    assert exc_info.value.code == 302


def test_galaxy_standalone_bounded_json_and_local_map_routes(tmp_path, monkeypatch):
    engine = _load_module("test_f43_galaxy_server_http", GALAXY_DIR / "server.py")
    monkeypatch.setattr(engine, "CONFIG_PATH", tmp_path / "server-config.json")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "xdg"))

    vault = tmp_path / "MyVault"
    (vault / ".obsidian").mkdir(parents=True)
    (vault / "Alpha.md").write_text("Link to [[Beta]]\n", encoding="utf-8")
    (vault / "Beta.md").write_text("# Beta\n", encoding="utf-8")

    server = engine.ReusableThreadingHTTPServer(("127.0.0.1", 0), engine.JarvisRequestHandler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def request(method: str, path: str, body: bytes | str | None = None, extra_headers: dict | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        headers = {"Host": f"127.0.0.1:{port}"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        if extra_headers:
            headers.update(extra_headers)
        payload = body.encode("utf-8") if isinstance(body, str) else body
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        text = resp.read().decode("utf-8", "replace")
        conn.close()
        return resp.status, text

    try:
        # ?view=local serves local-map.html while bare / continues serving index.html
        st_local, html_local = request("GET", "/?view=local")
        assert st_local == 200 and "local-map.js" in html_local
        st_root, html_root = request("GET", "/")
        assert st_root == 200 and "local-map.js" not in html_root

        # Non-object JSON and oversized Content-Length are cleanly rejected
        st_arr, _ = request("POST", "/api/config", "[]")
        assert st_arr == 400
        st_big, body_big = request(
            "POST",
            "/api/config",
            b"{}",
            extra_headers={"Content-Length": str(engine.JarvisRequestHandler.MAX_JSON_BYTES + 10)},
        )
        assert st_big == 413 and "too large" in body_big

        # Standalone GET/POST /api/local-map lifecycle
        st0, raw0 = request("GET", "/api/local-map")
        assert st0 == 200 and json.loads(raw0) == {"ok": True, "connected": False}

        st_conn, raw_conn = request(
            "POST",
            "/api/local-map",
            json.dumps({"folder": str(vault), "includePrivate": True}),
        )
        assert st_conn == 200 and json.loads(raw_conn)["connected"] is True

        st_map, raw_map = request("GET", "/api/local-map")
        data_map = json.loads(raw_map)
        assert st_map == 200
        assert data_map["connected"] is True
        assert data_map["vault"] == "MyVault"
        assert set(data_map["notes"]) == {"Alpha.md", "Beta.md"}

        st_disc, raw_disc = request("POST", "/api/local-map", json.dumps({"disconnect": True}))
        assert st_disc == 200 and json.loads(raw_disc)["connected"] is False
    finally:
        server.shutdown()
        server.server_close()


def test_galaxy_export_bundle_includes_all_sibling_modules_and_filters_unsafe_vault_entries(tmp_path):
    exporter = _load_module("test_f43_export_bundle", GALAXY_DIR / "export_for_windows.py")
    vault = tmp_path / "VaultSrc"
    (vault / "Notes").mkdir(parents=True)
    (vault / "Notes" / "Public.md").write_text("# Public note\n", encoding="utf-8")
    (vault / "Notes" / "SOUL.local.md").write_text("secret override\n", encoding="utf-8")
    (vault / "config.json").write_text('{"openaiKey":"secret"}', encoding="utf-8")
    (vault / ".obsidian").mkdir()
    (vault / ".obsidian" / "workspace.json").write_text("{}", encoding="utf-8")

    outside = tmp_path / "outside.md"
    outside.write_text("outside secret\n", encoding="utf-8")
    if os.name != "nt":
        (vault / "Notes" / "Escape.md").symlink_to(outside)

    out_zip = tmp_path / "bundle.zip"
    built = exporter.build_bundle(out_zip=out_zip, vault_src=vault)
    assert built == out_zip and out_zip.is_file()

    with zipfile.ZipFile(out_zip, "r") as zf:
        names = set(zf.namelist())
        for mod_name in (
            "server.py",
            "vault_fs.py",
            "local_map.py",
            "vault_search.py",
            "vault_projects.py",
            "vault_index.py",
            "workshop_projects.py",
        ):
            assert f"Andrei-OS-JARVIS/{mod_name}" in names
        assert "Andrei-OS-JARVIS/vault/Andrei OS Obsidian/Notes/Public.md" in names
        assert "Andrei-OS-JARVIS/vault/Andrei OS Obsidian/Notes/SOUL.local.md" not in names
        assert "Andrei-OS-JARVIS/vault/Andrei OS Obsidian/config.json" not in names
        assert "Andrei-OS-JARVIS/vault/Andrei OS Obsidian/Notes/Escape.md" not in names
        assert not any("/.obsidian/" in n for n in names)

        extract_dir = tmp_path / "extracted"
        zf.extractall(extract_dir)  # nosec B202 - controlled test archive just created above

    proc = subprocess.run(
        [sys.executable, "-c", "import server; assert hasattr(server, 'local_map') and hasattr(server, 'vault_index')"],
        cwd=extract_dir / "Andrei-OS-JARVIS",
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_pm_skill_resolves_db_under_jarvis_home_with_private_permissions(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "isolated_home"))
    pm = _load_module("test_f43_skill_pm", REPO / "skills" / "pm" / "main.py")

    res = pm.create_task("nerva", "Verify profile DB path")
    assert res["status"] == "success"
    expected_db = tmp_path / "isolated_home" / "pm.db"
    assert expected_db.is_file()
    if os.name != "nt":
        assert stat.S_IMODE(expected_db.stat().st_mode) == 0o600
    assert len(pm.get_tasks("nerva")) == 1


def test_pm_skill_respects_explicit_db_path_override(tmp_path):
    pm = _load_module("test_f43_skill_pm_override", REPO / "skills" / "pm" / "main.py")
    custom_db = tmp_path / "custom" / "override.db"
    pm.DB_PATH = custom_db
    pm.create_task("alpha", "Custom path task")
    assert custom_db.is_file()
    assert pm.get_tasks("alpha")[0]["title"] == "Custom path task"


def test_system_monitor_recovery_spawns_without_shell(monkeypatch):
    mon = _load_module("test_f43_skill_sysmon", REPO / "skills" / "system_monitor" / "main.py")
    calls: list[tuple[object, dict]] = []

    def fake_popen(args, **kwargs):
        calls.append((args, kwargs))

        class _DummyProc:
            pid = 12345

        return _DummyProc()

    monkeypatch.setattr(mon.subprocess, "Popen", fake_popen)
    out = mon._try_recover("ollama", {"auto_recover": True, "cmd": "ollama serve --port 11434"})
    assert out == {"name": "ollama", "recovered": True, "cmd": "ollama serve --port 11434"}
    assert len(calls) == 1
    argv, kwargs = calls[0]
    assert argv == ["ollama", "serve", "--port", "11434"]
    assert kwargs["shell"] is False
