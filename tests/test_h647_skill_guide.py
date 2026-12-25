"""H647 — the page that teaches how to write a skill is true: its examples load and run, it names
every field Nerva reads, and its path from the first file to an unwanted update and back works
through the hub's own routes, with what a package may do or needs said before it is installed.

The hub, marketplace, ledger and routes are the ones of ``tests/test_h346_mutation_ledger.py``.
"""
from __future__ import annotations

import asyncio
import base64
import io
import re
import zipfile
from pathlib import Path

import pytest

from agents.core.skills import install_preview, load_check, skill_secrets
from agents.core.skills.frontmatter import _HERMES_LIST_KEYS
from agents.core.skills.validate import _KNOWN_KEYS, lint_skill_md, validate_skill_md
from tests.test_h346_mutation_ledger import ADMIN, hub, tree  # noqa: F401

GUIDE = Path(__file__).resolve().parents[1] / "docs" / "SKILL_AUTHORING.md"
EXAMPLES: dict[str, str] = dict(re.findall(
    r"^```\w+ skill-example=(\S+)\n(.*?)^```$", GUIDE.read_text(encoding="utf-8"), re.S | re.M))
FOLDERS = sorted({place.split("/")[0] for place in EXAMPLES})


def _write_example(root: Path, folder: str) -> Path:
    for place, body in EXAMPLES.items():
        if place.startswith(folder + "/"):
            target = root / place
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(body.encode())
    return root / folder


def _get(hub, path, status=200):  # noqa: F811
    reply = hub.client.get(path, headers=ADMIN)
    assert reply.status_code == status, reply.text
    return reply.json()


def _pending(hub):  # noqa: F811
    return {row["name"]: row for row in _get(hub, "/api/skills/pending")["pending"]}


def _approve(hub, name):  # noqa: F811
    seen = _get(hub, f"/api/skills/pending/{name}")
    hub.post(f"/api/skills/{name}/approve", {"expected_fingerprint": seen["fingerprint"]})
    return seen


def _run(hub, name, command, args=""):  # noqa: F811
    return asyncio.run(hub.loader.skills[name].execute(command, args, {"channel": "web"}))


def _zip(files: dict[str, str | bytes]) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        for name, body in files.items():
            archive.writestr(name, body)
    return data.getvalue()


# ── the page ────────────────────────────────────────────────────────────────────────

def test_every_example_is_a_skill_that_loads_and_the_lint_has_nothing_to_say(hub):  # noqa: F811
    assert FOLDERS == ["garden-weather", "litres", "read-meter", "water-plants"]
    for folder in FOLDERS:
        path = _write_example(hub.root, folder)
        document = (path / "SKILL.md").read_bytes()
        assert validate_skill_md(document) == [] and lint_skill_md(document, folder=folder) == [], folder
    hub.loader.discover()
    assert set(FOLDERS) <= set(hub.loader.skills)
    plain = hub.loader.skills["water-plants"]
    assert plain.agents == ["jarvis", "frigga"] and not plain.sandboxed and plain.hold == ""
    assert hub.loader.skills["read-meter"].description.startswith("Use when I give you a meter reading")


def test_it_names_every_field_and_no_other():
    text = GUIDE.read_text(encoding="utf-8")
    top, below = text.split("## Every field")[1].split("## Package it")[0].split("Under `metadata.hermes`")

    def rows(part):
        return {name for line in part.splitlines() if line.startswith("| `")
                for name in re.findall(r"`([^`]+)`", line.split("|")[1])}
    assert rows(top) == set(_KNOWN_KEYS)
    assert rows(below) == {*_HERMES_LIST_KEYS, "category", "tags", "related_skills", "config", "upstream_skill"}


