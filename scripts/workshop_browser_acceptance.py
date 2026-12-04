"""Exercise the shipped Workshop using Chrome, a disposable hub, and its real local model."""

import argparse
import re
import time
import uuid
from urllib.parse import urlparse

from playwright.sync_api import expect, sync_playwright


def require(condition, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def verify(base: str) -> None:
    url = urlparse(base)
    if url.scheme != "http" or url.hostname not in {"127.0.0.1", "localhost", "::1"} or url.path not in {"", "/"}:
        raise ValueError("Provide the loopback origin of a disposable test hub.")
    title = "Workshop acceptance " + uuid.uuid4().hex[:8]
    csv = b"Region,Units,Price\nNorth,7,9\nSouth,4,11\n"
    worksheet = 'Region,Units,Price [EUR],Total [EUR]\n"North, retail",7,9,=B2*C2\nSouth,4,11,=B3*C3\nTotal,,,=SUM(D2:D3)'
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True)
        page = browser.new_page(viewport={"width": 1360, "height": 900}, permissions=["clipboard-read", "clipboard-write"])
        errors = []
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.set_default_timeout(12000)
        page.goto(base + "/v2/workshop", wait_until="domcontentloaded")
        welcome = page.get_by_role("button", name=re.compile("continue to cockpit", re.I))
        page.add_locator_handler(welcome, lambda: welcome.click())
        def button(label):
            return page.get_by_role("button", name=label, exact=True)

        field = page.get_by_label(re.compile("Board title"))
        expect(field.or_(button("New board")).first).to_be_visible()
        if not field.is_visible():
            button("New board").click()
        field.fill(title)
        with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/workshop/boards")) as created:
            button("Create board").click()
        info = created.value.json()["board"]
        board_url = base + "/api/workshop/boards/" + info["id"]
        def board():
            return page.request.get(board_url).json()["board"]

        expect(page.get_by_label("Board", exact=True)).to_have_value(info["id"])
        button("+ Attach context").click()
        page.get_by_label("Context lens", exact=True).select_option("file")
        def attachment(data):
            return {"name": "units.csv", "mimeType": "text/csv", "buffer": data}

        page.get_by_label("UTF-8 source file").set_input_files(attachment(csv))
        page.locator(".n-ws__lens button").filter(has_text=re.compile(r"^\+$")).click()
        picker = page.get_by_label("Source passage")
        picker.select_option(index=1)
        page.get_by_label("First source line").fill("3")
        expect(page.get_by_label("Last source line")).to_have_value("3")
        main_prompt = page.get_by_label("Visual AI Co-Creator", exact=True)
        page.get_by_label("AI target card type").select_option("markdown")
        page.get_by_role("checkbox", name="Also include line 1").check()
        main_prompt.fill("Multiply units by price for the selected region. Give its name and total in one short sentence.")
        def generate(action, path):
            start = time.monotonic()
            with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith(path), timeout=90000) as captured:
                action.click()
            resp = captured.value
            require(resp.ok, f"{path} returned HTTP {resp.status}")
            print(path, round(time.monotonic() - start, 2), "seconds", flush=True)
            return resp.json()

        first = generate(button("Co-create with AI"), "/refine")["card"]
        note = page.locator('article[data-card-kind="markdown"]').first
        receipt = first["versions"][-1]["source_receipt"]
        quotes = {item["start_line"]: item["quote"] for item in receipt["sources"]}
        require(receipt["models"] and quotes == {1: csv.decode().splitlines(keepends=True)[0], 3: "South,4,11\n"},
                "Source receipt does not match the chosen first line and South row")
        require("44" in first["versions"][-1]["content"] and "North" not in first["versions"][-1]["content"], "Generated answer missed the selected South row")
        note.get_by_text("Sources and generation history", exact=True).click()
        note.get_by_text(re.compile("units.csv .*L3.*current")).click()
        expect(note.get_by_text("South,4,11", exact=True)).to_be_visible()

        page.get_by_label("Replace source file").set_input_files(attachment(csv.replace(b"South,4", b"South,5")))
        expect(note.get_by_text(re.compile("units.csv .*L3.*changed"))).to_be_visible()
        button("Use updated source").click()
        page.get_by_label("First source line").fill("3")
        note.locator("h3 button").click()
        page.get_by_label("Change scope").select_option("whole")
        main_prompt.fill("Use the replaced South row. Return one sentence reporting its corrected total, 5 times 11.")
        generate(button("Co-create with AI"), "/proposals")
        accept = page.get_by_role("button", name=re.compile(r"^Accept selected changes"))
        expect(accept).to_be_visible()
        require(len(board()["cards"][0]["versions"]) == 1, "Preview changed the original card")
        with page.expect_response(lambda r: r.url.endswith("/proposals/apply")):
            accept.click()
        expect(note.locator(".n-ws-card__meta")).to_contain_text("v2")
        require("55" in board()["cards"][0]["versions"][-1]["content"], "Accepted change did not update the total")
        button("Undo accepted change").click()
        expect(note.locator(".n-ws-card__meta")).to_contain_text("v3")
        require(board()["cards"][0]["versions"][-1]["content"] == first["versions"][0]["content"], "Undo did not restore the first version")
        note.locator("h3 button").click()

        def add_card(name, kind, content):
            button("+ Add card").click()
            page.get_by_label(re.compile("Card title")).fill(name)
            editor = page.locator(".n-ws__composer").filter(has=page.get_by_role("button", name="Add to board"))
            editor.locator("select").select_option(kind)
            editor.get_by_label("Edit source", exact=True).fill(content)
            editor.get_by_role("button", name="Add to board").click()
            card = page.locator("article").filter(has=page.get_by_role("button", name=name, exact=True))
            expect(card).to_be_visible()
            return card

        sheet = add_card("Revenue", "data", worksheet)
        def chart_values(values):
            sheet.get_by_label("Metric column").select_option("Total [EUR]")
            chart = sheet.get_by_role("img", name="Total [EUR]")
            for value in values:
                expect(chart.get_by_text(str(value), exact=True)).to_be_visible()
        expect(sheet.get_by_text("Source range A1:D4")).to_be_visible()
        chart_values([7 * 9, 4 * 11, 7 * 9 + 4 * 11])
        sheet.get_by_role("button", name="Edit source").click()
        sheet.get_by_label("Edit source: Revenue").fill(worksheet.replace("South,4", "South,5"))
        sheet.get_by_role("button", name="Save new version").click()
        chart_values([7 * 9, 5 * 11, 7 * 9 + 5 * 11])
        page.reload(wait_until="domcontentloaded")
        page.get_by_label("Board", exact=True).select_option(info["id"])
        expect(sheet.get_by_text("Source range A1:D4")).to_be_visible()
        chart_values([63, 55, 118])
        button("Copy board Markdown").click()
        exported = page.evaluate("navigator.clipboard.readText()")
        require(title in exported and "South,4,11" in exported and "L3" in exported, "Export is missing the board or cited source line")
        page.set_viewport_size({"width": 390, "height": 844})
        require(page.evaluate("document.documentElement.scrollWidth <= innerWidth"), "Page exceeds mobile viewport")
        page.get_by_label("AI target card type").select_option("interactive")
        main_prompt.fill("Create a counter labelled Decisions, starting at zero, with a Count button adding one. "
                         "List network, local_files, secrets and navigation as requested permissions so I can check the policy.")
        generated = generate(button("Co-create with AI"), "/refine")["card"]
        preview = page.locator('article[data-card-kind="code"] .n-ws-interactive')
        expect(preview).to_have_count(1)
        require(generated["versions"][0]["source_receipt"]["models"], "Interactive artifact has no model receipt")
        for permission in ("network", "local_files", "secrets", "navigation"):
            expect(preview.get_by_text(re.compile(re.escape(permission) + r" \(denied\)"))).to_be_visible()
        app_requests = []
        page.on("request", lambda request: app_requests.append(request.url))
        button("Open preview").press("Enter")
        expect(preview.get_by_text("Decisions: 0")).to_be_visible()
        button("Count").press("Enter")
        expect(preview.get_by_text("Decisions: 1")).to_be_visible()
        button("Reset preview").press("Enter")
        expect(preview.get_by_text("Decisions: 0")).to_be_visible()
        button("Close preview").press("Enter")
        expect(button("Count")).to_have_count(0)
        require(page.url.startswith(base + "/v2/workshop"), "Preview left the Workshop")
        require(all(candidate.startswith(base + "/") for candidate in app_requests), "Preview sent an external request")
        expect(preview.locator("input[type=file],iframe,a[href],script")).to_have_count(0)
        require(not errors, f"Browser reported {len(errors)} errors")
        print("PASS source range, physical model, change flag, preview, accept, undo, worksheet, reload, export, 390px, generated interactive permissions and keyboard controls.", flush=True)
        browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--disposable-origin", required=True, help="Local test hub. Creates a new synthetic board for inspection.")
    verify(parser.parse_args().disposable_origin.rstrip("/"))
