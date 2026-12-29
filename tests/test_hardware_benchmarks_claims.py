"""What the public pages say about hardware agrees with what the project knows.

Benchmarks (DRA-62, FB4): some rows of the table in HARDWARE_BENCHMARKS.md are measured, the others
read `— to measure —` because they need a card the owner does not have. README and COMPATIBILITY
must name both halves as the table has them today: neither a promise for every tier, nor a claim
that nothing is measured. When the owner fills a row, these tests ask for the sentence to follow.

Apple Silicon (FB1): a tester with a Mac reads one support statement in every current page. A page
is found by what it says: it names Apple Silicon or a MacBook, or a heading names macOS or a Mac.
A new guide found that way needs the statement; one that names a Mac only in its running text is not
found. Records and planning files are exempted by name.
"""

import re
import unicodedata
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
BENCH = REPO / "docs/HARDWARE_BENCHMARKS.md"
PLACEHOLDER = "— to measure —"
CLAIM_PAGES = ("README.md", "docs/COMPATIBILITY.md")

APPLE_EN = (
    "Apple Silicon (M-series) is supported. On macOS, CI runs only the parts that touch the system itself; "
    "the rest is checked by the community, and a report from a real run on an M-series Mac is still wanted."
)
APPLE_RO = (
    "Apple Silicon (seria M) e suportat. Pe macOS, CI rulează doar părțile care ating sistemul; "
    "restul e verificat de comunitate, și încă ne dorim un raport de la o rulare reală pe un Mac cu chip M."
)
# The pages a tester is sent to. They need the statement even if they stop naming the chips.
APPLE_PAGES = {
    "README.md",
    "docs/COMPATIBILITY.md",
    "docs/FAQ.md",
    "docs/FEATURES.md",
    "docs/INSTALL.md",
    "docs/USER_GUIDE.md",
    "marketing/alpha-testing/FAQ.md",
    "marketing/alpha-testing/INVITE_MESSAGE.md",
    "marketing/recruiting/2026-07-tester-call-ro.md",
}
# Not support pages: ledgers and plans the owner works from, a module description, and reply drafts
# written on a given day (a record of what was proposed then).
NOT_SUPPORT_PAGES = {
    "BACKLOG.md",
    "CHANGELOG.md",
    "docs/ARCHITECTURE.md",
    "docs/HERMES_CAPABILITIES.md",
    "docs/NERVA_2_ROADMAP.md",
    "docs/OWNER_TASKS.md",
    "marketing/alpha-testing/2026-07-10-fb-response-triage.md",
}
PAGE_GLOBS = ("*.md", "docs/*.md", "docs/business/*.md", "docs/features/**/*.md",
              "docs/launch/*.md", "docs/marketing/**/*.md", "marketing/**/*.md",
              "marketing/**/*.html")
NAMES_APPLE_SILICON = re.compile(
    r"apple silicon|\bm-series\b|\bseria m\b|\bchip m\b|\bapple m\d|\bm\d (?:mac|pro|max|ultra)\b"
    r"|\bmac\w* (?:\w+ )?m\d\b|\bmacbook\w*", re.I)
MAC_SECTION = re.compile(r"(?m)^(?:#{2,} |\*\*)(?:[^\n]{0,40}\b)?(?:macOS|Macs?)\b")
NAMES_A_MAC = re.compile(NAMES_APPLE_SILICON.pattern + r"|\bmac(?:os|book\w*|s|-ul\w*|-uri\w*)?\b",
                         re.I)
NAMES_ANOTHER_SYSTEM = re.compile(r"\b(?:windows|win|linux|ubuntu|debian)\b", re.I)
DENIAL = re.compile(
    r"\boutside (?:of )?(?:\w+ ){0,3}(?:support\w*|matrix)\b"
    r"|\bnot (?:yet |officially |currently |part of |on |in |listed )*(?:the |our )?(?:\w+ )?(?:supported|support|matrix)\b|\bunsupported\b|\bno (?:official )?support\b"
    r"|\bnot (?:work|run)\b|\bbest[- ]effort\b|\buntested\b|\bexperimental\b|\bplanned\b"
    r"|\b(?:nu|neaca) (?:\w+ ){0,3}(?:matrice\w*|suport\w*|merge)\b|\bnu e inca\b"
    r"|\bin afara\b|\bnesuportat\w*|\bnetestat\w*", re.I)


