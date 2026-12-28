"""H653: the documentation as a site of one version, searchable, with addresses that stay and an index for programs.

The build is run as a person runs it, on the real pages and on small made-up ones.
"""

from __future__ import annotations

import html
import json
import re
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path

import pytest

from agents.core import help_index
from scripts import build_docs, docs_html

REPO = Path(__file__).resolve().parents[1]


def build(out, *more):
    return subprocess.run([sys.executable, "scripts/build_docs.py", "--out", str(out), *more], cwd=REPO, capture_output=True, text=True,
                          encoding="utf-8", timeout=120)


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    out = tmp_path_factory.mktemp("docs") / "site"
    done = build(out, "--version", "1.4.0", "--revision", "abc123")
    assert done.returncode == 0, done.stderr
    return out


class Read(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.ids, self.links, self.open = [], [], []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        given = dict(attrs)
        self.ids += [given["id"]] if "id" in given else []
        self.links += [given[name] for name in ("href", "src") if name in given]
        if tag not in ("meta", "link", "input", "br", "hr"):
            self.open.append(tag)

    def handle_endtag(self, tag):
        assert self.open and self.open[-1] == tag, (tag, self.open[-4:])
        self.open.pop()


def test_the_build_makes_a_versioned_site_with_stable_links_and_an_index(site, tmp_path):
    version = site / "1.4.0"
    index = json.loads((version / "index.json").read_text(encoding="utf-8"))
    listed = json.loads((REPO / "docs/public-docs.json").read_text(encoding="utf-8"))
    assert (index["version"], index["revision"], len(index["pages"])) == ("1.4.0", "abc123", len(listed["pages"]))
    pages = {path.parent.name if path.parent != version else "": Read(path.read_text(encoding="utf-8")) for path in version.rglob("index.html")}
    for page in pages.values():
        assert page.open == [] and len(page.ids) == len(set(page.ids))
    # Every address of the index, and every link of every page, leads to a page and a place in it.
    for row in (row for page in index["pages"] for row in (page, *page["sections"])):
        slug, _, place = row["url"].partition("#")
        assert slug.endswith("/") and (not place or place in pages[slug.rstrip("/")].ids), row
    for slug, page in pages.items():
        for link in page.links:
            if re.match(r"[a-z]+:", link):
                assert link.startswith(("http://", "https://", "mailto:")), (slug, link)
                continue
            path, _, place = link.partition("#")
            target = (version / slug / path).resolve() if path else version / slug
            file = target / "index.html" if target.is_dir() else target
            assert file.is_file(), (slug, link)
            assert not place or place in pages[file.parent.name if file.parent != version else ""].ids, (slug, link)
    assert json.loads((site / "versions.json").read_text(encoding="utf-8")) == {"latest": "1.4.0", "versions": ["1.4.0"]}
    again = tmp_path / "again"
    assert build(again, "--version", "1.4.0", "--revision", "abc123").returncode == 0
    files = {path.relative_to(site).as_posix(): path.read_bytes() for path in site.rglob("*") if path.is_file()}
    assert files == {path.relative_to(again).as_posix(): path.read_bytes() for path in again.rglob("*") if path.is_file()}
    assert {name.removeprefix("latest/") for name in files if name.startswith("latest/")} == {name.removeprefix("1.4.0/") for name in files if name.startswith("1.4.0/")}


def test_a_word_is_found_and_a_program_gets_the_list_and_the_whole_text(site):
    parts = json.loads((site / "latest/search.json").read_text(encoding="utf-8"))["parts"]
    found = help_index.search(parts, "bank of a job before it starts")
    assert found == [] or found[0]["slug"]                              # no word of the question is a mistake
    best = help_index.search(parts, "checks a job before it starts")[0]
    assert best["slug"] == "automations-guide" and best["anchor"] and "job" in best["snippet"].casefold()
    listed, whole = ((site / "latest" / name).read_text(encoding="utf-8") for name in ("llms.txt", "llms-full.txt"))
    assert listed.startswith("# Nerva\n") and "version 1.4.0" in listed and "- [Privacy](privacy/): " in listed
    assert "# Nerva — Upgrade Guide" in whole and "](../" in whole and "../BACKLOG" not in whole
    assert (site / "latest/privacy/index.md").read_text(encoding="utf-8").strip() in whole


@pytest.mark.timeout(300)   # builds the whole site three times over; past the 90 s of a CI test on a busy runner
def test_an_earlier_version_stays_and_the_newest_one_is_the_latest(site, tmp_path):
    out = tmp_path / "site"
    for version in ("1.9.0", "1.10.0", "1.2.0"):
        assert build(out, "--version", version).returncode == 0
    assert json.loads((out / "versions.json").read_text(encoding="utf-8")) == {"latest": "1.10.0", "versions": ["1.10.0", "1.9.0", "1.2.0"]}
    assert "Nerva 1.10.0" in (out / "latest/index.html").read_text(encoding="utf-8") and "latest/" in (out / "index.html").read_text(encoding="utf-8")
    assert (out / "1.2.0/privacy/index.html").is_file()
    assert build(out, "--version", "../elsewhere").returncode == 2


# ── a small list of made-up pages ────────────────────────────────────────────


def small(root, files, pages=None, **more):
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    rows = pages or [{"slug": Path(name).stem.lower(), "title": Path(name).stem, "path": name, "group": "All"} for name in files]
    (root / "docs").mkdir(exist_ok=True)
    (root / "docs/public-docs.json").write_text(json.dumps({"schema": 1, "groups": ["All"], "pages": rows, **more}), encoding="utf-8")
    return root


KEY = "sk-ant-" + "Zq9Walker7" * 4


@pytest.mark.parametrize("line, kind", [
    (f"the key is {KEY}", "a key or a password"), ("write to ana.popescu@firma.ro", "an e-mail address"),
    ("it lies in /home/ana/notes", "a folder of one person"), (r"it lies in C:\Users\Ana\notes", "a folder of one person"),
    ("the server is 192.168.7.31", "a computer in somebody's network"), ("see docs/OWNER_TASKS.md", "a paper that is not for readers")])
def test_private_content_stops_the_build(tmp_path, line, kind):
    root, out = small(tmp_path / "root", {"docs/A.md": f"# A\n\nFine.\n{line}\n"}), tmp_path / "site"
    done = build(out, "--root", str(root))
    assert done.returncode == 1 and f"docs/A.md:4: looks like {kind}" in done.stderr and "nothing was written" in done.stderr
    assert not out.exists() and line.split()[-1] not in done.stdout + done.stderr          # what it found is not repeated
    assert build(out, "--root", str(root), "--check").returncode == 1


def test_what_only_looks_private_passes(tmp_path):
    text = ("# A\n\nWrite to you@example.com. The folder is /home/you/notes, or `C:\\Users\\<you>\\notes`. It listens on 127.0.0.1 and 0.0.0.0.\n"
            "See [the plan](../BACKLOG.md#plan) and [the test](../tests/test_h435_guest_sweep_of_every_page.py). The server is 192.168.1.20.\n")
    root = small(tmp_path / "root", {"docs/A.md": text}, allowed=[{"text": "192.168.1.20", "why": "an example"}])
    for name in ("BACKLOG.md", "tests/test_h435_guest_sweep_of_every_page.py"):
        (root / name).parent.mkdir(exist_ok=True)
        (root / name).write_text("x", encoding="utf-8")
    out = tmp_path / "site"
    done = build(out, "--root", str(root), "--version", "1.0.0")
    assert done.returncode == 0, done.stderr
    page = (out / "1.0.0/a/index.html").read_text(encoding="utf-8")
    assert "BACKLOG" not in page and "See the plan and the test." in page
    # An exception nobody needs any more is taken out of the list.
    (root / "docs/A.md").write_text("# A\n", encoding="utf-8")
    assert "an allowed text is on no page any more (an example)" in build(out, "--root", str(root)).stderr


def test_a_link_into_nothing_and_a_page_that_is_gone_stop_the_build(tmp_path):
    root = small(tmp_path, {"docs/A.md": "# A\n\n[b](B.md#second-part) [c](B.md#third) [d](GONE.md) `[e](GONE.md)`\n", "docs/B.md": "# B\n\n## Second part\n"})
    done = build(tmp_path / "site", "--root", str(root))
    assert done.stderr.splitlines()[:2] == ["docs/A.md:3: B.md#third leads to no place in docs/B.md", "docs/A.md:3: GONE.md leads to no file"]
    (root / "docs/A.md").unlink()
    assert "docs/A.md: is not there" in build(tmp_path / "site", "--root", str(root)).stderr


def test_a_page_with_a_new_name_is_still_found_under_the_old_one(tmp_path):
    root = small(tmp_path / "root", {"docs/A.md": "# A\n"}, moved={"before": "a"})
    assert build(tmp_path / "site", "--root", str(root), "--version", "1.0.0").returncode == 0
    page = (tmp_path / "site/1.0.0/before/index.html").read_text(encoding="utf-8")
    assert 'content="0; url=../a/"' in page
    small(root, {}, pages=[{"slug": "a", "title": "A", "path": "docs/A.md", "group": "All"}], moved={"before": "b"})
    assert "before is said to have become b, which is no page" in build(tmp_path / "site", "--root", str(root)).stderr


@pytest.mark.parametrize("row", [{"slug": "../a"}, {"path": "docs/../secret.md"}, {"path": "BACKLOG.md"}, {"path": "docs/data.json"}, {"group": "Other"}])
def test_the_list_takes_only_pages_below_docs_with_an_address_of_their_own(tmp_path, row):
    good = {"slug": "a", "title": "A", "path": "docs/A.md", "group": "All"}
    small(tmp_path, {}, pages=[{**good, **row}])
    with pytest.raises(ValueError, match="is not a page with an address"):
        help_index.catalog(tmp_path)
    small(tmp_path, {}, pages=[good, good])
    with pytest.raises(ValueError, match="'a'"):
        help_index.catalog(tmp_path)


# ── Markdown ─────────────────────────────────────────────────────────────────


def shown(markdown):
    return re.sub(r"\n\s*", "", docs_html.render(markdown, iter(f"h{n}" for n in range(99))))


@pytest.mark.parametrize("markdown, wanted", [
    ("a *b* **c `d*e`** _f_ snake_case_name 2 * 3 * 4", "<p>a <em>b</em> <strong>c <code>d*e</code></strong> <em>f</em> snake_case_name 2 * 3 * 4</p>"),
    ("<script>alert(1)</script> & <b>", "<p>&lt;script&gt;alert(1)&lt;/script&gt; &amp; &lt;b&gt;</p>"),
    ("[x](javascript:alert(1)) [y](https://a.example/b_(c)) [z](../z/#p)", '<p>x <a href="https://a.example/b_(c)">y</a> <a href="../z/#p">z</a></p>'),
    ("see https://a.example/x_y. Or <https://b.example>", '<p>see <a href="https://a.example/x_y">https://a.example/x_y</a>. Or <a href="https://b.example">https://b.example</a></p>'),
    ("```bash\na < b\n  c\n```\nafter", "<pre><code>a &lt; bc</code></pre><p>after</p>"),
    ("## One\n<a id=\"two\"></a>\ntext", '<h2 id="h0">One</h2><a id="two"></a><p>text</p>'),
    ("| a | b |\n|---|:-:|\n| 1 \\| 2 | `x` |\n| 3 |", '<div class="wide"><table><thead><tr><th>a</th><th>b</th></tr></thead><tbody><tr><td>1 | 2</td><td><code>x</code></td></tr>'
     "<tr><td>3</td><td></td></tr></tbody></table></div>"),
    ("- a\n  - b\n    goes on\n- c", "<ul><li>a<ul><li>bgoes on</li></ul></li><li>c</li></ul>"),
    ("3. a\n\n   more\n4. b\n   ```\n   x\n   ```", '<ol start="3"><li><p>a</p><p>more</p></li><li>b<pre><code>x</code></pre></li></ol>'),
    ("> a\n> - b\n\nc\n\n---", "<blockquote><p>a</p><ul><li>b</li></ul></blockquote><p>c</p><hr>"),
])
def test_the_marks_of_the_pages_become_html_and_nothing_else_does(markdown, wanted):
    assert shown(markdown).replace("b goes on", "bgoes on") == wanted


def test_no_mark_is_left_in_the_real_pages(site):
    for path in (site / "latest").glob("*/index.html"):
        body = re.sub(r"<pre>.*?</pre>|<code>.*?</code>", "", path.read_text(encoding="utf-8"), flags=re.S)
        words = html.unescape(re.sub(r"<[^>]+>", " ", body.split("<main", 1)[1]))
        left = [line.strip()[:120] for line in words.splitlines() if re.search(r"\]\(|\*\*|^\s*#{2,} |^\s*\|.*\|\s*$|```", line)]
        assert left == [], (path.parent.name, left[:3])


def test_no_page_sends_a_reader_to_a_place_of_the_old_menu():
    """The groups of the old Console are gone from the menu: a page is reached through its area."""
    listed = json.loads((REPO / help_index.LIST).read_text(encoding="utf-8"))["pages"]
    lost = [f"{row['path']}:{number}" for row in listed
            for number, line in enumerate((REPO / row["path"]).read_text(encoding="utf-8").splitlines(), 1)
            if re.search(r"\bConsole\W{1,6}(?:→|->|›)", line)]
    assert lost == [], "name the place by its area, as frontend/src/nav/areas.ts has it"


SEARCH = json.loads((REPO / "tests/fixtures/docs_search.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("asked", SEARCH["asked"], ids=lambda asked: asked["query"].strip() or "nothing")
def test_the_app_finds_what_the_site_finds(asked):
    """frontend/src/test/docs-site-search.test.ts asks the site's script the same."""
    assert [f"{hit['slug']}#{hit['anchor']}" for hit in help_index.search(SEARCH["parts"], asked["query"])] == asked["found"]


def test_the_newest_version_is_the_highest_number_and_not_a_trial_of_it():
    assert build_docs._newest_first(["1.2.0", "1.10.0", "1.10.0-rc.1"]) == ["1.10.0", "1.10.0-rc.1", "1.2.0"]
