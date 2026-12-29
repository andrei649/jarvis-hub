import json
import os
import random
import re
import shutil
import string
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest
import yaml

from tests.platform_marks import file_browser_posix

ROOT = Path(__file__).resolve().parents[1]
LANDING = ROOT / "marketing" / "landing" / "index.html"
SHOT_LIST = ROOT / "marketing" / "landing" / "demo-shot-list.md"
README = ROOT / "marketing" / "landing" / "README.md"
ANNOUNCEMENT = ROOT / "docs" / "marketing" / "ANNOUNCEMENT.md"
TEASER = ROOT / "docs" / "marketing" / "TEASER_PACK.md"
DESIGN_BRIEF = ROOT / "docs" / "marketing" / "DESIGN_BRIEF.md"
RUNBOOK = ROOT / "docs" / "marketing" / "FOOTAGE_RUNBOOK.md"
FOOTAGE_RUNNER = ROOT / "scripts" / "hud_footage.mjs"
FOOTAGE_SPEC = ROOT / "frontend" / "e2e" / "footage.spec.ts"
FOOTAGE_HUB = ROOT / "frontend" / "e2e" / "support" / "footage_hub.py"
HUD_SRC = ROOT / "frontend" / "src"
STATUS = json.loads((ROOT / "project-status.json").read_text(encoding="utf-8"))

