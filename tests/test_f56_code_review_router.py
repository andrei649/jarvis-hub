"""F56 (E04): FileScope-guarded local Git Diff, inline code review, and governed WriteBack PR draft."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from agents.core import worktrees, writeback_connectors
from agents.core.file_tools import FileScope
from agents.core.routers import code_review
from agents.core.writeback import WriteBackBroker
from tests.platform_marks import make_reparse_link


def _init_git_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    assert worktrees.run_git(repo_dir, "init", mutate=True).returncode == 0
    assert worktrees.run_git(repo_dir, "config", "user.email", "owner@nerva.local", mutate=True).returncode == 0
    assert worktrees.run_git(repo_dir, "config", "user.name", "Nerva Owner", mutate=True).returncode == 0
    (repo_dir / "app.py").write_text("def greet():\n    return 'hello'\n", encoding="utf-8")
    (repo_dir / "old.txt").write_text("remove me\n", encoding="utf-8")
    assert worktrees.run_git(repo_dir, "add", "app.py", "old.txt", mutate=True).returncode == 0
    assert worktrees.run_git(repo_dir, "commit", "-m", "initial", mutate=True).returncode == 0


@pytest.mark.asyncio
async def test_code_review_diff_parses_real_git_repo_and_blocks_filescope_and_ref_injection(
    monkeypatch,
    tmp_path,
):
    allowed_root = tmp_path / "allowed"
    repo_dir = allowed_root / "sample-repo"
    outside_dir = tmp_path / "outside-repo"
    _init_git_repo(repo_dir)
    _init_git_repo(outside_dir)

    (repo_dir / "app.py").write_text(
        "def greet(name: str = 'world'):\n    return f'hello {name}'\n",
        encoding="utf-8",
    )
    (repo_dir / "old.txt").unlink()
    (repo_dir / "staged_new.py").write_text("X = 42\n", encoding="utf-8")
    assert worktrees.run_git(repo_dir, "add", "staged_new.py", mutate=True).returncode == 0

    monkeypatch.setattr(code_review, "_file_scope", lambda: FileScope([allowed_root]))
    monkeypatch.setattr(code_review, "_store_root", lambda: tmp_path / "code_review_store")

    app = FastAPI()
    app.include_router(code_review.router)
    app.dependency_overrides[code_review.admin_guard] = lambda: None

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # Outside FileScope -> 403
        escaped = await client.get("/api/code-review/diff", params={"repo_path": str(outside_dir)})
        assert (escaped.status_code, escaped.json()["error"]) == (403, "file_scope_outside_scope")

        # Leading-dash git flag injection -> 400
        injected = await client.get(
            "/api/code-review/diff",
            params={"repo_path": str(repo_dir), "base_ref": "--output=/tmp/pwn"},
        )
        assert (injected.status_code, injected.json()["error"]) == (400, "invalid_git_ref")

        # Valid working-tree diff against HEAD
        diff_resp = await client.get("/api/code-review/diff", params={"repo_path": str(repo_dir)})
        assert diff_resp.status_code == 200
        payload = diff_resp.json()
        assert len(payload["head_sha"]) == 40
        by_path = {f["path"]: f for f in payload["files"]}
        assert "app.py" in by_path
        assert "old.txt" in by_path
        assert by_path["old.txt"]["status"] == "deleted"
        app_lines = by_path["app.py"]["hunks"][0]["lines"]
        assert any(ln["kind"] == "add" and ln["new_line"] == 1 for ln in app_lines)
        assert any(ln["kind"] == "del" and ln["old_line"] == 1 for ln in app_lines)

        # Staged diff
        staged_resp = await client.get(
            "/api/code-review/diff",
            params={"repo_path": str(repo_dir), "staged": "true"},
        )
        assert staged_resp.status_code == 200
        staged_paths = [f["path"] for f in staged_resp.json()["files"]]
        assert staged_paths == ["staged_new.py"]


@pytest.mark.asyncio
async def test_code_review_sessions_inline_comments_persist_and_route_pr_draft_via_writeback(
    monkeypatch,
    tmp_path,
):
    allowed_root = tmp_path / "allowed"
    repo_dir = allowed_root / "repo"
    _init_git_repo(repo_dir)
    (repo_dir / "app.py").write_text("def greet():\n    return 'updated'\n", encoding="utf-8")

    enqueued: list[dict] = []

    def fake_enqueue(agent, kind, title, **kwargs):
        enqueued.append({"agent": agent, "kind": kind, "title": title, **kwargs})
        return 701

    wb = WriteBackBroker(enqueue=fake_enqueue)
    monkeypatch.setattr(code_review, "get_orch", lambda: SimpleNamespace(writeback=wb))
    monkeypatch.setattr(code_review, "_file_scope", lambda: FileScope([allowed_root]))
    monkeypatch.setattr(code_review, "_store_root", lambda: tmp_path / "code_review_store")

    app = FastAPI()
    app.include_router(code_review.router)
    app.dependency_overrides[code_review.admin_guard] = lambda: None

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        created = await client.post(
            "/api/code-review/sessions",
            json={"title": "Review greeting refactor", "repo_path": str(repo_dir)},
        )
        assert created.status_code == 201
        review_id = created.json()["session"]["review_id"]

        c1 = await client.post(
            f"/api/code-review/sessions/{review_id}/comments",
            json={
                "file_path": "app.py",
                "side": "RIGHT",
                "line_number": 2,
                "body": "Add return type annotation",
                "severity": "suggestion",
            },
        )
        assert c1.status_code == 201
        comment_id = c1.json()["comment"]["comment_id"]

        c2 = await client.post(
            f"/api/code-review/sessions/{review_id}/comments",
            json={
                "file_path": "app.py",
                "side": "LEFT",
                "line_number": 2,
                "body": "Confirm callers expect new string",
                "severity": "warning",
            },
        )
        assert c2.status_code == 201

        patched = await client.patch(
            f"/api/code-review/sessions/{review_id}/comments/{comment_id}",
            json={"resolved": True},
        )
        assert patched.status_code == 200
        assert patched.json()["comment"]["resolved"] is True

        listed = await client.get("/api/code-review/sessions")
        assert listed.status_code == 200
        assert listed.json()["sessions"][0]["review_id"] == review_id
        assert len(listed.json()["sessions"][0]["comments"]) == 2

        draft_resp = await client.post(
            f"/api/code-review/sessions/{review_id}/pr-draft",
            json={
                "title": "feat: greeting update",
                "repo_slug": "andrei649/jarvis-hub",
                "head_branch": "feat/greet",
                "base_branch": "main",
                "enqueue_writeback": True,
            },
        )
        assert draft_resp.status_code == 200
        draft = draft_resp.json()["draft"]
        assert draft["unresolved_count"] == 1
        assert draft["resolved_count"] == 1
        assert "- [x] **SUGGESTION** `app.py` (RIGHT L2): Add return type annotation" in draft["markdown"]
        assert "- [ ] **WARNING** `app.py` (LEFT L2): Confirm callers expect new string" in draft["markdown"]
        assert draft["writeback"]["status"] == "queued"
        assert draft["writeback"]["task_id"] == 701
        assert len(enqueued) == 1
        assert enqueued[0]["kind"] == "writeback.github_pr.create_draft_pr"
        assert enqueued[0]["autonomy_level"] == "ask"


def test_writeback_connector_github_draft_pr_builder_enforces_draft_true_and_repo_slug():
    req = writeback_connectors.build_connector_request(
        "github_pr",
        "create_draft_pr",
        {
            "repo": "andrei649/jarvis-hub",
            "title": "feat: local code review",
            "head": "feat/f56",
            "base": "main",
            "body": "## Summary\nReady for review.",
        },
        {"token": "ghs_test_secret"},
    )
    assert req["method"] == "POST"
    assert req["url"] == "https://api.github.com/repos/andrei649/jarvis-hub/pulls"
    assert req["json"]["draft"] is True
    assert req["json"]["head"] == "feat/f56"
    with pytest.raises(ValueError, match="repo must be owner/name"):
        writeback_connectors.build_connector_request(
            "github_pr",
            "create_draft_pr",
            {"repo": "bad-slug", "title": "t", "head": "h", "base": "main"},
            {"token": "tok"},
        )


# ── which functions a diff changed, and which of them call each other (page-pr-lens) ──

SHOP_BEFORE = {
    "shop/tax.py": """RATE = 0.19


