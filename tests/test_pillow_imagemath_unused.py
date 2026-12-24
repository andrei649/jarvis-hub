"""Why the audit may ignore GHSA-rr9w-vmjp-9cg9: Nerva never reaches Pillow's ImageMath.

``.github/workflows/security.yml`` lets that one advisory pass because the crash is in an ImageMath
divide or modulo and nothing here calls it. This test keeps the reason true. When the lockfile moves
to a fixed Pillow, remove the exception and this file together.
"""

import ast
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
ROOTS = ("agents", "apps", "deploy", "desktop", "docs", "frontend", "optional-skills", "scripts", "services", "skills",
         "training", ".claude")
SKIPPED_DIRS = {"node_modules", "__pycache__", "target", ".venv"}
MODULES = ("ImageMath", "_imagingmath")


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