# The one address the page may leave its own folder for.
REPO_URL = "https://github.com/andrei649/jarvis-hub"
# Copy that states a number or a channel. All of it is pasted in public as it stands.
COUNTED = (LANDING, ANNOUNCEMENT, TEASER, DESIGN_BRIEF)
# Channels and products that were removed; none may be offered to a reader again.
REMOVED = ("discord", "slack", "whatsapp", "matrix", "ntfy", "worldview", "osint")
_WORDS = {"fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18}


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


class _Page(HTMLParser):
    """The page as a browser sees it: links, ids, loaded resources, and text per element."""

    VOID = {"meta", "br", "img", "link", "input", "hr", "source"}

    def __init__(self, html: str):
        super().__init__(convert_charrefs=True)
        self.links, self.ids, self.loads, self.tags = [], set(), [], []
        self.panels, self.metrics, self._open = [], [], []
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.tags.append(tag)
        if attrs.get("id"):
            self.ids.add(attrs["id"])
        if tag == "a":
            self.links.append(attrs.get("href"))
        self.loads += [(tag, name) for name in
                       ("src", "srcset", "poster", "data", "action", "background", "style")
                       if name in attrs]
        if tag in self.VOID:
            return
        classes = (attrs.get("class") or "").split()
        box = [] if {"hud-panel", "metric"} & set(classes) else None
        if box is not None:
            (self.panels if "hud-panel" in classes else self.metrics).append(box)
        self._open.append((tag, box))

    def handle_endtag(self, tag):
        while self._open and self._open.pop()[0] != tag:
            pass

    def handle_data(self, data):
        for _tag, box in self._open:
            if box is not None and data.strip():
                box.append(data.strip())


def _agent_claims(text: str) -> list[int]:
    """Every "N agents" / "N specialist agents" in *text*, digits or words, over line breaks."""
    text = re.sub(r"[\s>*]+", " ", text)
    found = re.findall(r"\b(\w+) (?:specialist )?agents\b", text, re.IGNORECASE)
    return [int(n) if n.isdigit() else _WORDS[n.lower()]
            for n in found if n.isdigit() or n.lower() in _WORDS]


def _channels() -> set[str]:
    """The channel adapters that ship, read from the code rather than listed again here.

    ``PackagedChannel`` carries the messenger of an extension that the owner adds; it is none by itself.
    """
    names = set()
    for path in (ROOT / "agents" / "core" / "channels").glob("*.py"):
        names |= set(re.findall(r"^class (\w+)Channel\(ChannelAdapter\)", _read(path), re.M))
    assert "Packaged" in names
    return {name.lower() for name in names - {"Packaged"}}


def _is_true_floor(claim: int, actual: int) -> bool:
    """"N+" is true while the product has at least N, and still says something above half of it.

    A floor, not the exact count: the counts move every day, and a page on somebody else's
    host does not move with them.
    """
    return claim <= actual < 2 * claim


def _active_agents() -> int:
    """The roster size the landing page is allowed to claim.

    Derived rather than hard-coded: this test guards *verified* copy, and a
    literal here just moves the staleness from the page into the test — the
    roster size changed and this assertion was the thing left behind.
    """
    data = yaml.safe_load(
        (ROOT / "agents" / "_system" / "agents.yaml").read_text(encoding="utf-8")
    ) or {}
    return sum(
        1 for c in (data.get("agents") or {}).values()
        if (c or {}).get("status", "active") == "active"
    )


def test_landing_page_is_self_contained_static_html():
    html = _read(LANDING)
    page = _Page(html)

    assert "<style>" in html
    # One plain link to the repository is the only address in the file; nothing is loaded.
    assert "http://" not in html.lower()
    assert html.lower().count("https://") == html.count(f'<a class="button primary" href="{REPO_URL}') == 1
    assert not re.search(r"""["'(=]\s*//""", html), "a protocol-relative address loads from outside"
    assert page.loads == []
    assert not {"script", "link", "iframe", "object", "embed", "img", "video", "audio", "source",
                "form", "base", "svg"} & set(page.tags)
    assert "@import" not in html.lower()
    assert "http-equiv" not in html.lower()
    assert "fetch(" not in html
    assert "xmlhttprequest" not in html.lower()
    assert "sendbeacon" not in html.lower()
    assert "url(" not in html.lower()


def test_every_link_works_when_the_page_is_hosted_alone():
    page = _Page(_read(LANDING))

    outside = [link for link in page.links if not link.startswith("#")]
    assert outside == [f"{REPO_URL}#readme"]
    assert not [link for link in page.links if link.startswith("../")]
    dead = [link for link in page.links if link.startswith("#") and link[1:] not in page.ids]
    assert dead == []
    # The installer clones the same repository, so the page and the product agree on its address.
    assert REPO_URL in _read(ROOT / "install.sh")


def test_the_agent_count_equals_project_status_everywhere_it_is_written():
    assert STATUS["active_agents"] == _active_agents()
    for path in COUNTED:
        claims = _agent_claims(_read(path))
        assert claims, f"{path.name} states no agent count"
        assert set(claims) == {STATUS["active_agents"]}, f"{path.name} claims {claims}"


def test_the_proof_strip_states_counts_the_product_has():
    metrics = {label: value for value, label in _Page(_read(LANDING)).metrics}

    assert metrics["specialist agents"] == str(STATUS["active_agents"])
    for label, actual in (("automated backend tests", STATUS["tests"]["backend"]),
                          ("HTTP routes", STATUS["routes"])):
        floor = re.fullmatch(r"([\d,]+)\+", metrics[label])
        assert floor, f"{label}: {metrics[label]!r} is not a floor"
        assert _is_true_floor(int(floor[1].replace(",", "")), actual), (label, metrics[label], actual)
    channels = _channels()
    named = next(label for label in metrics if label.startswith("channels"))
    assert metrics[named] == str(len(channels))
    assert set(re.findall(r"\w+", named.lower())) - {"channels", "and"} == channels
    assert len(metrics) == 5 and any(value == "$0" for value in metrics.values())


def test_the_announcement_and_design_brief_state_counts_the_product_has():
    for path in (ANNOUNCEMENT, DESIGN_BRIEF):
        text = _read(path)
        tests = re.findall(r"([\d,]+)\+ (?:automated |Python |backend )*tests", text)
        routes = re.findall(r"([\d,]+)\+ HTTP routes", text)
        assert tests and routes, path.name
        for claim in tests:
            assert _is_true_floor(int(claim.replace(",", "")), STATUS["tests"]["backend"]), (path.name, claim)
        for claim in routes:
            assert _is_true_floor(int(claim.replace(",", "")), STATUS["routes"]), (path.name, claim)
        assert "363" not in text
        assert f"{len(_channels())} channels" in text
    bench = yaml.safe_load(_read(ROOT / "agents" / "_system" / "agents.yaml"))["bench"]
    assert f"a bench of {len(bench)} more" in _read(ANNOUNCEMENT)


@pytest.mark.parametrize("path", [*COUNTED, SHOT_LIST, RUNBOOK], ids=lambda path: path.name)
def test_no_removed_channel_or_product_is_offered(path):
    text = _read(path).lower()
    assert [name for name in REMOVED if re.search(rf"\b{name}\b", text)] == []


def test_every_sample_card_on_the_page_says_it_is_an_example():
    """The two cards show made-up values, so each one says so itself, in visible text."""
    panels = _Page(_read(LANDING)).panels
    assert len(panels) == 2
    for text in panels:
        assert text[0].startswith("Example"), text


def _snippets(path: Path) -> list[str]:
    """*path* cut into the pieces a person copies: a paragraph, a list item, a table row, a
    block of the page, its description. Each is pasted alone, so each has to be true alone.
    """
    text = _read(path)
    if path.suffix == ".html":
        described = re.findall(r'name="description" content="([^"]+)"', text)
        pieces = re.split(r"</?(?:p|li|div|h\d|article|aside|footer)\b[^>]*>", text.split("<body>")[1])
        pieces = described + [re.sub(r"<[^>]+>", "", piece) for piece in pieces]
    else:
        text = re.sub(r"^> ?", "", text, flags=re.M)
        pieces = re.split(r"\n\s*\n|\n(?=\s*- |\s*\d+\. |\||#)", text)
    return [flat for piece in pieces if (flat := re.sub(r"[\s*]+", " ", piece).strip())]


# What a reader is promised, and the words that have to stand beside it in the same snippet.
CONDITIONAL_PROMISES = {
    "tamper evidence needs the key": (r"tamper", r"NERVA_AUDIT_KEY"),
    "living memory is opt-in": (r"living memory", r"opt-in|switch(?:ed)? (?:it |living memory )?on|turns them on"),
    "the brief needs a bot and the owner's chat": (r"brief each morning", r"Telegram.* which chat is yours"),
    "the approval card needs both too": (r"to approve on Telegram|approval card", r"which chat is yours"),
    "skill signatures are optional": (r"signed skills", r"you can require"),
}


@pytest.mark.parametrize("path", [*COUNTED, SHOT_LIST], ids=lambda path: path.name)
@pytest.mark.parametrize("promise", CONDITIONAL_PROMISES)
def test_a_snippet_pasted_alone_says_what_has_to_be_switched_on(path, promise):
    wanted, condition = CONDITIONAL_PROMISES[promise]
    snippets = _snippets(path)
    assert len(snippets) > 5
    assert [s for s in snippets if re.search(wanted, s, re.I) and not re.search(condition, s, re.I)] == []


# Copy a launch text is taken from. MOONSHOT.md is left out: it states the vision, not the product.
PUBLIC_COPY = sorted({
    *COUNTED, SHOT_LIST, RUNBOOK, ROOT / "README.md", ROOT / "GO_LIVE_PLAN.md", ROOT / "docs" / "BRAND_BOOK.md",
    ROOT / "docs" / "FEATURES.md", *(ROOT / "marketing").rglob("*.md"),
})
FEWER_QUESTIONS = re.compile(
    r"stops? (?:re-?)?asking|\bask(?:s|ing)? (?:you )?less|fewer (?:questions|approvals|interruptions)"
    r"|earn(?:s|ing)? (?:its )?autonomy|approve enough"
    r"|\blearns?\b.{0,30}\b(?:ask|asking|approvals?|interrupt\w*)\b", re.I)


def test_no_public_copy_promises_that_nerva_learns_to_ask_less():
    """Under no condition: the next test shows that the setting for it does not make it true."""
    broken = [(path.name, snippet[:160]) for path in PUBLIC_COPY for snippet in _snippets(path)
              if FEWER_QUESTIONS.search(snippet)]
    assert broken == []


def test_earned_autonomy_never_removes_an_approval_request():
    """Why the copy may not promise it. When the product changes, this fails and the copy may too."""
    from agents.core.autonomy.policy import ASK, AutonomyPolicy
    from agents.core.capability_manifests import ACTION_CAPABILITY_MANIFESTS

    def perfect(_kind):
        return {"total": 1000, "confidence": 0.99}

    asked = 0
    for mode in ("auto", "ask", "off"):
        shipped = AutonomyPolicy(mode=mode)
        earned = AutonomyPolicy(mode=mode, earned_autonomy_enabled=True, outcome_provider=perfect)
        for kind in ACTION_CAPABILITY_MANIFESTS:
            for payload in ({}, {"reversible": False}, {"amount": 10}, {"amount": 500}, {"blast_radius": 0.9}):
                for floor in (None, 0, 1, 2, 3):
                    action = {"kind": kind, **payload}
                    before = shipped.decide(action, tier_floor=floor).outcome
                    after = earned.decide(action, tier_floor=floor).outcome
                    assert (before == ASK) == (after == ASK), (mode, action, floor, before, after)
                    asked += before == ASK
    assert asked > 1000


def test_the_copy_conditions_match_the_defaults_that_ship():
    """What the conditions above lean on. When a default changes, the copy may change too."""
    from agents.core.llm.hybrid_router import CLOUD_ONLY_AGENTS, LOCAL_ONLY_AGENTS
    from agents.core.settings_db import DEFAULTS

    defaults = {(row["category"], row["key"]): row["value"] for row in DEFAULTS}
    assert defaults["autonomy", "owner_chat_id"] == ""
    assert defaults["cognition", "enabled"] is False
    # Without a key the chain proves integrity only (AuditLog.chain_status).
    env = _read(ROOT / ".env.example")
    assert re.search(r"^NERVA_AUDIT_KEY=$", env, re.M)
    assert re.search(r"^NERVA_REQUIRE_SIGNED_SKILLS=0$", env, re.M)
    for text in (re.sub(r"\s+", " ", _read(p)) for p in (LANDING, ANNOUNCEMENT)):
        assert "NERVA_AUDIT_KEY" in text
        # Not every agent runs without a cloud model, and three never use one.
        for name in CLOUD_ONLY_AGENTS | LOCAL_ONLY_AGENTS:
            assert name.capitalize() in text
        assert "never leaves your machine" not in text
    without_cloud = STATUS["active_agents"] - len(CLOUD_ONLY_AGENTS)
    assert f"{without_cloud} of them need no cloud model" in _read(TEASER)


def test_a_payment_waits_for_the_owner_and_one_over_the_caps_is_refused(tmp_path):
    from agents.core.payments import PENDING, PaymentBroker

    broker = PaymentBroker(path=str(tmp_path / "payments.json"))
    mandate = broker.create_mandate(["Shop"], per_payment_cap=50, total_cap=100)["id"]
    assert broker.request_payment(mandate, "Shop", 10)["payment"]["status"] == PENDING
    assert broker.request_payment(mandate, "Shop", 80) == {"ok": False, "reason": "over_per_payment_cap"}
    for text in (re.sub(r"\s+", " ", _read(p)) for p in (LANDING, ANNOUNCEMENT)):
        assert re.search(r"over your spending caps is refused", text)
        assert not re.search(r"except (?:for )?(?:a )?payments?\b", text)


def test_voice_is_offered_with_what_the_installer_does_not_add():
    for name in ("requirements.txt", "requirements-beta.txt"):
        assert not re.search(r"^(?:faster-whisper|edge-tts|kokoro|piper)", _read(ROOT / name), re.M | re.I)
    for text in (re.sub(r"\s+", " ", _read(p)) for p in (LANDING, ANNOUNCEMENT)):
        assert "Voice needs one more install: faster-whisper" in text
        assert "Piper and Kokoro speak on your machine" in text
        assert re.search(r"edge-tts[^.]* is a Microsoft cloud service", text)


OWNER_CHAT = 4242


class _Phone:
    """The Telegram channel as the hub drives it, delivering to a list."""

    name = "telegram"
    allowed_users: list = []

    def __init__(self):
        self.cards, self.messages, self.on_callback, self.on_card_callback = [], [], None, None

    async def send_card(self, chat_id, card):
        self.cards.append((chat_id, card))
        return True

    async def send(self, text, chat_id=None, **_kwargs):
        self.messages.append((chat_id, text))
        return True


def _buttons(card: dict) -> dict[str, str]:
    return {b["callback_data"]: b["text"] for row in card["reply_markup"]["inline_keyboard"] for b in row}


@pytest.fixture
def plain_place():
    """A folder named in plain words, like the recipe's own. A phone masks a path with a random name in
    it, such as this machine's temporary folder may have, and then does not offer to approve."""
    place = Path("/tmp").resolve() / ("nerva-take-" + "".join(random.choices(string.ascii_lowercase, k=8)))
    place.mkdir(mode=0o700)
    yield place
    shutil.rmtree(place)


def _held_sender(folder: Path) -> str:
    """What the Pairing page shows after the owner writes to a new bot from a private chat."""
    from agents.core.channels.pairing import SenderPairing

    pairing = SenderPairing(folder / "pairing.json")
    assert not pairing.gate_inbound("telegram", str(OWNER_CHAT))["allowed"]
    (held,) = pairing.list_senders()
    assert (held["status"], held["name"]) == ("pending", str(OWNER_CHAT))
    return held["name"]


@file_browser_posix
async def test_the_filmed_approval_runs_after_the_owner_signs_in_every_mode(plain_place, tmp_path, monkeypatch):
    """The footage runbook's section 6.3, step by step, on the hub's own queue and executor."""
    from starlette.requests import Request

    from agents.core import settings_db
    from agents.core.autonomy import mode as mode_module
    from agents.core.config import JarvisConfig
    from agents.core.orchestrator import Orchestrator
    from agents.core.routers import files

    recipe = _read(RUNBOOK).split("### §6.3")[1].split("\n## ")[0]
    assert "NERVA_FILE_BROWSER_DIRS" in recipe and "old-notes.txt" in recipe
    assert "approval mode to *Ask*" not in recipe
    assert "TELEGRAM_BOT_TOKEN" in recipe and "AUTONOMY_OWNER_CHAT_ID" in recipe

    folder = plain_place / "nerva-footage"
    folder.mkdir()
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))
    monkeypatch.delenv("JARVIS_FILE_BROWSER_DIRS", raising=False)
    monkeypatch.setenv("NERVA_FILE_BROWSER_DIRS", str(folder))
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)
    orch = Orchestrator(JarvisConfig())
    monkeypatch.setattr(files, "get_orch", lambda: orch)
    monkeypatch.setenv("AUTONOMY_OWNER_CHAT_ID", "")
    phone = _Phone()

    try:
        orch.load_runtime_settings()
        orch.autonomy_queue.initialize()
        orch.autonomy.executor = orch._autonomy.build_executor().execute      # as the hub does at boot
        orch.channels["telegram"] = phone
        # A bot alone delivers nothing: neither the card nor the morning brief has a chat to go to.
        orch._autonomy.wire()
        assert orch.autonomy.notifier is None
        assert await orch._scheduler.run_daily_digest("morning") == {"_scheduler_status": "failed"}
        # With the chat the recipe reads off the Pairing page, both arrive there.
        monkeypatch.setenv("AUTONOMY_OWNER_CHAT_ID", _held_sender(tmp_path))
        orch._autonomy.wire()
        assert await orch._scheduler.run_daily_digest("morning") is None
        assert [chat for chat, _text in phone.messages] == [OWNER_CHAT]
        # A perfect record and the setting on change nothing below: every delete still waits.
        orch.autonomy.policy.earned_autonomy_enabled = True
        orch.autonomy.policy.outcome_provider = lambda _kind: {"total": 1000, "confidence": 0.99}
        for number, approval_mode in enumerate(mode_module.MODES, 1):
            mode_module.set_global_mode(orch, approval_mode, actor="admin", surface="test")
            note = folder / "old-notes.txt"
            note.write_text("Notes from last spring\n", encoding="utf-8")
            here = Request({"type": "http", "method": "GET", "path": "/api/files/roots", "query_string": b"", "headers": [],
                            "client": ("127.0.0.1", 50000), "server": ("127.0.0.1", 8080), "scheme": "http"})
            root = json.loads((await files.files_roots(here)).body)["roots"][0]["id"]
            answer = await files.files_delete(files.FilesTargetBody(root=root, path=note.name))
            task_id = json.loads(answer.body)["pending"]
            await orch.autonomy.settle_pushes()
            chat, card = phone.cards[-1]
            assert (len(phone.cards), chat) == (number, OWNER_CHAT)
            buttons = _buttons(card)
            assert f"apc:{task_id}:s" in buttons and not [b for b in buttons if "accept" in b or ":a:" in b]
            assert buttons[f"apc:{task_id}:s"].endswith("Show the request") and "Show the request" in recipe   # the app's language
            await orch.autonomy.tick()
            assert orch.autonomy_queue.get(task_id).status == "blocked" and note.exists()

            if number == 1:      # the two taps on the phone; a stranger's decide nothing
                async def tap(data, who):
                    return await phone.on_card_callback(data, chat_id=who, user_id=who)

                assert await tap(f"apc:{task_id}:s", 77) == "Not applied." and phone.cards[-1][1] is card
                assert await tap(f"apc:{task_id}:s", OWNER_CHAT) == "Shown below."
                chat, request = phone.cards.pop()
                assert chat == OWNER_CHAT and note.name in request["text"]
                (approve,) = [data for data, label in _buttons(request).items() if label == "Approve once"]
                assert "Approve once" in recipe
                assert await tap(approve, 77) == "Not applied."
                assert orch.autonomy_queue.get(task_id).status == "blocked"
                assert await tap(approve, OWNER_CHAT) == "Approved, once."
            else:
                await orch.autonomy.apply_decision(task_id, "accept", "admin")
            await orch.autonomy.tick()
            done = orch.autonomy_queue.get(task_id)
            assert (done.status, note.exists()) == ("done", False), (approval_mode, done.result)
    finally:
        await orch.aclose()


