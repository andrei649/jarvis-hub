"""Short PDF pages retain their own citation page through indexing and reindexing."""

from __future__ import annotations

from itertools import pairwise

from agents.core.workspace import documents, retrieval
from agents.core.workspace.extract import Segment
from tests.fixtures.workspace import samples
from tests.fixtures.workspace.doc_helpers import docs_client, upload
from tests.support.workspace_fixtures import authed, db, login, seed_company, ws  # noqa: F401


def test_short_numbered_segments_do_not_share_a_search_chunk():
    chunks = documents.chunk_segments([
        Segment(1, "Concediul anual este aprobat."),
        Segment(2, "Facturile se emit prin e-Factura în martie."),
    ])

    assert [(chunk.page, chunk.text) for chunk in chunks] == [
        (1, "Concediul anual este aprobat."),
        (2, "Facturile se emit prin e-Factura în martie."),
    ]


def test_page_change_does_not_carry_a_heading_into_the_next_page_table():
    chunks = documents.chunk_segments([
        Segment(1, "## Private page-one heading"),
        Segment(2, "| Item | Amount |\n| --- | --- |\n| Pencil | 2 |"),
    ])

    assert [chunk.page for chunk in chunks] == [1, 2]
    assert "Private page-one heading" not in chunks[1].text


def test_numbered_page_keeps_internal_overlap_and_physical_page_gap():
    page_one = " ".join(f"Sentence {n} carries information." for n in range(120))
    chunks = documents.chunk_segments([
        Segment(1, page_one),
        Segment(3, "Distinct text after a blank second page."),
    ])

    assert [chunk.page for chunk in chunks] == [1] * (len(chunks) - 1) + [3]
    assert len(chunks) > 2
    assert all(documents._overlap_length(a.text, b.text) > 0
               for a, b in pairwise(chunks[:-1]))
    assert chunks[-1].text == "Distinct text after a blank second page."


def test_short_pdf_page_two_search_and_reindex_keep_page_and_department_scope(ws):
    conn = db()
    try:
        company = seed_company(conn)
        client = docs_client()
        csrf = login(client, company.member_a.email)
        response = upload(client, csrf, company.dept_a, "regulament.pdf", samples.build_pdf())
        assert response.status_code == 201, response.text
        document = response.json()
        assert document["status"] == "ready" and document["page_count"] == 2

        def page_two_hits(department_id):
            return retrieval.search(
                conn, department_ids=[department_id], include_company=False, query="martie"
            )

        hits = page_two_hits(company.dept_a)
        assert [(hit.document_id, hit.page) for hit in hits] == [(document["id"], 2)]
        assert "martie" in hits[0].text
        assert page_two_hits(company.dept_b) == []

        with conn:
            conn.execute("UPDATE chunks SET text = 'text vechi', page = 1 WHERE document_id = ?",
                         (document["id"],))
        assert page_two_hits(company.dept_a) == []

        response = client.post(f"/api/workspace/documents/{document['id']}/reindex",
                               headers=authed(client, csrf))
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "ready"
        assert [(hit.document_id, hit.page) for hit in page_two_hits(company.dept_a)] == [
            (document["id"], 2)
        ]
        assert page_two_hits(company.dept_b) == []
    finally:
        conn.close()


def test_preview_preserves_a_real_line_repeated_across_pdf_pages(ws):
    conn = db()
    try:
        company = seed_company(conn)
        client = docs_client()
        csrf = login(client, company.member_a.email)
        repeated = "Internal workshop footer for every page"
        pdf = samples.build_pdf([
            ["First page content", repeated],
            [repeated, "Second page content"],
        ])
        response = upload(client, csrf, company.dept_a, "footer.pdf", pdf)
        assert response.status_code == 201, response.text
        preview = client.get(f"/api/workspace/documents/{response.json()['id']}").json()["preview"]
        assert preview.count(repeated) == 2
    finally:
        conn.close()


def test_preview_reaches_later_short_pdf_pages_within_character_limit(ws):
    conn = db()
    try:
        company = seed_company(conn)
        client = docs_client()
        csrf = login(client, company.member_a.email)
        pdf = samples.build_pdf([[f"Short page {page:02d}"] for page in range(1, 21)])
        response = upload(client, csrf, company.dept_a, "short-pages.pdf", pdf)
        assert response.status_code == 201, response.text
        preview = client.get(f"/api/workspace/documents/{response.json()['id']}").json()["preview"]
        assert "Short page 20" in preview
        assert len(preview) < documents.PREVIEW_CHARS
    finally:
        conn.close()