def _flat(rel: str) -> str:
    """The page as a reader sees it: one line, no emphasis marks, no quote or list prefixes."""
    text = (REPO / rel).read_text(encoding="utf-8")
    text = re.sub(r"(?m)^\s*(?:>\s?|[-*]\s+)+", "", text)
    return re.sub(r"\s+", " ", re.sub(r"[*`]", "", text))


def _plain(text: str) -> str:
    """Romanian letters without their marks: some of the copy is written without them."""
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def _blocks(rel: str) -> list[str]:
    """Paragraphs, list items, table rows and headings of a page, each on one line."""
    blocks, joins = [], False
    for raw in (REPO / rel).read_text(encoding="utf-8").splitlines():
        line = re.sub(r"[*`]", "", re.sub(r"^\s*(?:>\s?)+|\*\*", "", raw)).strip()
        heading = line.startswith("#")
        if line and joins and not heading and not re.match(r"\s*(?:[-*] |\d+\. |\|)", raw.lstrip("> ")):
            blocks[-1] += " " + line
        elif line:
            blocks.append(line)
        joins = bool(line) and not heading
    return blocks


def _current_pages() -> list[str]:
    found = {p.relative_to(REPO).as_posix() for glob in PAGE_GLOBS for p in REPO.glob(glob)}
    return sorted(found - NOT_SUPPORT_PAGES)


def _pages_for_a_mac_tester() -> list[str]:
    speaks = {rel for rel in _current_pages()
              if NAMES_APPLE_SILICON.search(text := (REPO / rel).read_text(encoding="utf-8"))
              or MAC_SECTION.search(text)}
    return sorted(speaks | APPLE_PAGES)


def _denials(blocks: list[str]) -> list[str]:
    """Sentences that put a Mac outside support, also when only the sentence before names it."""
    found = []
    for block in blocks:
        before = ""
        said = re.sub(r"n['\u2019]t\b", " not", _plain(block))     # "isn't supported" reads as "is not supported"
        for sentence in re.split(r"(?<=[.;!?|])\s+", said):
            about_a_mac = NAMES_A_MAC.search(sentence) or (
                NAMES_A_MAC.search(before) and not NAMES_ANOTHER_SYSTEM.search(sentence))
            if about_a_mac and DENIAL.search(sentence):
                found.append(sentence)
            before = sentence
    return found


def _unmeasured() -> bool:
    return PLACEHOLDER in BENCH.read_text(encoding="utf-8")


def _tiers() -> tuple[set[str], set[str]]:
    """(measured, still to measure) tiers of the throughput table; a tier needs all its rows."""
    rows = re.findall(r"(?m)^\| \*\*(\d+ GB|CPU-only)\*\*(.*)$", BENCH.read_text(encoding="utf-8"))
    waiting = {tier for tier, rest in rows if PLACEHOLDER in rest}
    return {tier for tier, _ in rows} - waiting, waiting


def _named(clause: str) -> set[str]:
    return {t if t == "CPU-only" else f"{t} GB" for t in re.findall(r"\d+|CPU-only", clause)}


def _marketing_pages() -> list[str]:
    folders = ("marketing/alpha-testing", "marketing/recruiting")
    pages = [p for folder in folders for p in sorted((REPO / folder).glob("*.md"))]
    return [rel for p in pages if (rel := p.relative_to(REPO).as_posix()) not in NOT_SUPPORT_PAGES]


def test_benchmarks_page_states_its_own_status_honestly() -> None:
    text = BENCH.read_text(encoding="utf-8")
    if _unmeasured():
        assert "awaiting measured runs" in text or "skeleton" in text.lower()