def test_marketing_documents_link_only_to_files_that_exist():
    for path in (ANNOUNCEMENT, TEASER, DESIGN_BRIEF, RUNBOOK, SHOT_LIST, README):
        for target in re.findall(r"\]\(([^)#]+)[^)]*\)", _read(path)):
            if not target.startswith("https://"):
                assert (path.parent / target).exists(), f"{path.name} links to {target}"


def test_landing_page_uses_brand_tokens_and_verified_copy():
    html = _read(LANDING)
    required = [
        "--void: #04070E",
        "--ink: #EEF1F5",
        "--accent: #2BB8F0",
        "--green: #41F59B",
        "--amber: #FFB23F",
        "--red: #FF5A52",
        "--violet: #A78BFA",
        "Space Grotesk",
        "JetBrains Mono",
        "Nerva",
        "The AI that works while you sleep",
        "local-first personal AI operating system",
        f"{_active_agents()} specialist agents",
        "governed autonomy",
        "approval queue",
        "hash-chained audit log",
        "living memory",
        "$0/month",
    ]

    for needle in required:
        assert needle in html

    stale_claims = ("2,150", "2,400", "99% SP", "1,119-SP", "3,600+",
                    "Demo capture support", "demo-shot-list.md")
    for stale in stale_claims:
        assert stale not in html


