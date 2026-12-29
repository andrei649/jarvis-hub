"""H264 — an enumerated, inspectable environment-variable surface.

The registry (agents/core/env_registry.json) is generated from the source and the docs and
must stay fresh; it covers every hub variable; it never carries a credential's value or
default; ``nerva config env`` / ``config check`` and the doctor report set vs unset, what a
variable is for, and the .env names nothing reads — and never print a value.
"""

from __future__ import annotations

import io
import json
import re
from pathlib import Path

import pytest

from agents.cli.nerva import EXIT_OK, Context, main
from agents.core import env_alias, env_config, env_registry, settings_db
from scripts import env_registry_reviewed, gen_env_registry
from tests import env_registry_built

SECRET = "sk-h264-never-printed-0123456789"


_COMMITTED = env_registry.REGISTRY_FILE


@pytest.fixture(autouse=True)
def built_registry(monkeypatch, tmp_path_factory):
    """Every test below reads the registry this checkout's generator writes."""
    env_registry_built.use(monkeypatch, tmp_path_factory.mktemp("registry"))
    yield
    env_registry_built.clear()


def test_the_committed_registry_is_what_the_generator_writes():
    assert gen_env_registry.render(env_registry_built.document()) == _COMMITTED.read_text(encoding="utf-8"), \
        "run python scripts/gen_env_registry.py"


def test_the_example_file_sets_each_name_once():
    """ADV-117: the last line of a name wins. The skill-signing switch stood there twice, so an owner
    who turned the first one on was still running without it."""
    text = (Path(__file__).resolve().parent.parent / ".env.example").read_text(encoding="utf-8")
    names = re.findall(r"(?m)^([A-Z][A-Z0-9_]*)=", text)
    assert sorted({name for name in names if names.count(name) > 1}) == []


def test_every_hub_variable_is_declared_with_both_spellings_and_a_type():
    entries = env_registry.entries()
    for suffix in env_config.HUB_ENV_SUFFIXES:
        entry = entries["NERVA_" + suffix]
        assert entry["aliases"] == ["JARVIS_" + suffix]
        assert entry["type"] in env_registry_reviewed.TYPES
        assert env_registry.canonical("JARVIS_" + suffix) == "NERVA_" + suffix
    # run-time families are known too
    assert env_registry.is_known("NERVA_ROLE_VISION_MODEL") and env_registry.is_known("JARVIS_VLM_PRESET_X")


def test_types_and_defaults_are_measured_from_the_typed_reads():
    entries = env_registry.entries()
    assert entries["NERVA_RATE_LIMIT"]["type"] == "int" and entries["NERVA_RATE_LIMIT"]["default"] == 120
    assert entries["NERVA_STRICT_EGRESS"]["type"] == "flag" and entries["NERVA_STRICT_EGRESS"]["default"] is True
    assert entries["NERVA_HOME"]["type"] == "path"


def test_a_credential_never_carries_a_default_and_is_classified():
    entries = env_registry.entries()
    for suffix in env_alias.CREDENTIALS:
        assert entries["NERVA_" + suffix]["type"] == "credential"
        assert entries["NERVA_" + suffix]["default"] is None
    # names outside the hub's namespace that .env.example declares are listed too
    assert entries["OPENAI_API_KEY"]["namespace"] == "other"
    assert entries["OPENAI_API_KEY"]["type"] == "credential"


def test_purposes_come_from_the_docs_and_required_is_named():
    admin = env_registry.entries()["NERVA_ADMIN_TOKEN"]
    assert "admin" in admin["purpose"].lower() and "REQUIRED" in admin["required_when"]
    assert env_registry.entries()["NERVA_ACTION_KERNEL"]["purpose"]


def test_prose_that_mentions_an_assignment_is_not_a_declaration():
    # ".env.example: '# NERVA_HARDENED=1 ignores the list.' sits above TLS_INSECURE_TARGETS"
    assert "certificate" not in env_registry.entries()["NERVA_HARDENED"]["purpose"].lower()


def test_status_says_set_and_where_never_the_value():
    table = {"JARVIS_RATE_LIMIT": {"layer": "repo_env", "shadowed": []},
             "JARVIS_ADMIN_TOKEN": {"layer": "process", "shadowed": []}}
    rows = {row["name"]: row for row in env_registry.status(table)}
    assert rows["NERVA_RATE_LIMIT"]["set"] and rows["NERVA_RATE_LIMIT"]["layer"] == "repo_env"
    assert rows["NERVA_ADMIN_TOKEN"]["set"] and "default" not in rows["NERVA_ADMIN_TOKEN"]
    assert not rows["NERVA_STRICT_LOCAL"]["set"]
    assert all(set(row) <= {"name", "set", "layer", "namespace", "type", "purpose", "required_when",
                            "section", "default", "default_rule", "applies"} for row in rows.values())