def test_no_doc_claims_measured_throughput_while_the_table_is_empty() -> None:
    if not _unmeasured():
        return  # the owner filled the table; the claim is true now
    for rel in CLAIM_PAGES:
        text = (REPO / rel).read_text(encoding="utf-8")
        for line in text.splitlines():
            if "HARDWARE_BENCHMARKS.md" not in line:
                continue
            lowered = line.lower()
            assert "measured tokens/sec per tier live in" not in lowered, rel
            assert "measured per-tier throughput:" not in lowered, rel


@pytest.mark.parametrize("rel", CLAIM_PAGES)
def test_no_page_says_nothing_is_measured_once_a_row_is(rel: str) -> None:
    measured, _ = _tiers()
    if not measured:
        return  # an empty table makes those sentences true again
    text = _flat(rel).lower()
    for stale in ("not measured yet", "still unfilled", "no numbers measured yet", "stays blank"):
        assert stale not in text, f"{rel} says {stale!r}, but {sorted(measured)} are measured"


@pytest.mark.parametrize("rel", CLAIM_PAGES)
def test_the_page_names_the_measured_and_the_unmeasured_tiers_of_the_table(rel: str) -> None:
    measured, waiting = _tiers()
    assert measured | waiting, "the throughput table was not found"
    said = re.search(r"[Tt]he ([^.;]+) rows are measured(?:[^.;]*; the ([^.;]+) rows are not)?",
                     _flat(rel))
    assert said, f"{rel} does not say which rows are measured"
    assert _named(said[1]) == measured, rel
    assert _named(said[2] or "") == waiting, rel


@pytest.mark.parametrize("rel", _pages_for_a_mac_tester())
def test_every_current_page_gives_a_mac_tester_the_same_support_statement(rel: str) -> None:
    text = _plain(_flat(rel))
    assert any(_plain(said) in text for said in (APPLE_EN, APPLE_RO)), rel


def test_the_sentence_about_ci_on_a_mac_is_the_one_the_workflows_make_true() -> None:
    """Some jobs run on macOS, each of one part that touches the system. The whole suite on a Mac, or no job
    there at all, needs another sentence."""
    on_a_mac = {path.name for path in (REPO / ".github/workflows").glob("*.yml")
                if re.search(r"\bmacos-(?:latest|\d+)", path.read_text(encoding="utf-8"))}
    assert on_a_mac and "CI runs only the parts that touch the system itself" in APPLE_EN
    assert "ci.yml" not in on_a_mac and all("native" in name for name in on_a_mac), on_a_mac


def test_the_support_matrix_lists_apple_silicon_and_no_page_for_testers_denies_it() -> None:
    row = next(line for line in (REPO / "docs/COMPATIBILITY.md").read_text(encoding="utf-8").splitlines()
               if line.startswith("| **OS (hub)**"))
    assert "Apple Silicon" in row.split("|")[2]
    pages = {*_pages_for_a_mac_tester(), *(p for p in _current_pages() if p.startswith("marketing/"))}
    denied = {rel: found for rel in sorted(pages) if (found := _denials(_blocks(rel)))}
    assert not denied


@pytest.mark.parametrize("said", [
    "Apple Silicon is outside the official support matrix.",
    "Linux / macOS (Apple Silicon not supported)",
    "macOS is not yet in the support matrix.",
    "Macs are unsupported for now.",
    "The matrix is Windows 11 / Linux / (macOS best-effort).",
    "An M-series Mac makes a good host. It is not part of the support matrix.",
    "Un Mac cu chip M e o gazdă foarte bună. Nu e încă în matricea oficială de suport alpha.",
    "macOS nu e suportat.",
    "Apple Silicon e în afara matricei.",
    "Apple Silicon isn't supported.",
    "macOS isn\u2019t in the support matrix.",
    "Macs aren't supported.",
    "Nerva doesn't run on a Mac.",
    "macOS support is experimental.",
    "Apple Silicon support is planned.",
])
def test_a_denial_is_recognised_in_the_usual_wordings(said: str) -> None:
    assert _denials([said])


