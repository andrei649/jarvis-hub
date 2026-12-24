"""marketing/README.md's folder table may only name assets that exist (DRA-57).

The alpha-testing row used to advertise `jarvis-alpha-hook-vertical.mp4`, a video that is
owner-recorded and has never been in the repo, while hiding the assets that *are* there
(FAQ.md, screenshots/). Nothing else reads this file, so without this guard the index can
promise files again.
"""

import re
from pathlib import Path

from agents.core.memory.seed_graph import SEED_FACTS

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "marketing/README.md"


def _folder_table_rows() -> list[tuple[str, list[str]]]:
    """[(folder, [backticked tokens in the File column]), ...] from the folder table."""
    rows = []
    for line in README.read_text(encoding="utf-8").splitlines():
        match = re.match(r"^\|\s*\[`([^`]+)`\]\([^)]+\)\s*\|([^|]*)\|", line)
        if match:
            rows.append((match.group(1), re.findall(r"`([^`]+)`", match.group(2))))
    return rows


def test_every_file_named_in_the_folder_table_exists() -> None:
    rows = _folder_table_rows()
    assert len(rows) >= 6, rows
    for folder, tokens in rows:
        assert tokens, f"row for {folder} names no file"
        for token in tokens:
            target = ROOT / "marketing" / folder.rstrip("/") / token.rstrip("/")
            if token.endswith("/"):
                assert target.is_dir(), f"marketing/{folder}{token} named in marketing/README.md does not exist"
            else:
                assert target.is_file(), f"marketing/{folder}{token} named in marketing/README.md does not exist"


def test_alpha_testing_row_names_the_assets_that_are_actually_shipped() -> None:
    """The row must be *corrected*, not emptied — dropping the folder from the index would
    also make the first test pass."""
    rows = dict(_folder_table_rows())
    assert "alpha-testing/" in rows, "alpha-testing row disappeared from the index"
    tokens = set(rows["alpha-testing/"])
    assert {"INVITE_MESSAGE.md", "FAQ.md", "screenshots/"} <= tokens, tokens


def _first_screen() -> str:
    """What a visitor reads before the first rule of the project's README."""
    return (ROOT / "README.md").read_text(encoding="utf-8").split("\n---\n")[0]


def test_the_first_screen_of_the_readme_shows_the_product_and_says_that_it_is_demo_data() -> None:
    pictures = [(alt, link) for alt, link in re.findall(r"!\[([^\]]*)\]\(([^)]+)\)", _first_screen())
                if not link.startswith("http")]
    assert len(pictures) == 1, pictures
    alt, link = pictures[0]
    assert "demo data" in alt.lower() and "Today" in alt, alt
    assert link == "docs/brand/readme-hero.png"     # `node scripts/hud_footage.mjs --still` writes it there
    picture = (ROOT / link).read_bytes()
    assert picture[:8] == b"\x89PNG\r\n\x1a\n"
    width, height = (int.from_bytes(picture[at:at + 4], "big") for at in (16, 20))
    assert width >= 1400 and 1.3 < width / height < 2, (width, height)
    assert len(picture) < 1_000_000


def test_the_readme_keeps_the_todo_for_the_recording() -> None:
    assert "TODO(launch): demo GIF above the fold" in _first_screen()


def test_the_sample_on_the_filmed_home_page_names_no_real_client_and_no_real_person() -> None:
    """The picture and the demo clips are public, so what they show must be invented."""
    data = (ROOT / "frontend" / "src" / "data.ts").read_text(encoding="utf-8")
    docket = (ROOT / "frontend" / "src" / "docket" / "demo.ts").read_text(encoding="utf-8")
    home = "".join(re.search(rf"^const {name} = \[.+?^\];", data, re.S | re.M)[0] for name in ("SEED_MESSAGES", "CALENDAR"))
    assert "Northwind" in home and "Northwind" in docket
    real = {fact[1].split()[0]: fact[2] for fact in SEED_FACTS if fact[0] == "add_entity" and fact[2] != "City"}
    del real["Digitaholic"]     # the publisher, named in public
    assert set(real.values()) >= {"Person", "Organization"}
    for name, kind in real.items():
        assert not re.search(rf"\b{name}\b", home + docket), name
        assert kind != "Organization" or name not in data, name