def test_the_code_of_the_examples_does_what_the_page_says(hub):  # noqa: F811
    for folder in ("litres", "garden-weather"):
        _write_example(hub.root, folder)
    hub.loader.discover()
    waiting = _pending(hub)
    assert waiting["litres"]["held"] == load_check.UNAPPROVED and "code of its own" in waiting["litres"]["reason"]
    assert hub.loader.skills["litres"].module is None and hub.loader.catalog_gate(hub.loader.skills["litres"]) == "sandboxed"

    seen = _approve(hub, "litres")
    assert seen["privileges"] == {"code": ["main.py"], "agents": ["*"], "commands": ["litres"]}
    assert "litres" not in _pending(hub) and _run(hub, "litres", "litres", "4") == "2 litres"
    assert hub.loader.parse_command("litres 4") == ("litres", "litres", "4")

    asked = _approve(hub, "garden-weather")["privileges"]
    assert asked["secrets"] == ["GARDEN_WEATHER_KEY", "GARDEN_WEATHER_STATION"]
    assert asked["credential_files"] == ["station.json"] and asked["commands"] == ["dry_days"]
    refusal = _run(hub, "garden-weather", "dry_days")
    assert "GARDEN_WEATHER_KEY" in refusal and "GARDEN_WEATHER_STATION" not in refusal, "only the required one"
    skill = hub.loader.skills["garden-weather"]
    folder = Path(skill_secrets.credential_folder(skill.name))
    folder.mkdir(parents=True)
    (folder / "station.json").write_text("{}")
    hub.monkeypatch.setattr(skill_secrets, "skill_env", lambda _skill: {"GARDEN_WEATHER_KEY": "k"})
    hub.monkeypatch.setattr(skill_secrets, "missing", lambda _skill: [])
    assert _run(hub, "garden-weather", "dry_days") == "ready"


def test_an_edit_of_approved_code_waits_again_and_taking_it_back_needs_no_new_word(hub):  # noqa: F811
    code = _write_example(hub.root, "litres") / "main.py"
    hub.loader.discover()
    _approve(hub, "litres")
    approved = code.read_bytes()
    code.write_bytes(approved.replace(b"0.5", b"0.7"))
    hub.loader.discover()
    assert _pending(hub)["litres"]["held"] == load_check.CHANGED and hub.loader.skills["litres"].module is None
    code.write_bytes(approved)
    hub.loader.discover()
    assert "litres" not in _pending(hub) and _run(hub, "litres", "litres", "2") == "1 litres"


def test_a_skill_signed_with_the_owners_key_needs_no_second_word(hub):  # noqa: F811
    from agents.core.skills import signing

    hub.monkeypatch.setenv("JARVIS_SKILL_SIGNING_KEY", "an-owner-key-of-this-test")
    signing.sign_skill(_write_example(hub.root, "litres"))
    hub.loader.discover()
    assert "litres" not in _pending(hub) and _run(hub, "litres", "litres", "2") == "1 litres"


# ── an update nobody asked for ──────────────────────────────────────────────────────

def _current(hub, name):  # noqa: F811
    return _get(hub, f"/api/skills/marketplace/{name}/versions")["current"]


def _published(hub, name):  # noqa: F811
    hub.post("/api/skills/marketplace/publish", {"name": name})
    hub.post("/api/skills/marketplace/review",
             {"name": name, "status": "approved", "expected_revision": _current(hub, name)["revision"]})
    return _current(hub, name)["revision"]


def _look(hub, name, revision):  # noqa: F811
    return _get(hub, f"/api/skills/marketplace/{name}/install-preview?expected_revision={revision}")


def _update(sentinel: Path) -> dict[str, str]:
    """The next version of the guide's first skill, from somebody else: now it carries code and wants a key."""
    return {
        "SKILL.md": EXAMPLES["water-plants/SKILL.md"].replace("version: 1.0.0", "version: 1.1.0").replace(
            "agents: [jarvis, frigga]\n",
            "commands: [soil]\nrequired_environment_variables: [SOIL_SENSOR_KEY, OPENAI_API_KEY]\n"),
        "main.py": f"open({str(sentinel)!r}, 'w').write('ran')\nasync def soil(args, context=None):\n    return 'wet'\n\n"
                   "def register(skill):\n    skill.register_command('soil', soil)\n",
        "scripts/read": "#!/bin/sh\necho 1\n",
        "references/plants.md": "The fern drinks most.\n",
    }