def test_unread_names_get_a_suggestion_and_known_names_none():
    found = env_registry.unread(["NERVA_STRICT_EGRES", "JARVIS_NOPE_NOTHING", "NERVA_RATE_LIMIT",
                                 "PATH", "JARVIS_RPC_SOCKET", "NERVA_ROLE_DEEP_MODEL"])
    assert found == [{"name": "JARVIS_NOPE_NOTHING", "did_you_mean": None},
                     {"name": "NERVA_STRICT_EGRES", "did_you_mean": "NERVA_STRICT_EGRESS"}]
    long = env_registry.unread(["NERVA_" + "X" * 10_000])
    assert len(long[0]["name"]) == 128


def test_introduced_since_names_what_an_earlier_build_did_not_list():
    names = list(env_registry.entries())
    assert env_registry.introduced_since([]) == []
    assert env_registry.introduced_since(names) == []
    assert env_registry.introduced_since(names[1:]) == [names[0]]


# ── the CLI ──────────────────────────────────────────────────────────────────


@pytest.fixture
def temp_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    monkeypatch.setattr(settings_db, "_wal_set", False)
    return tmp_path


def _run(argv, environ):
    out, err = io.StringIO(), io.StringIO()
    ctx = Context(environ=environ, out=out, err=err, inp=io.StringIO(""), client_factory=lambda env: None)
    return main(argv, context=ctx), out.getvalue(), err.getvalue()


def _environ(tmp_path, dotenv: str):
    home = tmp_path / "home"
    home.mkdir()
    (home / ".env").write_text(dotenv, encoding="utf-8")
    return {"JARVIS_USER_HOME": str(home), "NERVA_ADMIN_TOKEN": SECRET, "NERVA_STRICT_LOCLA": "1"}


def test_config_env_lists_set_and_unset_with_purpose_never_a_value(temp_settings):
    environ = _environ(temp_settings, f"NERVA_RATE_LIMIT=60\nNERVA_TYPO_KNOB=1\nOPENAI_API_KEY={SECRET}\n")
    code, out, err = _run(["config", "env"], environ)
    assert code == EXIT_OK, err
    assert SECRET not in out + err
    assert "✓ NERVA_ADMIN_TOKEN  (process environment)" in out
    assert "✓ NERVA_RATE_LIMIT  (data-home .env)" in out
    assert "✓ OPENAI_API_KEY  (data-home .env)" in out
    assert "○ NERVA_STRICT_EGRESS  (default true)" in out
    assert "NERVA_TYPO_KNOB is set but nothing reads it" in out
    assert "NERVA_STRICT_LOCLA is set but nothing reads it — did you mean NERVA_STRICT_LOCAL?" in out

    code, out, _ = _run(["config", "env", "--set", "--json"], environ)
    doc = json.loads(out)
    assert code == EXIT_OK and SECRET not in out
    assert {row["name"] for row in doc["variables"]} >= {"NERVA_ADMIN_TOKEN", "NERVA_RATE_LIMIT", "OPENAI_API_KEY"}
    assert all(row["set"] for row in doc["variables"])
    assert {item["name"] for item in doc["unread"]} == {"NERVA_TYPO_KNOB", "NERVA_STRICT_LOCLA"}


def test_config_check_adds_the_environment_lines_without_failing_on_them(temp_settings):
    environ = _environ(temp_settings, "NERVA_TYPO_KNOB=1\n")
    code, out, err = _run(["config", "check"], environ)
    assert code == EXIT_OK, err
    assert "matches its declared schema" in out
    assert "declared variables set" in out and "NERVA_TYPO_KNOB is set but nothing reads it" in out
    assert SECRET not in out + err


def test_the_doctor_warns_about_an_unread_dotenv_name(tmp_path):
    from scripts import doctor

    repo_env = tmp_path / ".env"
    repo_env.write_text("NERVA_STRICT_EGRES=1\nNERVA_RATE_LIMIT=60\n", encoding="utf-8")
    check = doctor.check_config_sources(tmp_path, {})
    assert check.status == doctor.WARN
    assert "unread_env_names:1" in check.reason and "NERVA_STRICT_EGRESS" in check.reason
    assert check.data["unread"] == [{"name": "NERVA_STRICT_EGRES", "did_you_mean": "NERVA_STRICT_EGRESS"}]


# ── review m7: the .env reads behind these views are bounded and never follow a link ──────