def tax(amount):
    return amount * RATE


def label():
    return "VAT"
""",
    "shop/cart.py": """from shop.tax import label, tax


def total(items):
    net = sum(items)
    return net + tax(net)


def discount(net):
    return net


class Cart:
    def __init__(self, items):
        self.items = items

    def pay(self):
        return discount(sum(self.items))

    def name(self):
        return label()
""",
    "notes.txt": "one\n",
}
SHOP_AFTER = {
    "shop/tax.py": SHOP_BEFORE["shop/tax.py"].replace("def tax(amount):\n    return amount * RATE",
                                                      "def tax(amount, rate=RATE):\n    return round(amount * rate, 2)"),
    "shop/cart.py": """from shop.tax import label, tax


def total(items, rate):
    net = sum(items)
    return net + tax(net, rate=rate)


class Cart:
    def __init__(self, items):
        self.items = items

    def pay(self):
        log(self.items)
        return total(self.items, 0.19)

    def name(self):
        return label()


def log(items):
    print(items)
""",
    "notes.txt": "two\n",
}
#: What a person draws for that change, in the words of the pr-lens graph document: the nodes
#: the change touches, the calls between them, and a delta on each.
SHOP_TRACE = {
    "nodes": [
        {"id": "tax", "file": "shop/tax.py", "kind": "function", "delta": "modified"},
        {"id": "total", "file": "shop/cart.py", "kind": "function", "delta": "modified"},
        {"id": "discount", "file": "shop/cart.py", "kind": "function", "delta": "removed"},
        {"id": "Cart.pay", "file": "shop/cart.py", "kind": "method", "delta": "modified"},
        {"id": "log", "file": "shop/cart.py", "kind": "function", "delta": "added"},
    ],
    "edges": [
        {"from": "total", "to": "tax", "delta": "modified"},
        {"from": "Cart.pay", "to": "total", "delta": "added"},
        {"from": "Cart.pay", "to": "log", "delta": "added"},
        {"from": "Cart.pay", "to": "discount", "delta": "removed"},
    ],
}


def _write(repo: Path, files: dict[str, str | None]) -> None:
    for name, text in files.items():
        path = repo / name
        if text is None:
            path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))


async def _review(monkeypatch, tmp_path, before, after, *, stage=False, staged=False) -> dict:
    """The review of *before* → *after*, asked for as the review screen asks for it."""
    repo = tmp_path / "allowed" / "repo"
    if not repo.exists():
        _init_git_repo(repo)
        _write(repo, before)
        assert worktrees.run_git(repo, "add", "-A", mutate=True).returncode == 0
        assert worktrees.run_git(repo, "commit", "-m", "before", mutate=True).returncode == 0
        _write(repo, after)
        if stage:
            assert worktrees.run_git(repo, "add", "-A", mutate=True).returncode == 0
    monkeypatch.setattr(code_review, "_file_scope", lambda: FileScope([tmp_path / "allowed"]))
    app = FastAPI()
    app.include_router(code_review.router)
    app.dependency_overrides[code_review.admin_guard] = lambda: None
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        reply = await client.get("/api/code-review/diff", params={"repo_path": str(repo), "staged": staged})
    assert reply.status_code == 200, reply.text
    return reply.json()


def _functions(payload: dict) -> dict[str, list[tuple[str, str]]]:
    return {f["path"]: [(r["qualname"], r["status"]) for r in f["functions"]]
            for f in payload["files"] if f["functions"] is not None}


def _flow(payload: dict) -> list[tuple[str, str, str]]:
    return [(r["from"]["qualname"], r["to"]["qualname"], r["status"]) for r in payload["data_flow"]]


async def test_a_review_names_the_changed_functions_and_calls_a_documented_trace_draws(monkeypatch, tmp_path):
    payload = await _review(monkeypatch, tmp_path, SHOP_BEFORE, SHOP_AFTER)
    drawn = {(n["file"], n["id"], n["kind"], n["delta"]) for n in SHOP_TRACE["nodes"]}
    listed = [(f["path"], r["qualname"], r["kind"], r["status"])
              for f in payload["files"] for r in f["functions"] or []]
    assert set(listed) == drawn and len(listed) == len(drawn)       # label, Cart and Cart.name are not there
    assert sorted(_flow(payload)) == sorted((e["from"], e["to"], e["delta"]) for e in SHOP_TRACE["edges"])

    # What goes along a call, and where it stands.
    calls = {(r["from"]["qualname"], r["to"]["qualname"]): r for r in payload["data_flow"]}
    assert calls["total", "tax"]["to"]["file"] == "shop/tax.py"
    assert calls["total", "tax"]["calls"] == [{"line": 6, "passes": ["net", "rate=rate"], "result_used": True}]
    assert calls["Cart.pay", "log"]["calls"] == [{"line": 14, "passes": ["self.items"], "result_used": False}]
    assert calls["Cart.pay", "discount"]["calls"][0]["line"] == 18                 # in the old version

    by_path = {f["path"]: f for f in payload["files"]}
    assert by_path["notes.txt"]["functions"] is None
    assert by_path["shop/tax.py"]["functions"][0]["old_line"] == 4
    assert by_path["shop/tax.py"]["outside_changed"] is False

    # The upstream page's own example uses the same four words for a delta.
    example = (Path(__file__).parents[1] / "agents/vendor/hermes/optional-skills/software-development/pr-lens"
               / "references/example.graph.json").read_text(encoding="utf-8")
    for status in ("added", "modified", "removed", "unchanged"):
        assert f'"delta": "{status}"' in example


async def test_an_unchanged_function_is_not_listed_when_git_draws_the_new_one_through_it(monkeypatch, tmp_path):
    before = "@route\ndef first():\n    return 1\n"
    added = "@route\ndef zero():\n    return 0\n"
    payload = await _review(monkeypatch, tmp_path, {"app.py": before}, {"app.py": added + before})
    lines = [(ln["kind"], ln["text"]) for h in payload["files"][0]["hunks"] for ln in h["lines"]]
    assert lines[-3:-1] == [("add", "@route"), ("context", "def first():")]   # a line of `first` is marked
    assert _functions(payload) == {"app.py": [("zero", "added")]}


async def test_staged_and_unstaged_reviews_name_the_functions_of_their_own_version(monkeypatch, tmp_path):
    before = "def one():\n    return 1\n\n\ndef two():\n    return 2\n"
    staged = before.replace("return 1", "return two()")
    await _review(monkeypatch, tmp_path, {"app.py": before}, {"app.py": staged}, stage=True)
    _write(tmp_path / "allowed" / "repo", {"app.py": staged.replace("return 2", "return 22")})
    index = await _review(monkeypatch, tmp_path, {}, {}, staged=True)
    assert _functions(index) == {"app.py": [("one", "modified")]} and _flow(index) == []
    tree = await _review(monkeypatch, tmp_path, {}, {})
    assert _functions(tree) == {"app.py": [("one", "modified"), ("two", "modified")]}
    assert _flow(tree) == [("one", "two", "added")]


async def test_a_file_that_cannot_be_read_says_why_and_the_others_are_still_listed(monkeypatch, tmp_path):
    payload = await _review(
        monkeypatch, tmp_path,
        {"good.py": "def a():\n    return 1\n", "bad.py": "def b():\n    return 1\n",
         "gone.py": "def c():\n    return 1\n", "flat.py": "X = 1\n"},
        {"good.py": "def a():\n    return 2\n", "bad.py": "def b(:\n    return 1\n", "gone.py": None,
         "flat.py": f"X = '{'x' * 100}'\n"})
    assert _functions(payload) == {"good.py": [("a", "modified")], "bad.py": [],
                                   "gone.py": [("c", "removed")], "flat.py": []}
    by_path = {f["path"]: f for f in payload["files"]}
    assert by_path["bad.py"]["unread"] == {"reason": "syntax_error", "side": "new", "line": 1}
    assert by_path["good.py"]["unread"] is None and by_path["flat.py"]["outside_changed"] is True

    monkeypatch.setattr(code_review, "MAX_SOURCE_BYTES", 200)
    small = await _review(monkeypatch, tmp_path, {}, {})
    assert {f["unread"]["reason"] for f in small["files"]} == {"too_large"} and small["data_flow"] == []


async def test_a_line_that_looks_like_a_header_or_a_name_with_a_space_loses_no_function(monkeypatch, tmp_path):
    before = 'def query():\n    return """\n-- old note\nselect 1\x0c\u2028\n"""\n\n\ndef after():\n    return 1\n'
    after = before.replace("-- old note\n", "").replace("return 1\n", "return query()\n")
    payload = await _review(monkeypatch, tmp_path, {"my tools/sql ă.py": before}, {"my tools/sql ă.py": after})
    assert _functions(payload) == {"my tools/sql ă.py": [("query", "modified"), ("after", "modified")]}
    assert _flow(payload) == [("after", "query", "added")]
    removed = [ln for h in payload["files"][0]["hunks"] for ln in h["lines"] if ln["kind"] == "del"]
    assert (removed[0]["text"], removed[0]["old_line"]) == ("-- old note", 3)
    assert payload["stats"]["deletions"] == 2


async def test_a_link_in_the_checkout_does_not_lead_the_review_to_a_file_outside_it(monkeypatch, tmp_path):
    (tmp_path / "private.py").write_text("def hidden():\n    return 'outside'\n", encoding="utf-8")
    await _review(monkeypatch, tmp_path, {"app.py": "def shown():\n    return 1\n"}, {"app.py": None})
    make_reparse_link(tmp_path / "allowed" / "repo" / "app.py", tmp_path / "private.py")
    payload = await _review(monkeypatch, tmp_path, {}, {})
    assert "hidden" not in str(payload["data_flow"]) + str([f["functions"] for f in payload["files"]])
    assert "'outside'" not in str(payload)


async def test_a_script_renamed_to_a_python_file_lists_only_the_function_that_changed(monkeypatch, tmp_path):
    before = "".join(f"def f{n}():\n    return {n}\n\n\n" for n in range(9))
    payload = await _review(monkeypatch, tmp_path, {"my tool": before},
                            {"my tool": None, "my tool.py": before.replace("return 3", "return 33")}, stage=True)
    assert [(f["path"], f["status"], f["additions"]) for f in payload["files"]] == [("my tool.py", "renamed", 1)]
    assert _functions(payload) == {"my tool.py": [("f3", "modified")]}