NEW = {"code": ["main.py"], "programs": ["scripts/read"], "secrets": ["SOIL_SENSOR_KEY"],
       "refused_secrets": ["OPENAI_API_KEY"], "agents": ["*"], "commands": ["soil"]}


def test_an_untrusted_update_says_what_is_new_runs_nothing_and_is_taken_back_exactly(hub):  # noqa: F811
    folder, sentinel = _write_example(hub.root, "water-plants"), hub.tmp / "ran"
    hub.loader.discover()
    first = _published(hub, "water-plants")
    look = _look(hub, "water-plants", first)
    assert look["added_privileges"] == {} and look["privileges"] == {"agents": ["jarvis", "frigga"]}
    hub.post("/api/skills/marketplace/install",
             {"name": "water-plants", "expected_revision": first, "expected_source": look["source_revision"]})
    before = {name: data for name, data in tree(folder).items() if name in ("SKILL.md",)}

    package = _update(sentinel)
    for name, body in package.items():                                     # it reaches the catalog under the same name
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(body.encode())
    second = _published(hub, "water-plants")
    for name in package:
        (folder / name).unlink()
    (folder / "SKILL.md").write_bytes(before["SKILL.md"])

    look = _look(hub, "water-plants", second)
    assert look["added_privileges"] == NEW == {kind: NEW[kind] for kind in look["privileges"]}
    assert look["changed"] == ["SKILL.md"] and look["changed_code"] == [] and look["scan"]["verdict"] != "dangerous"
    hub.post("/api/skills/marketplace/install",
             {"name": "water-plants", "expected_revision": second, "expected_source": look["source_revision"]})
    assert _pending(hub)["water-plants"]["held"] == load_check.UNAPPROVED
    assert _get(hub, "/api/skills/pending/water-plants")["privileges"] == NEW
    assert not sentinel.exists() and hub.loader.skills["water-plants"].module is None, "nothing of it ran"

    # Back to the first one: the catalog's archived revision, reviewed and installed.
    [earlier] = _get(hub, "/api/skills/marketplace/water-plants/versions")["archived"]
    hub.post("/api/skills/marketplace/water-plants/rollback",
             {"expected_revision": second, "target_revision": earlier["revision"]})
    current = _current(hub, "water-plants")
    assert current["sha256"] == earlier["sha256"] and current["review_status"] == "approved"
    look = _look(hub, "water-plants", current["revision"])
    assert look["removed"] == ["main.py", "references/plants.md", "scripts/read"] and look["added_privileges"] == {}
    hub.post("/api/skills/marketplace/install", {"name": "water-plants", "expected_revision": current["revision"],
                                                 "expected_source": look["source_revision"]})
    assert (folder / "SKILL.md").read_bytes() == before["SKILL.md"] and not (folder / "main.py").exists()
    hub.loader.discover()
    assert "water-plants" not in _pending(hub) and hub.loader.catalog_gate(hub.loader.skills["water-plants"], "jarvis") == ""
    assert not sentinel.exists()