# The one shot that acts. It crosses three pages, so it is not in the capture tool's list of pages.
ACTION = "approved-action"


def _filmed() -> dict[str, dict[str, str]]:
    """The page shots the capture tool records, read from its own list: clip id to title and page."""
    spec = _read(FOOTAGE_SPEC)
    listed = spec.split("const SHOTS")[1].split("\n];")[0]
    shots = {}
    for entry in re.split(r"\n  (?=\{ id: ')", listed)[1:]:
        shot_id = re.match(r"\{ id: '([\w-]+)'", entry)[1]
        way = re.search(r"query: '([^']+)', command: '[^']+', path: '([^']+)', area: '(\w+)', mode: '(\w+)'", entry)
        query, path, area, mode = way.groups() if way else ("", "/v2", "home", "cockpit")
        shots[shot_id] = {"title": re.search(r"title: '([^']+)'", entry)[1],
                          "query": query, "path": path, "area": area, "mode": mode}
    return shots


def _pages() -> tuple[dict[str, str], set[str]]:
    """The interface's own page names: mode id to label, and every area, page and panel label."""
    areas = _read(HUD_SRC / "nav" / "areas.ts")
    modes = dict(re.findall(r"\bmode\('(\w+)', '([^']+)'", areas))
    overview = set(re.findall(r"\bmode\('(\w+)', OVERVIEW\[0\]", areas))
    area_names = dict(re.findall(r"\bid: '(\w+)', en: '([^']+)'", areas))
    # An area whose first page is called "Overview" is known by the area's name.
    modes.update({mode: area_names[mode] for mode in overview if mode in area_names})
    panels = set(re.findall(r"\bpanel\('[\w-]+', '([^']+)'", areas))
    return modes, set(modes.values()) | set(area_names.values()) | panels


