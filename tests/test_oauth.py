"""Tests for OAuth token management (no network calls)."""

import base64
import hashlib
import json
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from core.plugins import oauth


def _clear_state():
    oauth._flows.clear()


def test_token_save_and_load(tmp_path, monkeypatch):
    monkeypatch.setattr(oauth, "TOKEN_DIR", tmp_path)
    # reset Fernet singleton because key dir changed
    monkeypatch.setattr(oauth, "_fernet", None)
    oauth.save_token("test_service", {"access_token": "abc", "refresh_token": "def"})
    loaded = oauth.load_token("test_service")
    assert loaded is not None
    assert loaded["access_token"] == "abc"
    assert loaded["refresh_token"] == "def"
    assert loaded["_saved_at"] is not None
    assert loaded["_encrypted"] is True


def test_load_token_missing_returns_none(tmp_path, monkeypatch):
    monkeypatch.setattr(oauth, "TOKEN_DIR", tmp_path)
    assert oauth.load_token("nonexistent") is None


def test_init_from_env(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "g-id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "g-secret")
    monkeypatch.setenv("SPOTIFY_CLIENT_ID", "s-id")
    monkeypatch.setenv("SPOTIFY_CLIENT_SECRET", "s-secret")
    oauth.init_from_env()
    assert oauth.GOOGLE_CLIENT_ID == "g-id"
    assert oauth.GOOGLE_CLIENT_SECRET == "g-secret"
    assert oauth.SPOTIFY_CLIENT_ID == "s-id"
    assert oauth.SPOTIFY_CLIENT_SECRET == "s-secret"


def test_init_from_env_handles_missing(monkeypatch):
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    monkeypatch.delenv("GOOGLE_CLIENT_SECRET", raising=False)
    monkeypatch.delenv("SPOTIFY_CLIENT_ID", raising=False)
    monkeypatch.delenv("SPOTIFY_CLIENT_SECRET", raising=False)
    oauth.init_from_env()
    assert oauth.GOOGLE_CLIENT_ID == ""
    assert oauth.SPOTIFY_CLIENT_ID == ""


def test_get_google_auth_url_contains_expected_params():
    _clear_state()
    oauth.GOOGLE_CLIENT_ID = "test-client-id"
    url = oauth.begin("gmail").url
    assert "client_id=test-client-id" in url
    assert "accounts.google.com" in url
    assert "gmail.modify" in url
    assert "offline" in url
    assert "state=google%3Agmail%3A" in url or "state=google:gmail:" in url
    assert "code_challenge=" in url
    assert "code_challenge_method=S256" in url


def test_get_google_auth_url_calendar():
    _clear_state()
    oauth.GOOGLE_CLIENT_ID = "test-client-id"
    url = oauth.begin("calendar").url
    assert "calendar" in url
    assert "state=google%3Acalendar%3A" in url or "state=google:calendar:" in url
    assert "code_challenge=" in url


def test_get_spotify_auth_url_contains_expected_params():
    _clear_state()
    oauth.SPOTIFY_CLIENT_ID = "test-spotify-id"
    url = oauth.begin("spotify").url
    assert "client_id=test-spotify-id" in url
    assert "accounts.spotify.com" in url
    assert "state=spotify%3A" in url or "state=spotify:" in url
    assert "playlist" in url
    assert "code_challenge=" in url
    assert "code_challenge_method=S256" in url


def test_token_dir_created():
    assert oauth.TOKEN_DIR.exists()
    assert oauth.TOKEN_DIR.is_dir()


def test_redirect_uri_default():
    assert oauth.REDIRECT_URI == "http://127.0.0.1:8080/api/oauth/callback"


# ── PKCE tests ─────────────────────────────────────────────────────

def test_generate_pkce_verifier_length():
    verifier, challenge = oauth._generate_pkce()
    assert 43 <= len(verifier) <= 128
    assert len(challenge) == 43


def test_generate_pkce_challenge_is_base64url():
    import base64
    verifier, challenge = oauth._generate_pkce()
    decoded = base64.urlsafe_b64decode(challenge + "===")
    assert len(decoded) == 32


def test_generate_pkce_is_deterministic_relation():
    import hashlib
    import base64
    verifier, challenge = oauth._generate_pkce()
    expected = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()
    ).rstrip(b"=").decode()
    assert challenge == expected


def test_make_state_format():
    state = oauth._make_state("spotify")
    assert state.startswith("spotify:")
    parts = state.split(":")
    assert len(parts) == 2


def test_make_state_google_format():
    state = oauth._make_state("google:gmail")
    assert state.startswith("google:gmail:")
    parts = state.split(":")
    assert len(parts) == 3


# ── State verification tests ───────────────────────────────────────

@pytest.mark.parametrize("service", ["spotify", "gmail", "calendar"])
def test_a_return_finishes_its_own_sign_in_once(service):
    _clear_state()
    flow = oauth.begin(service)
    other = oauth.begin("spotify")
    assert oauth.redeem(flow.state, flow.binding) is flow and flow.service == service
    with pytest.raises(oauth.SignInRefused) as refused:
        oauth.redeem(flow.state, flow.binding)
    assert refused.value.reason == "unknown_state"
    assert oauth.redeem(other.state, other.binding) is other


