"""The npm locks keep every flagged package at or above its fixed version.

A lock is what `npm ci` installs, and one package can sit in it many times at
different depths. An update that moves the top copy and leaves a nested one
behind still installs the vulnerable code, so every copy is read here.

Offline: this reads the committed locks and asks no registry. The floors come
from the advisories named next to them; raise a floor when a new one is
published.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

REPAIR = "npm update --package-lock-only --ignore-scripts"

# The plugin's lock is vendored: a plugin update can bring the old copy back.
LOCKS = (
    "package-lock.json",
    "frontend/package-lock.json",
    "mobile/package-lock.json",
    ".claude/plugins/superpowers/tests/brainstorm-server/package-lock.json",
)

# First fixed release per major line. An older major than the first one listed
# has no fix; a newer major than the last one listed is not affected.
FIXED = {
    # GHSA-ghv9-86vm-4v8m, GHSA-m6qr-m48x-3xhh, GHSA-w3gc-668g-rf8f
    "cross-spawn": {6: (6, 0, 8), 7: (7, 1, 1)},
    # GHSA-37g9-w4hg-h9qr
    "ws": {5: (5, 2, 8), 6: (6, 2, 7), 7: (7, 5, 14), 8: (8, 23, 0)},
    # GHSA-6jpm-p5cq-9q44
    "terser": {4: (4, 8, 2), 5: (5, 51, 3)},
    # GHSA-rfgr-cjwv-66j6: the 7.x line is affected too, not only 6.x.
    "semver": {5: (5, 7, 3), 6: (6, 3, 2), 7: (7, 8, 6)},
    # GHSA-wp8c-jm64-5g84: the 7.x line is affected and has no fix.
    "parse5": {8: (8, 1, 1)},
}


def _version(text: str) -> tuple[int, int, int]:
    major, minor, patch = text.split(".")
    return int(major), int(minor), int(patch)


def _is_fixed(name: str, version: str) -> bool:
    parsed = _version(version)
    lines = FIXED[name]
    if parsed[0] > max(lines):
        return True
    return parsed[0] in lines and parsed >= lines[parsed[0]]


def _copies(packages: dict) -> list[tuple[str, str, dict]]:
    """Every installed copy of a listed package: (path, real name, entry)."""
    found = []
    for path, entry in packages.items():
        # An alias (`"x": "npm:ws@7"`) is installed as x and carries `name`.
        name = entry.get("name") or path.rpartition("node_modules/")[2]
        if path and name in FIXED:
            found.append((path, name, entry))
    return found


def _below_floor(packages: dict) -> list[str]:
    return [
        f"{path} {entry['version']}"
        for path, name, entry in _copies(packages)
        if not _is_fixed(name, entry["version"])
    ]


def _resolve(packages: dict, parent: str, name: str) -> dict | None:
    """The copy Node loads for `name` from `parent`: nearest node_modules up."""
    base = parent
    while True:
        entry = packages.get(f"{base}/node_modules/{name}" if base else f"node_modules/{name}")
        if entry or not base:
            return entry
        base = base.rpartition("node_modules/")[0].rstrip("/")


def _packages(lock: str) -> dict:
    return json.loads((ROOT / lock).read_text(encoding="utf-8"))["packages"]


def _require_fixed(lock: str, packages: dict) -> None:
    below = _below_floor(packages)
    names = sorted({name for _, name, entry in _copies(packages) if not _is_fixed(name, entry["version"])})
    assert not below, (
        f"{lock} installs a version with a published advisory. From the repository root run:\n"
        f"  cd {Path(lock).parent.as_posix()} && {REPAIR} {' '.join(names)}\n"
        "A copy that does not move needs a newer version of its parent. Copies found:\n  "
        + "\n  ".join(below)
    )


def _outside_range(packages: dict, overridden: frozenset[str] = frozenset()) -> list[str]:
    """Copies outside the range a parent declares, for plain caret ranges.

    Only `^7`, `^7.5` and `^7.5.3` are judged. `npm ci` checks every form; this
    covers the locks that no CI job installs.
    """
    outside = []
    for parent, entry in packages.items():
        for name in FIXED:
            wanted = (entry.get("dependencies") or {}).get(name)
            if name in overridden or not re.fullmatch(r"\^\d+(\.\d+){0,2}", wanted or ""):
                continue
            low = _version(".".join([*wanted[1:].split("."), "0", "0"][:3]))
            got = _version(_resolve(packages, parent, name)["version"])
            if got[0] != low[0] or got < low:
                outside.append(f"{parent} asks {name} {wanted}, gets {got}")
    return outside


def _overridden(lock: str) -> frozenset[str]:
    """Packages whose version the project sets itself, whatever a parent asks."""
    manifest = json.loads((ROOT / lock).with_name("package.json").read_text(encoding="utf-8"))
    names, pending = set(), [manifest.get("overrides") or {}]
    while pending:
        for key, value in pending.pop().items():
            # A key may carry a range (`ws@^7`) or nest overrides under a parent.
            names.add(key[:1] + key[1:].partition("@")[0])
            if isinstance(value, dict):
                pending.append(value)
    return frozenset(names)


@pytest.mark.parametrize("lock", LOCKS)
def test_no_copy_of_a_flagged_package_is_below_its_fixed_version(lock):
    _require_fixed(lock, _packages(lock))


def test_a_vulnerable_copy_fails_with_the_command_that_repairs_that_lock():
    packages = {
        "": {},
        "node_modules/ws": {"version": "7.5.11"},
        "node_modules/a/node_modules/ws": {"version": "7.5.11"},
        "node_modules/cross-spawn": {"version": "7.0.6"},
        "node_modules/semver": {"version": "7.8.6"},
    }
    with pytest.raises(AssertionError) as failure:
        _require_fixed("mobile/package-lock.json", packages)
    message = str(failure.value)
    assert "cd mobile && npm update --package-lock-only --ignore-scripts cross-spawn ws\n" in message
    assert "node_modules/a/node_modules/ws 7.5.11" in message


@pytest.mark.parametrize("lock", LOCKS)
def test_each_copy_is_downloaded_as_the_version_the_lock_names(lock):
    """A version edited without its URL would still install the old archive."""
    for path, name, entry in _copies(_packages(lock)):
        assert entry["resolved"] == (
            f"https://registry.npmjs.org/{name}/-/{name}-{entry['version']}.tgz"
        ), path
        assert entry["integrity"].startswith("sha512-"), path


@pytest.mark.parametrize("lock", LOCKS)
def test_each_parent_gets_a_version_inside_the_range_it_declares(lock):
    assert _outside_range(_packages(lock), _overridden(lock)) == []


@pytest.mark.parametrize(
    ("wanted", "version", "outside"),
    [
        ("^7.5.3", "7.8.6", False),
        ("^7", "7.8.6", False),
        ("^7.5.3", "6.3.2", True),
        ("^7.9.0", "7.8.6", True),
        # Forms this test does not judge: they must not fail a sound lock.
        ("~7.8.6", "7.8.6", False),
        (">=7", "7.8.6", False),
        ("7.x", "7.8.6", False),
        ("7.8.6", "7.8.6", False),
        ("*", "7.8.6", False),
        ("^6.3.2 || ^7.8.6", "7.8.6", False),
        ("^7.0.0-rc.1", "7.8.6", False),
    ],
)
def test_only_a_copy_outside_a_plain_caret_range_is_reported(wanted, version, outside):
    packages = {
        "": {},
        "node_modules/a": {"dependencies": {"semver": wanted}},
        "node_modules/semver": {"version": version},
    }
    assert len(_outside_range(packages)) == (1 if outside else 0)


def test_a_range_the_project_overrides_is_not_held_against_the_lock():
    packages = {
        "": {},
        "node_modules/a": {"dependencies": {"cross-spawn": "^6.0.0"}},
        "node_modules/cross-spawn": {"version": "7.1.2"},
    }
    assert len(_outside_range(packages)) == 1
    assert _outside_range(packages, frozenset({"cross-spawn"})) == []
    assert "cross-spawn" in _overridden("package-lock.json")


@pytest.mark.parametrize(
    ("name", "version", "fixed"),
    [
        ("cross-spawn", "7.0.6", False),
        ("cross-spawn", "7.1.0", False),
        ("cross-spawn", "7.1.1", True),
        ("cross-spawn", "8.0.0", True),
        ("ws", "7.5.11", False),
        ("ws", "8.21.0", False),
        ("ws", "8.23.0", True),
        ("terser", "5.51.2", False),
        ("terser", "3.17.0", False),
        ("semver", "6.3.1", False),
        ("semver", "7.8.5", False),
        ("parse5", "7.3.0", False),
        ("parse5", "8.1.0", False),
        ("parse5", "8.1.1", True),
        ("semver", "7.8.6", True),
    ],
)
def test_a_vulnerable_copy_is_reported_however_deep_or_renamed_it_is(name, version, fixed):
    packages = {
        "": {"name": "app", "version": "1.0.0"},
        f"node_modules/a/node_modules/@s/b/node_modules/{name}": {"version": version},
        "node_modules/renamed": {"name": name, "version": version},
    }
    assert len(_below_floor(packages)) == (0 if fixed else 2)