#: The pages with a register of their own, and the files that hold the words of what they show. A page that
#: app.tsx draws with one component is read from there.
WORDS_OF = {"Home": ("home/Home.tsx", "docket/strings.ts"), "Today": ("home/Home.tsx", "docket/strings.ts"),
            "Trust": ("pages/TrustOverview.tsx",)}


def _drawn(page: str) -> str:
    """The code that draws *page*, without its comments: the words the page can show."""
    if page in WORDS_OF:
        code = " ".join(_read(HUD_SRC / name) for name in WORDS_OF[page])
    else:
        app = _read(HUD_SRC / "app.tsx")
        (mode,) = [mode for mode, label in _pages()[0].items() if label == page] or [""]
        component = re.search(rf"case '{mode}': return <(\w+)", app)
        if component is None:
            return ""                    # a panel, or an area: nothing here says what it draws
        module = re.search(rf"const {component[1]} = lazy\(\(\) => import\('\./([\w/-]+)'\)", app)[1]
        code = _read(HUD_SRC / f"{module}.tsx")
        code = code[code.index(f"function {component[1]}("):].split("\n}")[0]
    return re.sub(r"/\*.*?\*/|(?:^|\s)//[^\n]*", " ", code, flags=re.S).casefold()


def _pages_in(sentence: str) -> list[str]:
    """The page names in *sentence*: the words in italics."""
    return re.findall(r"(?<!\*)\*([^*]+)\*(?!\*)", sentence)


def _not_on_its_page(sentence: str, pages: list[str]) -> list[str]:
    """What *sentence* quotes that none of *pages* draws."""
    drawn = [_drawn(page) for page in pages]
    return [words for words in re.findall(r'"([^"]+)"', sentence)
            if not any(words.casefold() in page for page in drawn)]


def _table(text: str, first: str) -> list[dict[str, str]]:
    """The rows of the Markdown table whose first column is called *first*, by column name."""
    lines = text[text.index(f"| {first} |"):].split("\n\n")[0].splitlines()
    cells = [[cell.strip() for cell in line.strip().strip("|").split("|")] for line in lines]
    return [dict(zip(cells[0], row, strict=True)) for row in cells[2:]]


def _script() -> list[dict[str, str]]:
    return _table(_read(TEASER).split("## 3.")[1].split("\n## ")[0], "Time")


def _clip(cell: str) -> str:
    return re.match(r"`([\w-]+)`", cell)[1]


def _on_screen() -> list[tuple[str, str, list[str]]]:
    """What the three guides say is on screen: (guide, the sentence, the pages it is about)."""
    section = _read(TEASER).split("## 6.")[1].split("\n\n> ")[0]
    return [
        *(("runbook", row["On screen"], _pages_in(row["Page"])) for row in _table(_read(RUNBOOK), "Clip")),
        *(("shot list", row["On screen"], _pages_in(row["Page"])) for row in _table(_read(SHOT_LIST), "Clip")),
        *(("script", row["On screen"], _pages_in(row["On screen"])) for row in _script()),
        *(("asset list", item, _pages_in(item)) for item in re.split(r"\n(?=\d+\. )", section)[1:]),
    ]


def test_every_guide_lists_exactly_the_shots_the_tool_records():
    filmed = _filmed()
    assert len(filmed) == 6
    assert f"id: '{ACTION}'" in _read(FOOTAGE_SPEC)
    runbook, shot_list = _table(_read(RUNBOOK), "Clip"), _table(_read(SHOT_LIST), "Clip")
    section = _read(TEASER).split("## 6.")[1]
    assert re.findall(r"^\d+\. `([\w-]+)`", section, re.M) == [*filmed, ACTION]
    modes, _names = _pages()
    for rows in (runbook, shot_list):
        *rows, action = rows
        assert (_clip(action["Clip"]), action["Page"]) == (ACTION, "*Files*, *Home*, *Trust*")
        assert [_clip(row["Clip"]) for row in rows] == list(filmed)
        for row in rows:
            shot = filmed[_clip(row["Clip"])]
            assert row["Page"].endswith(f"*{modes[shot['mode']]}*"), row
            assert shot["title"].startswith(modes[shot["mode"]]), shot
    for row in runbook[:-1]:
        shot = filmed[_clip(row["Clip"])]
        assert f"`{shot['path']}`" in row["Reached by"], row
        assert not shot["query"] or f"*{shot['query']}*" in row["Reached by"], row
    assert "Owner records the actual footage in M4" in _read(SHOT_LIST)
    assert "Demo mode must be clearly badged" in _read(SHOT_LIST)