def test_a_state_this_hub_never_gave_out_is_refused():
    _clear_state()
    with pytest.raises(oauth.SignInRefused):
        oauth.redeem("bogus", "bogus")


# ── Token encryption tests ─────────────────────────────────────────

def test_token_encryption_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(oauth, "TOKEN_DIR", tmp_path)
    monkeypatch.setattr(oauth, "_fernet", None)
    oauth.save_token("svc", {"access_token": "secret123", "refresh_token": "refresh456"})
    loaded = oauth.load_token("svc")
    assert loaded["access_token"] == "secret123"
    assert loaded["refresh_token"] == "refresh456"
    assert loaded["_encrypted"] is True


def test_token_at_rest_is_encrypted(tmp_path, monkeypatch):
    monkeypatch.setattr(oauth, "TOKEN_DIR", tmp_path)
    monkeypatch.setattr(oauth, "_fernet", None)
    oauth.save_token("svc", {"access_token": "plaintext-secret"})
    raw = json.loads(oauth._token_path("svc").read_text(encoding="utf-8"))
    assert raw["access_token"] != "plaintext-secret"
    assert raw["_encrypted"] is True


def test_token_encryption_key_is_stable(tmp_path, monkeypatch):
    monkeypatch.setattr(oauth, "TOKEN_DIR", tmp_path)
    monkeypatch.setattr(oauth, "_fernet", None)
    f1 = oauth._get_fernet()
    monkeypatch.setattr(oauth, "_fernet", None)
    f2 = oauth._get_fernet()
    token = f1.encrypt(b"test-data")
    assert f2.decrypt(token) == b"test-data"


def test_token_backward_compat_unencrypted(tmp_path, monkeypatch):
    monkeypatch.setattr(oauth, "TOKEN_DIR", tmp_path)
    monkeypatch.setattr(oauth, "_fernet", None)
    path = oauth._token_path("legacy")
    path.write_text(
        json.dumps({"access_token": "oldstyle", "refresh_token": "oldrefresh"}),
        encoding="utf-8",
    )
    loaded = oauth.load_token("legacy")
    assert loaded["access_token"] == "oldstyle"
    assert loaded["refresh_token"] == "oldrefresh"


def test_token_backward_compat_migrates_on_save(tmp_path, monkeypatch):
    monkeypatch.setattr(oauth, "TOKEN_DIR", tmp_path)
    monkeypatch.setattr(oauth, "_fernet", None)
    path = oauth._token_path("migrate_me")
    path.write_text(
        json.dumps({"access_token": "pre-encryption"}),
        encoding="utf-8",
    )
    loaded = oauth.load_token("migrate_me")
    assert loaded["access_token"] == "pre-encryption"
    oauth.save_token("migrate_me", loaded)
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["access_token"] != "pre-encryption"
    assert raw["_encrypted"] is True
    reloaded = oauth.load_token("migrate_me")
    assert reloaded["access_token"] == "pre-encryption"


# ── State + PKCE integration tests ─────────────────────────────────

def test_the_page_carries_the_state_and_the_challenge_of_the_kept_verifier():
    _clear_state()
    oauth.GOOGLE_CLIENT_ID = oauth.SPOTIFY_CLIENT_ID = "a client&id"
    for service in ("gmail", "spotify"):
        flow = oauth.begin(service, "http://127.0.0.1:9/api/oauth/callback")
        asked = {key: value[0] for key, value in parse_qs(urlsplit(flow.url).query).items()}
        assert asked["state"] == flow.state and len(flow.verifier) >= 43
        assert asked["code_challenge"] == base64.urlsafe_b64encode(
            hashlib.sha256(flow.verifier.encode()).digest()).rstrip(b"=").decode()
        assert (asked["client_id"], asked["redirect_uri"]) == ("a client&id", "http://127.0.0.1:9/api/oauth/callback")
        assert flow.verifier not in flow.url and flow.binding not in flow.url and flow.ticket not in flow.url


def test_decrypt_failure_warns_not_silent(tmp_path, monkeypatch, caplog):
    """A token saved under one key then read under a rotated key must WARN (so the
    owner knows to re-authorize) instead of silently returning the still-encrypted
    value — found in the silent-except logging pass, 2026-06-10."""
    import logging
    monkeypatch.setattr(oauth, "TOKEN_DIR", tmp_path)
    monkeypatch.setattr(oauth, "_fernet", None)
    oauth.save_token("svc", {"access_token": "abc", "refresh_token": "def"})
    # Rotate the key file: a fresh Fernet can't decrypt what the old one wrote.
    from cryptography.fernet import Fernet
    (tmp_path / ".encryption_key").write_bytes(Fernet.generate_key())
    monkeypatch.setattr(oauth, "_fernet", None)
    with caplog.at_level(logging.WARNING, logger="jarvis.oauth"):
        oauth.load_token("svc")
    assert any("decrypt failed" in r.message for r in caplog.records)