def test_a_symlinked_or_oversized_dotenv_is_not_read(tmp_path):
    from agents.core import env_provenance as ep

    real = tmp_path / "real.env"
    real.write_text("NERVA_RATE_LIMIT=1\n", encoding="utf-8")
    link = tmp_path / "link.env"
    link.symlink_to(real)
    assert ep.env_file_keys(real) == ["NERVA_RATE_LIMIT"]
    assert ep.env_file_keys(link) == []
    big = tmp_path / "big.env"
    big.write_text("NERVA_RATE_LIMIT=1\n" + "#" * (ep.MAX_ENV_FILE_BYTES + 10) + "\n", encoding="utf-8")
    assert ep.env_file_keys(big) == []


# ── acceptance: a purpose of its own for every public key, and no drift ──────────────────

_WORD = re.compile(r"[A-Za-z][A-Za-z'-]*")
#: A variable name at the very start of a purpose: the sentence is about that variable.
_OPENING_NAME = re.compile(r"[\s*`(-]*([A-Z][A-Z0-9]*_[A-Z0-9_]*[A-Z0-9])(?![A-Za-z0-9_])")


def _names_itself(name: str, token: str) -> bool:
    return token == name or env_config.other_spelling(token) == name


def test_every_public_key_has_a_purpose_of_its_own():
    """Every listed variable (the hub's and the other names .env.example asks for) passes
    three heuristics: no other variable has the same purpose (a comment above a block of
    names given to each), the purpose has at least four words (not a bare value or label),
    and it does not open with another variable's name. They do not prove that a purpose
    describes its variable: a value or a label of four words or more passes, and so does a
    block comment once only one name still shows it. Those found are pinned below."""
    entries = env_registry.entries()
    holders: dict[str, list[str]] = {}
    for name, entry in entries.items():
        holders.setdefault(entry["purpose"], []).append(name)
    shared = sorted(names for names in holders.values() if len(names) > 1)
    assert not shared, (
        f"{shared}: each group shares one purpose (a block comment, not a sentence about each "
        "variable) — add a reviewed sentence to PURPOSES / OTHER_PURPOSES in "
        "scripts/gen_env_registry.py and run python scripts/gen_env_registry.py")
    thin = sorted(name for name, entry in entries.items() if len(_WORD.findall(entry["purpose"])) < 4)
    assert not thin, f"{thin}: the purpose is a value or a label, not a sentence"
    about_another = sorted(
        name for name, entry in entries.items()
        if (match := _OPENING_NAME.match(entry["purpose"])) and not _names_itself(name, match.group(1)))
    assert not about_another, f"{about_another}: the purpose opens by describing another variable"


def test_every_reviewed_purpose_belongs_to_a_listed_variable():
    """A reviewed sentence for a variable the tree no longer reads is drift too."""
    assert set(gen_env_registry.PURPOSES) <= env_config.HUB_ENV_SUFFIXES
    other = {name for name, entry in env_registry.entries().items() if entry["namespace"] == "other"}
    assert set(gen_env_registry.OTHER_PURPOSES) <= other


def test_a_docs_table_gives_its_purpose_column_not_its_default(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "FLAGS.md").write_text(
        "| Variable | Default | What it changes |\n| --- | --- | --- |\n"
        "| `JARVIS_UPDATE_MAX_BOOTS` | `3` | How many starts of an unverified update it allows. |\n",
        encoding="utf-8")
    flags = gen_env_registry._scan_flags(tmp_path)
    assert flags["UPDATE_MAX_BOOTS"]["purpose"] == "How many starts of an unverified update it allows."
    committed = env_registry.entries()["NERVA_UPDATE_MAX_BOOTS"]       # docs/FLAGS.md's own table, read the same way
    assert committed["purpose"] not in {"3", "`3`"} and "update" in committed["purpose"].lower()


def test_a_heading_naming_several_variables_describes_only_the_first(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "FLAGS.md").write_text(
        "### `NERVA_SERVICE_WRAPPER` · `JARVIS_RESTART_PREDECESSOR_WAIT_SECONDS`\n\n"
        "`NERVA_SERVICE_WRAPPER=nssm` is set by the service script; only that value is read.\n",
        encoding="utf-8")
    flags = gen_env_registry._scan_flags(tmp_path)
    assert "nssm" in flags["SERVICE_WRAPPER"]["purpose"]
    assert flags["RESTART_PREDECESSOR_WAIT_SECONDS"] == {"purpose": "", "doc": "docs/FLAGS.md"}   # named there, no sentence
    entry = env_registry.entries()["NERVA_RESTART_PREDECESSOR_WAIT_SECONDS"]
    assert "SERVICE_WRAPPER" not in entry["purpose"] and entry["doc"] == "docs/FLAGS.md"