def test_every_page_in_the_guides_exists_and_draws_what_they_quote():
    """In the "On screen" column a page name is in italics and what the page draws is in quotes."""
    _modes, names = _pages()
    sentences = _on_screen()
    assert len(sentences) == 7 + 7 + 9 + 7
    for guide, sentence, pages in sentences:
        assert {*pages, *_pages_in(sentence)} <= names, (guide, pages, sentence)
        assert _not_on_its_page(sentence, pages) == [], (guide, sentence)
    for old in ("cockpit", "neural mesh", "network brain", "ticker", "amber", "demo data", "dashboard"):
        for guide, sentence, _pages_named in sentences:
            assert old not in sentence.lower(), (guide, old)
    for path in (RUNBOOK, SHOT_LIST, TEASER, FOOTAGE_RUNNER):
        assert "DEMO DATA" not in _read(path), path.name
    notice = re.search(r"\bdemo: '(Demo sample on screen[^']+)'", _read(HUD_SRC / "frame" / "frame-strings.ts"))[1]
    assert notice in re.sub(r"\s+", " ", _read(RUNBOOK))


@pytest.mark.parametrize(("clip", "promise", "missing"), [
    ("governed-autonomy", '"Approval queue", "Morning brief", "Research queue" and "Chain intact"',
     ["Approval queue", "Research queue", "Chain intact"]),
    ("trust-center", '"Observer log" beside "The record", "Saved"', ["Observer log", "Saved"]),
    ("strict-local", 'the banner "Local-only space" and the "Daily digest"', ["Daily digest"]),
    ("morning-brief", '"Research queue" and "Autonomy mode"', ["Autonomy mode"]),
    ("hero", 'a card that "awaits your signature" and "Where work ran"', ["Where work ran"])])
def test_words_that_another_page_draws_are_no_proof_for_this_one(clip, promise, missing):
    for guide in (RUNBOOK, SHOT_LIST):
        (row,) = [row for row in _table(_read(guide), "Clip") if _clip(row["Clip"]) == clip]
        assert _not_on_its_page(promise, _pages_in(row["Page"])) == missing


def test_the_script_films_only_recorded_clips_or_says_by_hand():
    filmed = _filmed()
    rows = _script()
    assert [row["Time"][:4] for row in rows] == ["0:00", "0:04", "0:08", "0:16", "0:24", "0:32", "0:40", "0:48", "0:54"]
    modes, _names = _pages()
    seconds: dict[str, int] = {}
    for row in rows:
        if row["Take"] == "title card":
            continue
        clip, source = re.fullmatch(r"`([\w-]+)`, (live|demo)", row["Take"]).groups()
        page = "Home" if clip == ACTION else modes[filmed[clip]["mode"]]
        assert f"*{page}*" in row["On screen"], row
        assert source in _sources()[clip], row
        start, end = (int(t.split(":")[0]) * 60 + int(t.split(":")[1]) for t in row["Time"].split("–"))
        seconds[clip] = seconds.get(clip, 0) + end - start
    # The phone's buttons are those of the runbook's recipe, whose own test presses them.
    recipe = _read(RUNBOOK).split("### §6.3")[1].split("\n## ")[0]
    (phone,) = re.findall(r"\*\*The phone version of 0:24–0:32\*\*(.+?)\n\n", _read(TEASER), re.S)
    buttons = re.findall(r"\*\*([^*]+)\*\*", phone)
    assert buttons == ["Show the request", "Approve once"] and all(button in recipe for button in buttons)
    # The takes have to be long enough for the script.
    advised = int(re.search(r"--seconds (\d+)", _read(TEASER).split("## 3.")[1])[1])
    assert advised == max(seconds.values())


def _sources() -> dict[str, set[str]]:
    """The sources in which a clip shows what the guides say, read from the interface's code.

    A capability page is drawn on a real hub only when one of its keys is marked live
    (frame/ModePage.tsx), so a key that nothing marks means the page films as its empty state.
    """
    live = _read(HUD_SRC / "api" / "live.ts")
    keys = _read(HUD_SRC / "app.tsx").split("export const MODE_LIVE_KEYS")[1].split("};")[0]
    keys += live.split("export const PREVIEW_MODE_LIVE_KEYS")[1].split("};")[0]
    by_mode = {mode: re.findall(r"'(\w+)'", listed) for mode, listed in re.findall(r"(\w+): \[([^\]]+)\]", keys)}
    marked = set(re.findall(r"\bmark\('(\w+)'\)", live))
    trust = _read(HUD_SRC / "pages" / "TrustOverview.tsx")
    assert "if (demo) { mark = 'idle'; word = s.chainDemo; line = s.demoLine; }" in trust
    assert "{demo ? <p className=\"n-pgnote\">{s.whereDemo}</p>" in trust
    # The hub answers the brief as one text and the observer as counts; the page wants lists.
    assert "arr(brief, 'items', 'brief')" in live and "arr(obs, 'events', 'log', 'recent')" in live
    # The knowledge page has no real research queue or digest: a real hub fills only "Saved".
    knowledge = live.split("function kgToKnowledge")[1].split("\n}")[0]
    assert "queue: []," in knowledge and "digest: []," in knowledge
    sources = {}
    for clip, shot in _filmed().items():
        if shot["mode"] == "trust":
            sources[clip] = {"live"}
        elif shot["mode"] in ("autonomy", "knowledge") or not set(by_mode.get(shot["mode"], marked)) & marked:
            sources[clip] = {"demo"}
        else:
            sources[clip] = {"live", "demo"}
    # The demo sample cannot be signed, and the tool refuses to film the action from it.
    assert "demo: 'Demo sample — signing is disabled.'" in _read(HUD_SRC / "docket" / "strings.ts")
    sources[ACTION] = {"live"}
    return sources


def test_the_guides_name_the_source_in_which_a_clip_shows_what_they_promise():
    expected = _sources()
    assert expected == {"hero": {"live", "demo"}, "trust-center": {"live"}, "governed-autonomy": {"demo"},
                        "morning-brief": {"demo"}, "strict-local": {"demo"}, "agents": {"live", "demo"},
                        ACTION: {"live"}}
    for path in (RUNBOOK, SHOT_LIST):
        for row in _table(_read(path), "Clip"):
            assert set(row["Source"].split(" or ")) == expected[_clip(row["Clip"])], (path.name, row)