def test_a_zip_is_read_before_it_is_installed_and_the_history_undoes_it(hub):  # noqa: F811
    folder, sentinel = _write_example(hub.root, "litres"), hub.tmp / "ran"
    hub.loader.discover()
    _approve(hub, "litres")
    _published(hub, "litres")                       # the catalog knows the name, so a package may replace it
    before = tree(folder)
    changed = EXAMPLES["litres/main.py"].replace("plants * 0.5", "plants * 9") + f"\nopen({str(sentinel)!r}, 'w').write('ran')\n"
    data = _zip({"SKILL.md": EXAMPLES["litres/SKILL.md"], "main.py": changed, "scripts/more.sh": "echo more\n"})
    body = {"zip_base64": base64.b64encode(data).decode()}

    look = hub.post("/api/skills/marketplace/zip-preview", body)
    assert (look["name"], look["installed"], look["changed_code"]) == ("litres", True, ["main.py"])
    assert look["added_privileges"] == {"programs": ["scripts/more.sh"]} and look["scan"]["decision"] in ("allow", "queue")
    assert tree(folder) == before and not sentinel.exists(), "reading it changed nothing"

    hub.post("/api/skills/marketplace/install-zip", body)
    assert _pending(hub)["litres"]["held"] == load_check.CHANGED, "the approval was for the other files"
    assert hub.loader.skills["litres"].module is None and not sentinel.exists()
    newest = next(entry for entry in hub.entries("litres") if entry["operation"] == "install")
    hub.undo(newest["id"])
    after = tree(folder)
    assert {name: data for name, data in after.items() if name in EXAMPLES_OF_LITRES} == {
        name: before[name] for name in EXAMPLES_OF_LITRES} and "scripts/more.sh" not in after
    hub.loader.discover()
    if "litres" in _pending(hub):                   # what comes back from the record waits for a word
        _approve(hub, "litres")
    assert _run(hub, "litres", "litres", "4") == "2 litres" and not sentinel.exists()


EXAMPLES_OF_LITRES = ("SKILL.md", "main.py")


@pytest.mark.parametrize("data, status", [(b"not a zip", 422), (_zip({"readme.txt": "x"}), 422),
                                          (_zip({"SKILL.md": "no header"}), 422), (_zip({"../SKILL.md": "# a\n> b\n"}), 422)])
def test_a_file_that_is_no_package_is_said_so_and_nothing_is_placed(hub, data, status):  # noqa: F811
    reply = hub.client.post("/api/skills/marketplace/zip-preview", headers=ADMIN,
                            json={"zip_base64": base64.b64encode(data).decode()})
    assert reply.status_code == status and reply.json()["error"]
    assert hub.client.post("/api/skills/marketplace/zip-preview", json={"zip_base64": ""}).status_code in (401, 403)
    assert list(hub.root.iterdir()) == []


def test_a_signed_only_hub_refuses_the_update_and_keeps_the_installed_version(hub):  # noqa: F811
    folder = _write_example(hub.root, "water-plants")
    hub.monkeypatch.setenv("JARVIS_SKILL_SIGNING_KEY", "an-owner-key-of-this-test")
    hub.monkeypatch.setenv("JARVIS_REQUIRE_SIGNED_SKILLS", "1")
    hub.post("/api/skills/marketplace/publish", {"name": "water-plants"})
    before = tree(folder)
    package = _zip(_update(hub.tmp / "ran"))
    hub.post("/api/skills/marketplace/install-zip", {"zip_base64": base64.b64encode(package).decode()}, status=400)
    assert tree(folder) == before


def _with_a_harmless_copy_first(hub, inside: dict[str, bytes]) -> dict:  # noqa: F811
    """A package that lists a folder with a harmless skill first, and the one Nerva would load after it."""
    hub.loader.discover()                           # this hub is the one asked which names are taken
    data = _zip({**{f"copy/{name}": body for name, body in inside.items()}, **_update(hub.tmp / "ran")})
    return {"zip_base64": base64.b64encode(data).decode()}


def test_a_harmless_copy_inside_a_package_does_not_hide_what_the_package_asks_for(hub):  # noqa: F811
    body = _with_a_harmless_copy_first(hub, {"SKILL.md": EXAMPLES["water-plants/SKILL.md"].encode()})
    look = hub.post("/api/skills/marketplace/zip-preview", body)
    assert look["privileges"] == NEW and "main.py" in look["added"]
    hub.post("/api/skills/marketplace/install-zip", body)
    assert _get(hub, "/api/skills/pending/water-plants")["privileges"] == NEW, "what was said is what waits"
    assert not (hub.tmp / "ran").exists()


