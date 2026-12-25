"""H570 on a running hub: which extension commands come back after a restart.

An extension the owner activated leaves a note of its commands, so they are listed again after a
restart without running its code. The hub decides that while it starts, and must decide it on the
owner's saved settings and current agreement: a command they agreed to is back, and one from a
changed manifest, or one they switched off, is not.
"""

from __future__ import annotations

import contextlib
import json
import os

import pytest
from fastapi.testclient import TestClient

from agents.core.extensions.activation_hints import ActivationHintStore
from agents.core.extensions.consent import ExtensionConsentStore
from agents.core.extensions.manifest import parse_manifest

ADMIN = {"X-Admin-Token": "h570-admin"}


@contextlib.contextmanager
def _hub():
    import agents.web as web

    before = dict(os.environ)
    patch = pytest.MonkeyPatch()
    patch.setattr(web, "ADMIN_TOKEN", ADMIN["X-Admin-Token"])
    for name in ("JARVIS_SAFE_MODE", "NERVA_SAFE_MODE"):
        patch.delenv(name, raising=False)
    try:
        with TestClient(web.app, headers=ADMIN, client=("127.0.0.1", 50000)) as client:
            yield client
    finally:
        patch.undo()
        os.environ.clear()
        os.environ.update(before)


def _listed(hub):
    reply = hub.get("/api/commands")
    assert reply.status_code == 200 and "/help" in reply.text, reply.text
    shown = json.dumps(reply.json())
    return {name for name in ("boat_report", "ferry_report", "ferry_cancel", "tram_report") if name in shown}


def _manifest(ident, *commands):
    return parse_manifest({
        "manifest_version": 1, "api_version": 1, "id": ident, "version": "1.0.0",
        "capabilities": ["tools", "commands"], "tools": ["look"], "commands": list(commands), "events": [],
        "requires": {"extensions": {}, "python": {}}})


@pytest.fixture(scope="module")
def after_restart():
    from agents.core.settings_db import put_category

    consent, notes = ExtensionConsentStore(), ActivationHintStore()
    boats, tram = _manifest("boats", "boat_report"), _manifest("tram", "tram_report")
    notes.put(boats, "a" * 64, consent.grant(boats).grant_revision)
    # The note names a command the owner never saw when they agreed.
    agreed = consent.grant(_manifest("ferry", "ferry_report"))
    notes.put(_manifest("ferry", "ferry_report", "ferry_cancel"), "b" * 64, agreed.grant_revision)
    # The owner took this one back.
    notes.put(tram, "c" * 64, consent.grant(tram).grant_revision)
    consent.revoke("tram")
    put_category("acquisition", {"enabled": True})
    try:
        with _hub() as hub:
            listed = _listed(hub)
        put_category("acquisition", {"enabled": False})
        with _hub() as hub:
            listed_when_off = _listed(hub)
    finally:
        put_category("acquisition", {"enabled": False})
        for ident in ("boats", "ferry", "tram"):
            notes.remove(ident)
            consent.revoke(ident)
    return listed, listed_when_off


def test_a_command_the_owner_agreed_to_is_listed_again_after_a_restart(after_restart):
    assert "boat_report" in after_restart[0]


def test_a_changed_manifest_or_a_revoked_agreement_lists_nothing_after_a_restart(after_restart):
    assert after_restart[0] == {"boat_report"}


def test_nothing_is_listed_when_extensions_are_switched_off(after_restart):
    assert after_restart[1] == set()
