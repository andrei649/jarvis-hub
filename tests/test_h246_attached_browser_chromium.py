"""H246 — an approved plan in a browser the owner attached, with the real program and a real Chromium.

Skipped without Playwright and Chrome, as ``test_browser_chromium_runtime.py`` is; ``h246-chromium-native.yml`` has both. Every refusal is
proven without them in ``test_h246_attached_browser.py``.
"""
from __future__ import annotations

import asyncio

import pytest

from tests.support.attached_browser import (
    ACCOUNT,
    NEEDS_CHROMIUM,
    attached_program,
    browser_hub,
    chromium_ready,
    fixture_chrome,
    sign_in_site,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.skipif(not chromium_ready(), reason=NEEDS_CHROMIUM)]


async def test_the_owner_signs_in_during_the_plan_and_it_goes_on_as_the_signed_in_visitor(tmp_path, monkeypatch):
    async with sign_in_site() as site, browser_hub(tmp_path, monkeypatch, site.origin) as hub:
        async with attached_program(hub, tmp_path) as program:
            asked = await hub.ask([
                {"action": "navigate", "url": site.origin + "/account"},
                {"action": "wait", "selector": "#balance", "timeout_ms": 5000},
                {"action": "extract", "selector": "#balance"},
            ], browser="work")
            running = await hub.accept(asked["task_id"])
            await hub.until(lambda: any("GET /sign-in" in line for line in site.seen), 20)
            await hub.owner("POST", f"{program.path}/takeover", {"ttl_s": 60})
            row = (await hub.browsers())[0]
            assert row["plan"]["state"] == "waiting_for_owner" and row["plan"]["task_id"] == asked["task_id"]
            await program.owner_signs_in(site)
            await hub.owner("POST", f"{program.path}/handback", {"note": "I signed in"})
            result = await running
            assert result["ok"] is True, (result, program.said)
            assert result["trace"][2]["result"]["text"] == ACCOUNT
            assert result["handback_notes"] == ["I signed in"]

            # A second plan finds the sign-in and the page: it need not navigate.
            result = await run(hub, [
                {"action": "type", "selector": "#note", "text": "hello"},
                {"action": "click", "selector": "#count"},
                {"action": "extract", "selector": "#count"},
                {"action": "snapshot"},
            ])
            assert result["ok"] is True, (result, program.said)
            assert result["trace"][2]["result"]["text"] == "counted"
            assert ACCOUNT in str(result["trace"][3]["result"]["elements"])
        assert program.process.returncode == 0, program.said
        assert "work is detached." in program.said and await hub.browsers() == []

        async with attached_program(hub, tmp_path) as program:      # its profile kept the sign-in
            result = await run(hub, [{"action": "navigate", "url": site.origin + "/account"},
                                     {"action": "extract", "selector": "#balance"}])
            assert result["ok"] is True and result["trace"][1]["result"]["text"] == ACCOUNT, (result, program.said)


async def run(hub, steps):
    asked = await hub.ask(steps, browser="work")
    assert asked["reason"] == "approval_required", asked
    return await (await hub.accept(asked["task_id"]))


async def test_a_page_of_another_site_or_a_stop_ends_the_plan_in_the_real_browser(tmp_path, monkeypatch):
    async with sign_in_site() as site, browser_hub(tmp_path, monkeypatch, site.origin) as hub, \
            attached_program(hub, tmp_path) as program:
        for steps in ([{"action": "navigate", "url": site.origin + "/leave"}, {"action": "click", "selector": "#out"}],
                      [{"action": "navigate", "url": site.origin + "/away"}]):
            result = await run(hub, [*steps, {"action": "extract", "selector": "body"}])
            assert (result["reason"], result.get("site")) == ("attached_browser_site_refused", "127.0.0.1"), result
            assert "words of another site" not in str(result)
        result = await run(hub, [{"action": "extract", "selector": "body"}])        # still on that page
        assert (result["reason"], result.get("site")) == ("attached_browser_site_refused", "127.0.0.1"), result
        result = await run(hub, [{"action": "navigate", "url": site.origin + "/frame"}, {
            "action": "extract", "selector": "#inner >> internal:control=enter-frame >> #foreign"}])
        assert result["reason"] == "attached_browser_step_failed" and "frame" in result["detail"], result

        # A click still looks for its button when the plan is stopped; the button that comes then is left alone.
        asked = await hub.ask([{"action": "navigate", "url": site.origin + "/sign-in"},
                               {"action": "click", "selector": "#late"}], browser="work")
        running = await hub.accept(asked["task_id"])
        await hub.until(lambda: "step: click" in program.said)
        await hub.owner("POST", f"{program.path}/plan/stop")
        assert (await running)["reason"] == "browser_plan_stopped"
        async with program.owner_at() as page:
            await page.evaluate("document.body.innerHTML = '<button id=late onclick=\"this.id = 1\">late</button>'")
            await hub.until(lambda: "took this step back" in program.said)
            assert await page.locator("#late").count() == 1

        # A confirm box is the owner's to answer, except on the page of a step that is under way.
        async with program.owner_at() as page:
            page.on("dialog", lambda box: box.accept() if box.message == "owner?" else None)
            assert await page.evaluate("confirm('owner?')") is True
            await page.evaluate("document.body.innerHTML = '<button id=ask onclick=\"this.textContent = confirm(1)\">?</button>'")
            result = await run(hub, [{"action": "click", "selector": "#ask"}, {"action": "extract", "selector": "#ask"}])
            assert result["ok"] is True and result["trace"][1]["result"]["text"] == "false", (result, program.said)
            await page.evaluate("setTimeout(() => confirm('nobody answers'))")
            result = await run(hub, [{"action": "extract", "selector": "#ask"}])
            assert result["ok"] is True, (result, program.said)


async def test_a_browser_the_owner_started_is_used_in_a_tab_of_its_own_and_stays_open(tmp_path, monkeypatch):
    async with sign_in_site() as site, browser_hub(tmp_path, monkeypatch, site.origin) as hub:
        folder = tmp_path / "owners-own"
        chrome = await asyncio.create_subprocess_exec(
            fixture_chrome(tmp_path), "--headless", f"--user-data-dir={folder}", "--no-first-run", "about:blank",
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL, start_new_session=True)
        try:
            port = await hub.until(lambda: (folder / "DevToolsActivePort").is_file()
                                   and (folder / "DevToolsActivePort").read_text().splitlines()[0])
            async with attached_program(hub, tmp_path, flags=("--cdp", f"http://127.0.0.1:{port}")) as program:
                result = await run(hub, [{"action": "navigate", "url": site.origin + "/leave"},
                                         {"action": "extract", "selector": "#out"}])
                assert result["ok"] is True and result["trace"][1]["result"]["text"] == "out", (result, program.said)
            assert program.process.returncode == 0 and chrome.returncode is None, program.said
        finally:
            chrome.terminate()
            await chrome.wait()