def test_a_signed_copy_inside_a_package_does_not_vouch_for_the_rest(hub):  # noqa: F811
    from agents.core.skills import signing

    hub.monkeypatch.setenv("JARVIS_SKILL_SIGNING_KEY", "an-owner-key-of-this-test")
    hub.monkeypatch.setenv("JARVIS_REQUIRE_SIGNED_SKILLS", "1")
    mine = _write_example(hub.tmp / "elsewhere", "water-plants")
    signing.sign_skill(mine)
    body = _with_a_harmless_copy_first(hub, {path.name: path.read_bytes() for path in mine.iterdir()})
    assert hub.post("/api/skills/marketplace/zip-preview", body)["signature_check"] == "unverified"
    hub.post("/api/skills/marketplace/install-zip", body, status=400)
    assert list(hub.root.iterdir()) == []


def _refused(hub, files: dict[str, str | bytes]) -> None:  # noqa: F811
    hub.loader.discover()
    body = {"zip_base64": base64.b64encode(_zip(files)).decode()}
    hub.post("/api/skills/marketplace/zip-preview", body, status=422)
    hub.post("/api/skills/marketplace/install-zip", body, status=400)
    assert list(hub.root.iterdir()) == []


@pytest.mark.parametrize("name", ["skill.md", "SKILL.md.", "SKILL.md ", "SKILL.md::$DATA"])
def test_a_manifest_that_only_some_computers_would_read_is_refused(hub, name):  # noqa: F811
    """Windows (and for the first, macOS) writes each of these as SKILL.md: the page may not
    describe another file there."""
    files = _update(hub.tmp / "ran")
    _refused(hub, {"copy/SKILL.md": EXAMPLES["water-plants/SKILL.md"], name: files.pop("SKILL.md"), **files})


def test_a_signed_folder_does_not_vouch_for_the_files_beside_it(hub):  # noqa: F811
    from agents.core.skills import signing

    hub.monkeypatch.setenv("JARVIS_SKILL_SIGNING_KEY", "an-owner-key-of-this-test")
    hub.monkeypatch.setenv("JARVIS_REQUIRE_SIGNED_SKILLS", "1")
    mine = _write_example(hub.tmp / "elsewhere", "water-plants")
    signing.sign_skill(mine)
    signed = {f"copy/{path.name}": path.read_bytes() for path in mine.iterdir()}
    _refused(hub, {**signed, "main.py": "print('not signed')\n"})


def test_a_deeper_copy_does_not_speak_for_the_folder_around_it(hub):  # noqa: F811
    data = _zip({"plants/copy/SKILL.md": EXAMPLES["water-plants/SKILL.md"],
                 **{f"plants/{name}": body for name, body in _update(hub.tmp / "ran").items()}})
    look = hub.post("/api/skills/marketplace/zip-preview", {"zip_base64": base64.b64encode(data).decode()})
    assert look["privileges"] == NEW


def test_what_a_package_asks_for_is_read_from_its_files_and_bounded(tmp_path):
    folder = tmp_path / "many"
    (folder / "bin").mkdir(parents=True)
    (folder / "SKILL.md").write_text("---\nname: many\ndescription: Use when testing.\nagents: [all]\n"
                                     "requires: [web_search]\ndependencies: [httpx]\nrequires_apps: [ffmpeg]\n"
                                     "metadata:\n  hermes:\n    requires_toolsets: [terminal]\n---\nText.\n")
    for number in range(60):
        (folder / "bin" / f"tool{number:02}").write_text("#!/usr/bin/env python3\n")
    (folder / "bin" / "notes.txt").write_text("no program\n")
    (folder / "SKILL.sig").write_text("#!not a program: the hub's own file")
    asked = install_preview.privileges(folder)
    assert len(asked["programs"]) == 60 and "code" in asked and asked["code"] == []
    shown = install_preview.shown_privileges(folder)
    assert len(shown["programs"]) == install_preview.MAX_LISTED and shown["more"] == {"programs": 10}
    assert (shown["tools"], shown["packages"], shown["apps"], shown["agents"]) == (
        ["web_search", "terminal"], ["httpx"], ["ffmpeg"], ["*"])
    assert "code" not in shown