async def test_a_real_hub_answers_neither_a_brief_nor_an_observer_list_to_the_autonomy_page(tmp_path, monkeypatch):
    """Why the autonomy clip needs the demo source. When the hub answers lists, this fails."""
    from types import SimpleNamespace

    from agents.core.autonomy.observer import ProactiveObserver
    from agents.core.autonomy.queue import TaskQueue
    from agents.core.routers import autonomy as router

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    queue = TaskQueue(str(tmp_path / "queue.db"))
    queue.initialize()
    orch = SimpleNamespace(autonomy_queue=queue, observer=ProactiveObserver(None, probes=[]),
                           get_setting=lambda _key, default=None: default)
    monkeypatch.setattr(router, "get_orch", lambda: orch)
    try:
        brief = json.loads((await router.autonomy_brief()).body)
        observer = json.loads((await router.autonomy_observer_status()).body)
    finally:
        queue.close()
    assert brief["text"] and not {"items", "brief"} & set(brief)
    assert "probes" in observer and not {"events", "log", "recent"} & set(observer)


def test_landing_readme_documents_no_external_calls_contract():
    readme = _read(README)

    assert "Open `index.html` directly" in readme
    assert "No external scripts, stylesheets, fonts, images, or API calls" in readme
    assert "docs/marketing/TEASER_PACK.md" in readme
    assert "docs/BRAND_BOOK.md" in readme


def test_the_footage_runner_starts_playwright_without_npx(tmp_path):
    """On Windows `npx` is `npx.cmd`, which Node does not start without a shell."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    runner = tmp_path / "scripts" / "hud_footage.mjs"
    bundle = tmp_path / "agents" / "web" / "v2" / "index.html"
    cli = tmp_path / "frontend" / "node_modules" / "@playwright" / "test" / "cli.js"
    for path in (runner, bundle, cli):
        path.parent.mkdir(parents=True)
    shutil.copyfile(FOOTAGE_RUNNER, runner)
    bundle.write_text("<html></html>", encoding="utf-8")
    cli.write_text("console.log('ran', process.argv.slice(2).join(' '), process.env.FOOTAGE,"
                   " process.env.FOOTAGE_SOURCE); process.exit(7);\n", encoding="utf-8")
    env = {**os.environ, "PATH": str(tmp_path)}

    def film():
        return subprocess.run([node, str(runner), "--source", "demo", "--shot", "hero"], env=env,
                              capture_output=True, text=True, encoding="utf-8", timeout=60, check=False)

    done = film()
    assert "ran test --project=footage -g hero 1 demo" in done.stdout, done.stderr
    assert done.returncode == 7

    cli.unlink()
    missing = film()
    assert missing.returncode == 1
    assert "npm ci" in missing.stderr


def test_the_manifest_keeps_live_and_demo_clips_apart(tmp_path):
    """The guides film some clips live and some in demo, into one folder: each keeps its source."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    runner = tmp_path / "scripts" / "hud_footage.mjs"
    bundle = tmp_path / "agents" / "web" / "v2" / "index.html"
    cli = tmp_path / "frontend" / "node_modules" / "@playwright" / "test" / "cli.js"
    clips = tmp_path / "frontend" / "e2e" / "artifacts" / "footage"
    for path in (runner, bundle, cli, clips / "manifest.json"):
        path.parent.mkdir(parents=True)
    shutil.copyfile(FOOTAGE_RUNNER, runner)
    bundle.write_text("<html></html>", encoding="utf-8")
    cli.write_text("const id = process.argv[process.argv.indexOf('-g') + 1];\n"
                   "require('fs').writeFileSync(`e2e/artifacts/footage/${id}.json`, JSON.stringify("
                   "{ id, title: id, source: process.env.FOOTAGE_SOURCE, bytes: 2048 }));\n", encoding="utf-8")

    def film(shot, source):
        done = subprocess.run([node, str(runner), "--source", source, "--shot", shot], capture_output=True,
                              text=True, encoding="utf-8", timeout=60, check=False)
        assert done.returncode == 0, done.stderr
        return done.stdout, json.loads((clips / "manifest.json").read_text(encoding="utf-8"))

    said, manifest = film("trust-center", "live")
    assert manifest["source"] == "live" and "LIVE clips" in said
    said, manifest = film("strict-local", "demo")
    assert manifest["source"] == "mixed"
    assert {shot["id"]: shot["source"] for shot in manifest["shots"]} == {"trust-center": "live", "strict-local": "demo"}
    assert re.search(r"strict-local .*demo", said) and re.search(r"trust-center .*live", said)
    assert "These are DEMO clips" not in said and "These are LIVE clips" not in said
    assert "Demo sample on screen" in said


