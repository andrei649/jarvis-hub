"""H198 — what the Artifacts page reads from the hub: everything once, with its type, and the words of a PDF.

The page filters, counts and pages one list made of ``GET /api/canvas`` and ``GET /api/artifacts``
(frontend/src/test/artifacts-paging.test.tsx). Here: both hand out everything they keep, with the type and
the time the page sorts by, and ``GET /api/artifacts/{id}/text`` shows a document without running it."""
from __future__ import annotations

import asyncio

import pytest

from tests.fixtures.workspace.samples import build_blank_pdf, build_encrypted_pdf, build_pdf

GIF = b"GIF89a" + b"\x00" * 20


@pytest.fixture
def client(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from agents.core.canvas import CanvasStore
    from agents.core.routers import artifact_store, canvas
    from agents.core.routers._deps import user_guard

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setenv("JARVIS_BINARY_ARTIFACTS", "1")
    store = CanvasStore(tmp_path / "canvas.json")
    monkeypatch.setattr(canvas, "_get_canvas", lambda: store)
    app = FastAPI()
    app.include_router(artifact_store.router)
    app.include_router(canvas.router)
    app.dependency_overrides[user_guard] = lambda: None
    client = TestClient(app)
    client.canvas = store
    return client


def _attach(client, data):
    answer = client.post("/api/artifacts", files={"file": ("x", data)})
    assert answer.status_code == 201, answer.text
    return answer.json()["id"]


def test_the_two_lists_hold_everything_once_with_its_type_and_time(client):
    posted = [client.canvas.post("jarvis", kind, payload)["id"] for _ in range(15) for kind, payload in (
        ("text", {"body": "a"}), ("image_ref", {"src": "/a.png"}), ("link", {"url": "https://example.com"}))]
    attached = [_attach(client, GIF if n % 3 else build_pdf([["page"]])) for n in range(30)]
    elements = client.get("/api/canvas").json()["elements"]
    items = client.get("/api/artifacts").json()["items"]
    assert sorted(e["id"] for e in elements) == sorted(posted) and sorted(i["id"] for i in items) == sorted(attached)
    assert {kind: sum(e["type"] == kind for e in elements) for kind in ("text", "image_ref", "link")} == {
        "text": 15, "image_ref": 15, "link": 15}
    assert {mime: sum(i["mime"] == mime for i in items) for mime in ("image/gif", "application/pdf")} == {
        "image/gif": 20, "application/pdf": 10}
    assert all(isinstance(row["created_at"], float) for row in (*elements, *items))


def test_the_text_of_a_pdf_comes_by_page_and_is_only_text(client):
    item = _attach(client, build_pdf([["The first page", "<script>alert(1)</script>"], [], ["The last page"]]))
    answer = client.get(f"/api/artifacts/{item}/text")
    body = answer.json()
    assert answer.headers["content-type"].startswith("application/json") and "no-store" in answer.headers["cache-control"]
    assert body["page_count"] == 3 and [page["page"] for page in body["pages"]] == [1, 3] and body["truncated"] is False
    assert "The first page" in body["pages"][0]["text"] and "<script>" in body["pages"][0]["text"]
    assert "The last page" in body["pages"][1]["text"]


def test_a_long_document_is_cut_and_says_so(client, monkeypatch):
    from agents.core.routers import artifact_store

    monkeypatch.setattr(artifact_store, "PREVIEW_CHARS", 12)
    body = client.get(f"/api/artifacts/{_attach(client, build_pdf([['0123456789abcdef'], ['two']]))}/text").json()
    assert body["truncated"] is True and body["page_count"] == 2
    assert [page["text"] for page in body["pages"]] == ["0123456789ab"]


def test_what_cannot_be_shown_says_why(client, monkeypatch):
    scan = client.get(f"/api/artifacts/{_attach(client, build_blank_pdf(2))}/text").json()
    assert scan["pages"] == [] and scan["page_count"] == 2
    locked = client.get(f"/api/artifacts/{_attach(client, build_encrypted_pdf())}/text")
    assert locked.status_code == 422 and "password" in locked.json()["detail"]
    broken = client.get(f"/api/artifacts/{_attach(client, b'%PDF-1.7' + b'junk ' * 9 + b'%%EOF')}/text")
    assert broken.status_code == 422 and "cannot be read" in broken.json()["detail"]
    picture = _attach(client, GIF)
    assert client.get(f"/api/artifacts/{picture}/text").status_code == 415
    for unknown in ("ba-" + "0" * 32, "ba-x", "..%2f..%2fsettings.db"):
        assert client.get(f"/api/artifacts/{unknown}/text").status_code == 404
    monkeypatch.delenv("JARVIS_BINARY_ARTIFACTS")
    assert client.get(f"/api/artifacts/{picture}/text").status_code == 409


def test_two_documents_are_read_at_a_time_and_the_place_is_given_back(client, monkeypatch):
    """Also when the caller leaves in the middle: the slot is held until the reading has ended, then free."""
    from fastapi import HTTPException

    from agents.core.routers import artifact_store
    from agents.core.workspace import extract

    item = _attach(client, build_pdf([["page"]]))

    async def scene():
        go = asyncio.Event()

        async def slow(_data, _kind, *, ocr):
            assert ocr is False
            await go.wait()
            return extract.Extracted((extract.Segment(1, "page"),), page_count=1)

        monkeypatch.setattr(extract, "extract_document", slow)
        first, second = (asyncio.create_task(artifact_store.artifacts_text(item)) for _ in range(2))
        while artifact_store._preview_slots._value:
            await asyncio.sleep(0.005)
        with pytest.raises(HTTPException) as busy:
            await artifact_store.artifacts_text(item)
        first.cancel()
        await asyncio.gather(first, return_exceptions=True)
        assert artifact_store._preview_slots._value == 0
        go.set()
        assert (await second).status_code == 200
        await asyncio.sleep(0)
        return busy.value.status_code

    assert asyncio.run(scene()) == 429
    assert artifact_store._preview_slots._value == 2