@pytest.mark.parametrize("said", [
    APPLE_EN,
    APPLE_RO,
    "The CI matrix runs Ubuntu + Windows. Windows 10 is untested.",
    "Merge pe un Mac. Windows 10 nu e suportat.",
])
def test_the_statement_itself_is_no_denial(said: str) -> None:
    assert not _denials([said])


def test_the_tester_screening_asks_for_a_mac_as_well() -> None:
    pages = _marketing_pages()
    assert "marketing/alpha-testing/INVITE_MESSAGE.md" in pages
    for rel in pages:
        for found in re.finditer(r"(?:Windows|Win) 11\W[^.;?]*", _flat(rel)):
            if "Linux" in found[0]:
                assert "macOS" in found[0], f"{rel}: {found[0][:80]!r}"


def test_every_request_for_a_graphics_card_also_fits_a_mac_with_unified_memory() -> None:
    """An M-series Mac has no VRAM figure, so its owner could not answer the question."""
    asks = 0
    for rel in _marketing_pages():
        for block in _blocks(rel):
            card = re.search(r"\bGPU\b|\bVRAM\b|placa video", _plain(block))
            condition = re.search(r"\b8\b|\bAPI\b|\?", block)
            if block.startswith("#") or not (card and condition):
                continue
            asks += 1
            assert re.search(r"memorie unificata|unified memory", _plain(block)), f"{rel}: {block[:90]!r}"
    assert asks >= 8, "the screening text was not found"


# A page that answers "is 8 GB enough?": it names the size and says whether that works.
_EIGHT_GB = re.compile(r"\b8 ?GB\b", re.I)
_ANSWERS_WHETHER_IT_WORKS = re.compile(r"\butilizabil\w*|\brulezi bine\b|\be de ajuns\b|\busable\b|\bis enough\b|\bruns? (?:well|fine)\b", re.I)
_NOT_MEASURED = re.compile(r"\bnu e(?:ste)? (?:inca )?masurat\b|\bnot (?:yet )?(?:been )?measured\b", re.I)


def _answers_for_eight_gb() -> dict[str, list[str]]:
    """Each current page for testers with the blocks of its answer about an 8 GB card: a heading takes its text with it."""
    found = {}
    pages = {*_marketing_pages(), *(p for p in APPLE_PAGES if p.startswith("docs/")), "README.md"}
    for rel in sorted(pages):
        blocks = _blocks(rel)
        for at, block in enumerate(blocks):
            if _EIGHT_GB.search(block) and _ANSWERS_WHETHER_IT_WORKS.search(_plain(block)):
                found.setdefault(rel, []).append(" ".join(blocks[at:at + 2]) if block.startswith("#") else block)
    return found


def test_an_answer_for_an_8_gb_card_is_called_an_expectation_until_its_rows_are_filled() -> None:
    answers = _answers_for_eight_gb()
    assert {"marketing/alpha-testing/FAQ.md", "marketing/recruiting/2026-07-tester-call-ro.md"} <= set(answers)
    waiting = "8 GB" in _tiers()[1]
    for rel, said in answers.items():
        for answer in said:
            assert bool(_NOT_MEASURED.search(_plain(answer))) is waiting, (rel, answer)
            if waiting:
                assert "docs/HARDWARE_BENCHMARKS.md" in answer or "](HARDWARE_BENCHMARKS.md" in answer, (rel, answer)
                assert "scripts/bench_local_model.py --model" in answer, (rel, answer)


def test_the_second_table_marks_the_tiers_that_nobody_measured() -> None:
    table = BENCH.read_text(encoding="utf-8").split("\n## Local vs hybrid, per tier\n")[1].split("\n## ")[0]
    rows = re.findall(r"(?m)^\| (\d+)(?:\u2013(\d+))? GB\+?([^|]*)\|", table)
    assert [row[0] for row in rows] == ["8", "12", "24"]
    waiting = _tiers()[1]
    for low, high, mark in rows:
        unmeasured = bool({f"{low} GB", f"{high} GB"} & waiting)
        assert ("expected, not measured" in mark) is unmeasured, (low, mark)