@pytest.fixture
def footage_run(tmp_path):
    """The real runner in a folder of its own, with a Playwright that notes how it was started."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    runner = tmp_path / "scripts" / "hud_footage.mjs"
    bundle = tmp_path / "agents" / "web" / "v2" / "index.html"
    cli = tmp_path / "frontend" / "node_modules" / "@playwright" / "test" / "cli.js"
    temp = tmp_path / "temp"
    for path in (runner, bundle, cli, temp / "x"):
        path.parent.mkdir(parents=True)
    shutil.copyfile(FOOTAGE_RUNNER, runner)
    bundle.write_text("<html></html>", encoding="utf-8")
    cli.write_text("""
        const fs = require('fs'); const run = process.env.FOOTAGE_RUN_DIR || null;
        const calls = fs.existsSync('../calls.json') ? JSON.parse(fs.readFileSync('../calls.json', 'utf8')) : [];
        calls.push({ args: process.argv.slice(2), source: process.env.FOOTAGE_SOURCE, run,
                     empty: run && fs.readdirSync(run).length === 0, port: process.env.E2E_PORT || null });
        fs.writeFileSync('../calls.json', JSON.stringify(calls));
        if (run) fs.writeFileSync(`${run}/left-behind.txt`, 'x');
        process.exit(run ? Number(process.env.FAKE_EXIT || 0) : 0);
        """, encoding="utf-8")
    env = {**os.environ, **dict.fromkeys(("TMPDIR", "TEMP", "TMP"), str(temp))}
    for name in ("FOOTAGE_RUN_DIR", "E2E_PORT"):
        env.pop(name, None)

    def film(*args, exits=0):
        (tmp_path / "calls.json").unlink(missing_ok=True)
        done = subprocess.run([node, str(runner), *args], env={**env, "FAKE_EXIT": str(exits)}, capture_output=True,
                              text=True, encoding="utf-8", timeout=60, check=False)
        calls = tmp_path / "calls.json"
        return done, json.loads(calls.read_text(encoding="utf-8")) if calls.exists() else [], list(temp.iterdir())

    return film


@pytest.mark.parametrize("exits", [0, 7])
def test_one_command_films_the_action_in_a_new_profile_that_is_gone_afterwards(footage_run, exits):
    done, calls, left = footage_run("--shot", ACTION, exits=exits)
    (call,) = calls
    assert call["args"] == ["test", "--project=footage", "-g", ACTION] and call["source"] == "live"
    assert call["empty"] is True and Path(call["run"]).name.startswith("nerva-footage-")
    assert int(call["port"]) > 1023
    assert not Path(call["run"]).exists() and left == []
    assert done.returncode == exits, done.stderr
    assert ("was not recorded this time" in done.stderr) is bool(exits)


def test_the_live_page_shots_never_get_a_profile_and_the_action_is_never_a_demo(footage_run):
    done, calls, _left = footage_run()
    assert [bool(call["run"]) for call in calls] == [False, True] and done.returncode == 0
    done, calls, _left = footage_run("--source", "demo")
    # The demo's own profile is tests/test_hud_footage_runner.py's; with this source nothing in it can act.
    assert [(bool(call["run"]), call["source"]) for call in calls] == [(True, "demo")] and done.returncode == 0
    done, calls, _left = footage_run("--source", "demo", "--shot", ACTION)
    assert (done.returncode, calls) == (2, []) and "no demo version" in done.stderr


def _footage_hub(monkeypatch):
    import importlib.util

    monkeypatch.syspath_prepend(str(ROOT))      # the module puts it there itself; this takes it back
    spec = importlib.util.spec_from_file_location("footage_hub", FOOTAGE_HUB)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_filmed_hub_inherits_only_what_the_operating_system_needs(tmp_path, monkeypatch):
    hub = _footage_hub(monkeypatch)
    hub.prepare(tmp_path)
    assert (tmp_path / hub.FOLDER / hub.NOTE).is_file()
    mine = {"PATH": "/bin", "JARVIS_HOME": "/mine", "NERVA_FILE_BROWSER_DIRS": "/mine", "NERVA_USER_TOKEN": "x",
            "OPENAI_API_KEY": "x", "TELEGRAM_BOT_TOKEN": "x", "AUTONOMY_OWNER_CHAT_ID": "1", "https_proxy": "http://p",
            "SOME_SERVICE_LOGIN": "x", "HOME": "/mine", "APPDATA": "/mine", "FOOTAGE_RUN_DIR": str(tmp_path)}
    env = hub.environment(tmp_path, 45000, mine)
    assert env["PATH"] == "/bin" and not {name for name in mine if mine[name] == env.get(name)} - {"PATH"}
    assert not {"OPENAI_API_KEY", "TELEGRAM_BOT_TOKEN", "https_proxy", "SOME_SERVICE_LOGIN"} & set(env)
    assert "/mine" not in env.values() and env["PYTHON_DOTENV_DISABLED"] == "1"
    assert env["JARVIS_HOST"] == "127.0.0.1" and env["JARVIS_STRICT_LOCAL"] == "1"
    assert env["NERVA_FILE_BROWSER_DIRS"] == str(tmp_path / hub.FOLDER)


def test_the_filmed_hub_uses_the_shipped_personas_and_schedules_not_the_checkouts_own(tmp_path, monkeypatch):
    from agents.core.agent import identity_path, soul_path_for
    from agents.core.heartbeat import HeartbeatScheduler

    hub = _footage_hub(monkeypatch)
    app, run = tmp_path / "app", tmp_path / "run"
    run.mkdir()
    beat = "---\nagent: {}\ncadence: every 1h\nenabled: {}\n---\nHello\n"
    for name, text in {"_identity/IDENTITY": "shipped", "friday/SOUL": "shipped",
                       "friday/HEARTBEAT": beat.format("friday", "false")}.items():
        shipped = app / "agents" / f"{name}.md"
        shipped.parent.mkdir(parents=True, exist_ok=True)
        shipped.write_text(text, encoding="utf-8")
        shipped.with_name(f"{shipped.stem}.local.md").write_text("mine", encoding="utf-8")
    (app / "agents" / "friday" / "HEARTBEAT.local.md").write_text(beat.format("friday", "true"), encoding="utf-8")
    # One of the owner's own, with no shipped file behind it.
    (app / "agents" / "mine").mkdir()
    (app / "agents" / "mine" / "HEARTBEAT.local.md").write_text(beat.format("mine", "true"), encoding="utf-8")
    monkeypatch.setattr(hub, "REPO", app)
    hub.prepare(run)
    monkeypatch.setenv("JARVIS_APP_ROOT", str(app))
    monkeypatch.setenv("JARVIS_USER_HOME", hub.environment(run, 45000, {})["JARVIS_USER_HOME"])
    assert soul_path_for("friday").read_text(encoding="utf-8") == "shipped"
    assert identity_path().read_text(encoding="utf-8") == "shipped"
    beats = HeartbeatScheduler(app / "agents")
    beats.load_all()
    assert beats._heartbeat_configs == {}


def test_the_filmed_hub_refuses_a_folder_that_holds_anything(tmp_path, monkeypatch):
    hub = _footage_hub(monkeypatch)
    kept = tmp_path / "mine.txt"
    kept.write_text("mine", encoding="utf-8")
    for wrong in (tmp_path, kept, tmp_path / "missing", Path("")):
        with pytest.raises(SystemExit, match="new, empty folder"):
            hub.prepare(wrong)
    assert [path.name for path in tmp_path.iterdir()] == ["mine.txt"]
