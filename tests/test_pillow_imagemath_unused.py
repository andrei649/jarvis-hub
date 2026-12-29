"""Why the audit may ignore GHSA-rr9w-vmjp-9cg9: Nerva never reaches Pillow's ImageMath.

``.github/workflows/security.yml`` lets that one advisory pass because the crash is in an ImageMath
divide or modulo and nothing here calls it. This test keeps the reason true. The exception was accepted
for one Pillow. When a lockfile moves to another, the last check fails and says what to remove.
"""

import ast
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
ROOTS = ("agents", "apps", "deploy", "desktop", "docs", "frontend", "optional-skills", "scripts", "services", "skills",
         "training", ".claude")
SKIPPED_DIRS = {"node_modules", "__pycache__", "target", ".venv"}
MODULES = ("ImageMath", "_imagingmath")
ADVISORY = "GHSA-rr9w-vmjp-9cg9"
ACCEPTED_FOR = "13.0.0"
LOCKFILES = ("requirements.lock", "requirements-beta.lock")


def reaches_imagemath(source: str) -> bool:
    """Whether the code names the module: an import, an attribute, or a string handed to a loader.
    A comment or a docstring that only talks about it does not count."""
    if not any(name in source for name in MODULES):
        return False
    tree = ast.parse(source)
    prose = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)}
    for node in ast.walk(tree):
        names = []
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            names = [alias.name for alias in node.names] + [getattr(node, "module", None) or ""]
        elif isinstance(node, ast.Attribute):
            names = [node.attr]
        elif isinstance(node, ast.Name):
            names = [node.id]
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in prose:
            names = [node.value]
        if any(module in name for module in MODULES for name in names):
            return True
    return False


def python_files(root: Path, roots=ROOTS):
    yield from root.glob("*.py")
    pending = [root / name for name in roots if (root / name).is_dir()]
    while pending:
        for path in pending.pop().iterdir():
            if path.is_dir():
                if path.name not in SKIPPED_DIRS and not path.is_symlink():
                    pending.append(path)
            elif path.suffix in {".py", ".pyw"}:
                yield path


def test_no_product_script_or_app_file_reaches_imagemath():
    files = list(python_files(REPO))
    assert len(files) > 1000, "the scan no longer sees the product"
    found = [path.relative_to(REPO).as_posix() for path in files
             if reaches_imagemath(path.read_text(encoding="utf-8", errors="replace"))]
    assert found == [], ("these reach Pillow's ImageMath, so the exception for GHSA-rr9w-vmjp-9cg9 in "
                         ".github/workflows/security.yml is no longer true")


@pytest.mark.parametrize("line", [
    "import PIL.ImageMath",
    "import PIL.ImageMath as m",
    "from PIL import Image, ImageMath",
    "from PIL import ImageMath as calculator",
    "from PIL.ImageMath import lambda_eval",
    "from PIL import _imagingmath",
    "import importlib; importlib.import_module('PIL.ImageMath')",
    "import importlib; importlib.import_module('.ImageMath', 'PIL')",
    "__import__('PIL._imagingmath')",
    "import PIL; PIL.ImageMath.lambda_eval(None)",
    "import PIL; getattr(PIL, 'ImageMath')",
])
def test_every_way_of_reaching_it_is_seen(tmp_path, line):
    (tmp_path / "agents").mkdir()
    (tmp_path / "agents" / "new_effect.py").write_text(f"def effect():\n    {line}\n", encoding="utf-8")
    assert [path.name for path in python_files(tmp_path) if reaches_imagemath(path.read_text(encoding="utf-8"))] == ["new_effect.py"]


def test_talking_about_it_is_not_using_it():
    assert not reaches_imagemath('"""We do not use ImageMath."""\n# ImageMath stays unused\nvalue = 1\n')


def test_the_exception_and_its_reason_live_and_go_together():
    text = (REPO / ".github" / "workflows" / "security.yml").read_text(encoding="utf-8")
    assert "--ignore-vuln GHSA-rr9w-vmjp-9cg9" in text, "the exception is gone: remove this file too"
    assert "never calls ImageMath" in text


def exception_outlived(locks: dict[str, str], workflow: str) -> str:
    """What to do when a lockfile pins another Pillow than the one the exception was accepted for; "" while none does."""
    moved = []
    for name, text in locks.items():
        pins = re.findall(r"(?mi)^pillow==([^\s\\;]+)", text)
        if pins != [ACCEPTED_FOR]:
            moved.append(f"{name} pins pillow {', '.join(pins) or 'nowhere'}")
    if not moved or f"--ignore-vuln {ADVISORY}" not in workflow:
        return ""
    return (f"{'; '.join(moved)}, and the exception for {ADVISORY} was accepted for pillow {ACCEPTED_FOR} alone. "
            "Three things to do: (1) remove the exception and its comment from .github/workflows/security.yml, "
            f"(2) delete tests/test_pillow_imagemath_unused.py, (3) close the row \"Pillow advisory {ADVISORY}\" in BACKLOG.md. "
            "If pip-audit then still names the advisory, this release does not fix it: ask the owner about it again.")


def _locks() -> dict[str, str]:
    return {name: (REPO / name).read_text(encoding="utf-8") for name in LOCKFILES}


def _workflow() -> str:
    return (REPO / ".github" / "workflows" / "security.yml").read_text(encoding="utf-8")


def test_the_lockfiles_pin_the_pillow_that_the_exception_was_accepted_for():
    problem = exception_outlived(_locks(), _workflow())
    assert not problem, problem


@pytest.mark.parametrize("name", LOCKFILES)
@pytest.mark.parametrize("pinned", ["13.0.1", "13.1.0", "14.0.0", "12.9.0", "13.0.0.post1"])
def test_another_pillow_in_either_lockfile_ends_the_exception(name, pinned):
    locks = _locks()
    raised = {**locks, name: locks[name].replace(f"pillow=={ACCEPTED_FOR} ", f"pillow=={pinned} ")}
    assert raised != locks
    problem = exception_outlived(raised, _workflow())
    assert f"{name} pins pillow {pinned}" in problem
    for step in ("remove the exception and its comment from .github/workflows/security.yml",
                 "delete tests/test_pillow_imagemath_unused.py", "close the row"):
        assert step in problem


def test_a_lockfile_without_pillow_ends_it_too_and_a_removed_exception_is_over():
    locks = _locks()
    assert "pins pillow nowhere" in exception_outlived({**locks, LOCKFILES[0]: "httpx==1.0 \\\n"}, _workflow())
    assert exception_outlived({**locks, LOCKFILES[0]: "pillow==13.0.1 \\\n"}, "pip-audit -r requirements-beta.lock") == ""