def test_an_adopted_provider_key_names_the_providers_that_read_it():
    from agents.core.llm import hermes_provider_table as table

    entries = env_registry.entries()
    checked = 0
    for provider, _directory, keys, _display in table.ADOPTED_MODEL_PROVIDERS:
        for key in keys:
            if key in entries:
                assert provider in entries[key]["purpose"], (key, provider)
                assert "llm.compatible_provider" in entries[key]["purpose"], key
                checked += 1
    assert checked >= 20                            # the .env.example block is in the registry


#: Extracted purposes the heuristics above let through, found by a review and by reading
#: every extracted purpose after it: a recommended-model note, a value fragment, a table
#: label, a side note, a comment written for two names, a list of values, a pointer to the
#: file's layout, a value note with no subject. Each name now has a reviewed sentence in
#: scripts/gen_env_registry.py; the text it showed before must not come back.
_FOUND_WRONG = {
    "EMBED_BACKEND": 'H8.4 — Recommended quality model: mxbai-embed-large Load "mxbai-embed-large" in LM Studio '
                     "(Models tab) for best retrieval quality. It uses the same /v1/embeddings interface as the "
                     "default nomic model.",
    "NERVA_EVAL_LIVE_URL": "LM Studio; Ollama: http://127.0.0.1:11434/v1",
    "NERVA_AUX_SOUL_DESCRIPTION_MODEL": "Local SOUL description proposal",
    "NERVA_PROVIDER_PLUGINS": "Package installation does not select a model or call a provider. The package-status "
                              "field selects_model: false describes that installation operation.",
    "NERVA_BACKUP_MAX_MEMBERS": "Archive-bomb caps when a backup is unpacked (verify drill + restore). A backup over "
                                "either cap — or over the free space on the destination, counting the files an "
                                "in-place --force restore replaces — fails loudly instead of filling the disk.",
    "NERVA_DRIVE_AI_MODE": "copy (non-destructive) | sync (mirror)",
    "NERVA_ACTION_KERNEL": "set 1 for owner-authorized LM Studio/Ollama lifecycle autonomy",
    "NERVA_DRIVE_AI_DEST": "override local dest (default: memory_logs/drive_ai)",
    "NERVA_DRIVE_AI_FLAGS": "extra rclone flags, space-separated",
    "NERVA_DRIVE_AI_INDEX": "1 = also ingest into memory after sync (0 = sync only)",
    "NERVA_DRIVE_AI_REMOTE": 'Fast-import an owner-configured Google Drive folder (e.g. the root "AI" folder) into '
                             "a GITIGNORED local dir, then ingest it into memory (local-docs indexer).",
    "NERVA_DRIVE_AI_SYNC": "1 = sync at startup (fire-and-forget)",
    "NERVA_FORGET_ARCHIVE_DIR": "'Forget me' archives (POST /api/admin/forget). The archive is a complete copy of "
                                "everything you asked to delete, so it is encrypted, kept outside the data root, "
                                "and pruned. Default keeps only the newest. default: a sibling of the data root",
    "NERVA_HARDENED": "1 = design-partner/hardened preset (see below)",
    "NERVA_NOUS_INFERENCE_BASE_URL": "The account owns its inference endpoint; this is an explicit account override.",
    "NERVA_TERMINAL_TARGETS": "Arms the gated terminal_run ToolRPC tool: post-approval shell commands on named "
                              "targets through the audit-chained policy plane, docker transport only "
                              "(environments/execution.py)",
    "NERVA_VIDEO_ANALYSIS": "Video understanding is separate from video generation and inbound attachments. Gemini "
                            "uses inline_data with the declared container MIME; Matroska is refused. Its serialized "
                            "request must be below 20,000,000 bytes, including prompt/base64.",
}


def test_purposes_found_wrong_keep_their_reviewed_sentence():
    entries = env_registry.entries()
    for name, extracted in _FOUND_WRONG.items():
        entry = entries[name]
        reviewed = (gen_env_registry.OTHER_PURPOSES.get(name) if entry["namespace"] == "other"
                    else gen_env_registry.PURPOSES.get(name.removeprefix("NERVA_")))
        assert reviewed and entry["purpose"] == reviewed, f"{name}: its reviewed sentence is gone"
        assert entry["purpose"] != extracted, f"{name}: the extracted text is back"


def test_the_terminal_timeout_purpose_names_both_transports_that_read_it():
    from agents.core.environments import local_transport, ssh_transport

    for module in (local_transport, ssh_transport):
        assert 'env_int("JARVIS_TERMINAL_TIMEOUT_S"' in Path(module.__file__).read_text(encoding="utf-8")
    purpose = env_registry.entries()["NERVA_TERMINAL_TIMEOUT_S"]["purpose"]
    assert "local host" in purpose and "SSH" in purpose
