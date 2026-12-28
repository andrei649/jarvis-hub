"""H500 — tell the owner when a release installed on this box is known to be compromised.

The OSV audit (H022, ``nerva security audit``) answers only when the owner runs it and the
network is up. A supply-chain worm needs an answer that works offline and does not wait to
be asked. ``dep_audit`` records the exact releases of known incidents (``ADVISORIES``,
append-only) and checks the hub's interpreter for them with one local metadata read per
package. What these tests pin:

* only an exact recorded release is a hit, and a distribution whose metadata cannot be
  read is ``unknown``, never clean;
* a hit is logged at every hub start (a restart is a new process: it warns again) until
  the owner acknowledges it with ``nerva doctor --ack <id>``;
* the acknowledgement is a file under the data root, so it survives a restart, and it
  covers only the release it saw: another compromised release warns again;
* an acknowledgement never hides the package: the doctor row and ``GET
  /api/security/posture`` keep listing it while it is installed;
* an acknowledgement file that cannot be read acknowledges nothing and is not overwritten.

Nothing here touches the network: fake distributions are ``dist-info`` folders in
``tmp_path`` or in-memory objects.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "agents"))

from packaging.utils import canonicalize_name  # noqa: E402

from agents.core.security import dep_audit  # noqa: E402

LITELLM = "litellm-2026-03"
MISTRAL = "mistralai-2026-05"


def _dist(name: str, version: str):
    return SimpleNamespace(metadata={"Name": name}, version=version)


def _site(tmp_path: Path, *pairs: tuple[str, str], site: Path | None = None) -> Path:
    """A folder of real ``dist-info`` directories, as an installed release leaves them."""
    site = tmp_path / "site" if site is None else site
    site.mkdir(parents=True, exist_ok=True)
    for name, version in pairs:
        info = site / f"{name}-{version}.dist-info"
        info.mkdir(parents=True)
        (info / "METADATA").write_text(
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n", encoding="utf-8")
    return site


def _checkout(tmp_path: Path, *pairs: tuple[str, str],
              cfg: str | None = "include-system-site-packages = false\n") -> tuple[Path, Path]:
    """A checkout whose hub venv, ``<root>/.venv``, holds *pairs*, laid out as a venv is on
    this OS; the interpreter running the tests is not that venv. Returns (root, site-packages)."""
    from scripts import bootstrap

    root = tmp_path / "checkout"
    venv = root / bootstrap.VENV_DIR
    python = bootstrap.venv_python(root)
    python.parent.mkdir(parents=True)
    python.write_bytes(b"")
    if cfg is not None:
        (venv / "pyvenv.cfg").write_text(cfg, encoding="utf-8")
    folder = (venv / "Lib" / "site-packages" if os.name == "nt"
              else venv / "lib" / f"python{sys.version_info[0]}.{sys.version_info[1]}" / "site-packages")
    return root, _site(tmp_path, *pairs, site=folder)


# ── the recorded releases ─────────────────────────────────────────────────────


def test_the_catalog_records_the_exact_compromised_releases():
    by_id = {advisory.id: advisory for advisory in dep_audit.ADVISORIES}
    assert len(by_id) == len(dep_audit.ADVISORIES)                  # an id is never reused
    assert dict(by_id[LITELLM].compromised) == {"litellm": ("1.82.7", "1.82.8")}
    assert dict(by_id[MISTRAL].compromised) == {"mistralai": ("2.4.6",)}
    for advisory in dep_audit.ADVISORIES:
        assert re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)+", advisory.id)
        assert advisory.severity in dep_audit.SEVERITIES[:-1]
        assert advisory.url.startswith("https://")
        assert advisory.title and advisory.summary and advisory.remediation
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", advisory.published)
        for package, versions in advisory.compromised:
            assert package == canonicalize_name(package) and versions
            assert all(dep_audit._version(version) is not None for version in versions)


def test_only_an_exact_recorded_release_is_a_hit():
    hits, errors = dep_audit.detect_compromised([
        _dist("LiteLLM", "1.82.8"),          # names compare canonically
        _dist("litellm", "1.82.9"),          # the next release is not compromised
        _dist("mistralai", "2.4.7"),
        _dist("requests", "1.82.7"),         # a recorded version of another package
    ])
    assert [(h.advisory.id, h.package, h.version) for h in hits] == [(LITELLM, "litellm", "1.82.8")]
    assert errors == []


def test_the_check_reads_the_installed_metadata_of_the_named_packages(tmp_path, monkeypatch):
    site = _site(tmp_path, ("mistralai", "2.4.6"), ("requests", "2.32.4"))
    monkeypatch.setattr(sys, "path", [str(site), *sys.path])
    hits, errors = dep_audit.detect_compromised()
    assert [(h.advisory.id, h.package, h.version) for h in hits] == [(MISTRAL, "mistralai", "2.4.6")]
    assert errors == []


def test_metadata_it_cannot_read_is_unknown_never_clean(tmp_path):
    class Unreadable:
        _path = "/site/litellm-1.82.8.dist-info"
        version = "1.82.8"

        @property
        def metadata(self):
            raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

    posture = dep_audit.advisory_posture(data_root=tmp_path, distributions=[Unreadable()])
    assert posture["status"] == "unknown" and posture["hits"] == []
    lines = dep_audit.startup_warnings(data_root=tmp_path, distributions=[Unreadable()])
    assert lines and "litellm-1.82.8.dist-info" in lines[0] and "unknown" in lines[0]


def test_a_clean_interpreter_is_ok_and_says_what_it_checked(tmp_path):
    posture = dep_audit.advisory_posture(data_root=tmp_path, distributions=[_dist("litellm", "1.83.0")])
    assert posture["status"] == "ok" and posture["hits"] == [] and posture["unacknowledged"] == 0
    assert posture["checked"] == [advisory.id for advisory in dep_audit.ADVISORIES]
    assert dep_audit.startup_warnings(data_root=tmp_path, distributions=[]) == []


# ── the warning and its acknowledgement ───────────────────────────────────────


def test_a_hit_is_warned_until_acknowledged_and_the_ack_never_hides_the_package(tmp_path):
    installed = [_dist("litellm", "1.82.8")]
    first = dep_audit.startup_warnings(data_root=tmp_path, distributions=installed)
    assert len(first) == 1
    assert "litellm==1.82.8" in first[0] and LITELLM in first[0] and f"nerva doctor --ack {LITELLM}" in first[0]
    assert dep_audit.startup_warnings(data_root=tmp_path, distributions=installed) == first   # again

    outcome = dep_audit.acknowledge(LITELLM, data_root=tmp_path, distributions=installed)
    assert outcome["status"] == "acknowledged" and outcome["releases"] == ["litellm==1.82.8"]
    store = tmp_path.joinpath(*dep_audit.ADVISORY_ACK_FILE)
    rows = json.loads(store.read_text(encoding="utf-8"))["acknowledged"]
    assert [(r["id"], r["package"], r["version"]) for r in rows] == [(LITELLM, "litellm", "1.82.8")]

    assert dep_audit.startup_warnings(data_root=tmp_path, distributions=installed) == []
    posture = dep_audit.advisory_posture(data_root=tmp_path, distributions=installed)
    assert posture["status"] == "warn" and posture["unacknowledged"] == 0
    assert [(h["package"], h["version"], h["acknowledged"]) for h in posture["hits"]] == [
        ("litellm", "1.82.8", True)]
    # acknowledging twice changes nothing on disk
    assert dep_audit.acknowledge(LITELLM, data_root=tmp_path, distributions=installed)["status"] == "acknowledged"
    assert len(json.loads(store.read_text(encoding="utf-8"))["acknowledged"]) == 1


def test_an_acknowledgement_covers_only_the_release_it_saw(tmp_path):
    assert dep_audit.acknowledge(LITELLM, data_root=tmp_path,
                                 distributions=[_dist("litellm", "1.82.7")])["status"] == "acknowledged"
    assert dep_audit.startup_warnings(data_root=tmp_path, distributions=[_dist("litellm", "1.82.7")]) == []
    later = dep_audit.startup_warnings(data_root=tmp_path, distributions=[_dist("litellm", "1.82.8")])
    assert len(later) == 1 and "litellm==1.82.8" in later[0]


def test_only_a_known_installed_release_can_be_acknowledged(tmp_path):
    unknown = dep_audit.acknowledge("no-such-advisory", data_root=tmp_path, distributions=[])
    assert unknown["status"] == "unknown_advisory" and LITELLM in unknown["known"]
    gone = dep_audit.acknowledge(LITELLM, data_root=tmp_path, distributions=[_dist("litellm", "1.82.9")])
    assert gone["status"] == "not_installed"
    assert not (tmp_path / dep_audit.ADVISORY_ACK_FILE[0]).exists()        # nothing was written


@pytest.mark.parametrize("garbage", [
    "{not json",
    json.dumps({"acknowledged": "everything"}),
    json.dumps([{"id": MISTRAL, "package": "mistralai", "version": "2.4.6"}]),
    json.dumps({"acknowledged": [{"id": MISTRAL}]}),
])
def test_an_unreadable_acknowledgement_file_acknowledges_nothing_and_is_kept(tmp_path, garbage):
    installed = [_dist("mistralai", "2.4.6")]
    store = tmp_path.joinpath(*dep_audit.ADVISORY_ACK_FILE)
    store.parent.mkdir(parents=True)
    store.write_text(garbage, encoding="utf-8")
    assert len(dep_audit.startup_warnings(data_root=tmp_path, distributions=installed)) == 1
    refused = dep_audit.acknowledge(MISTRAL, data_root=tmp_path, distributions=installed)
    assert refused["status"] == "ack_store_unreadable"
    assert store.read_text(encoding="utf-8") == garbage


def test_the_hub_start_logs_each_unacknowledged_release(tmp_path, caplog):
    installed = [_dist("mistralai", "2.4.6")]
    with caplog.at_level(logging.WARNING, logger="jarvis.security.advisories"):
        lines = dep_audit.log_startup_advisories(force=True, data_root=tmp_path, distributions=installed)
    assert len(lines) == 1
    assert [r.getMessage() for r in caplog.records] == [f"security advisory: {lines[0]}"]
    assert all(r.levelno == logging.WARNING for r in caplog.records)

    def unreadable_site():
        raise OSError("site-packages unreadable")
        yield  # a generator: the error comes while the check reads it

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="jarvis.security.advisories"):
        failed = dep_audit.log_startup_advisories(force=True, data_root=tmp_path,
                                                  distributions=unreadable_site())
    assert len(failed) == 1 and "could not run" in failed[0]                # said, never silent
    assert [r.getMessage() for r in caplog.records] == [f"security advisory: {failed[0]}"]


def test_the_hub_runs_the_check_at_every_start_after_logging_is_set_up(monkeypatch, caplog):
    import inspect

    from agents import web

    life = inspect.getsource(web.lifespan)
    assert "await asyncio.to_thread(_log_known_compromised_releases)" in life
    assert life.index("setup_logging()") < life.index("_log_known_compromised_releases")
    calls = []
    monkeypatch.setattr(dep_audit, "log_startup_advisories", lambda: calls.append("checked") or [])
    web._log_known_compromised_releases()
    assert calls == ["checked"]

    def broken():
        raise RuntimeError("site-packages unreadable")

    monkeypatch.setattr(dep_audit, "log_startup_advisories", broken)
    with caplog.at_level(logging.WARNING, logger="jarvis.security.advisories"):
        web._log_known_compromised_releases()                      # the start goes on, and says so
    assert [r.getMessage() for r in caplog.records] == [
        "security advisory: the known-compromised release check could not run (RuntimeError)"]


def test_without_packaging_the_start_goes_on_and_nothing_reports_clean(tmp_path):
    """dep_audit imports ``packaging``, which requirements.lock does not pin (the beta lock
    has it only through pytest). An interpreter without it must still start the hub, with a
    warning that the check could not run, and the posture read and the doctor row must say
    unknown and skip, never fail whole and never ok."""
    code = ("import sys; sys.modules['packaging'] = None; "
            "import json, logging; "
            "logging.basicConfig(level=logging.WARNING, stream=sys.stdout, format='%(message)s'); "
            "from agents import web; web._log_known_compromised_releases(); "
            "from agents.core.routers import security; "
            "print('POSTURE=' + json.dumps(security._advisory_posture())); "
            "from scripts import doctor; "
            "row = doctor.check_installed_advisories(doctor.REPO_ROOT); "
            "print('ROW=' + json.dumps([row.status, row.reason]))")
    run = _child(code, tmp_path / "home", tmp_path / "site")
    assert run.returncode == 0, run.stdout + run.stderr
    assert ("security advisory: the known-compromised release check could not run (ModuleNotFoundError)"
            in run.stdout.splitlines())
    found = {line.split("=", 1)[0]: json.loads(line.split("=", 1)[1])
             for line in run.stdout.splitlines() if line.startswith(("POSTURE=", "ROW="))}
    posture = found["POSTURE"]
    assert (posture["status"], posture["reason"], posture["detail"]) == (
        "unknown", "advisories_unavailable", "ModuleNotFoundError")
    assert posture["hits"] == [] and posture["unacknowledged"] is None
    assert found["ROW"] == ["skip", "advisories_unavailable"]


# ── a restart is a new process ────────────────────────────────────────────────


def _child(code: str, home: Path, site: Path, *argv: str) -> subprocess.CompletedProcess:
    """A fresh interpreter, as a hub restart is, seeing *site* as installed packages."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("JARVIS_", "NERVA_", "PYTHONPATH"))}
    env.update({"JARVIS_HOME": str(home), "PYTHONPATH": os.pathsep.join([str(site), str(ROOT)])})
    return subprocess.run([sys.executable, "-c", code, *argv], cwd=str(ROOT), env=env,
                          capture_output=True, text=True, timeout=120, check=False)


_HUB_START = ("import logging, sys; "
              "logging.basicConfig(level=logging.WARNING, stream=sys.stdout, format='%(message)s'); "
              "from agents.core.security import dep_audit; dep_audit.log_startup_advisories()")
# --root: a checkout with no hub venv, so the doctor reads the interpreter it runs in (the
# hub's, as in a container), whichever checkout and interpreter run these tests.
_DOCTOR_ACK = ("import sys; from scripts import doctor; "
               f"sys.exit(doctor.main(['--root', sys.argv[1], '--ack', '{LITELLM}', '--json']))")
_START_THEN_POSTURE = _HUB_START + "; import json; print(json.dumps(dep_audit.advisory_posture()))"


def test_the_warning_survives_restarts_until_acknowledged_and_the_ack_survives_them_too(tmp_path):
    home, site = tmp_path / "home", _site(tmp_path, ("litellm", "1.82.8"))

    first = _child(_HUB_START, home, site)
    assert first.returncode == 0, first.stderr
    assert "security advisory: litellm==1.82.8" in first.stdout and LITELLM in first.stdout
    second = _child(_HUB_START, home, site)
    assert second.stdout == first.stdout                         # restarted, still warned

    ack = _child(_DOCTOR_ACK, home, site, str(tmp_path / "no-venv-checkout"))
    assert ack.returncode == 0, ack.stdout + ack.stderr
    assert json.loads(ack.stdout)["status"] == "acknowledged"

    quiet = _child(_START_THEN_POSTURE, home, site)
    assert quiet.returncode == 0, quiet.stderr
    assert "security advisory" not in quiet.stdout               # the next start is quiet
    payload = json.loads(quiet.stdout)                           # its only output is the posture
    assert payload["status"] == "warn"                           # still installed, still listed
    assert [(h["package"], h["version"], h["acknowledged"]) for h in payload["hits"]] == [
        ("litellm", "1.82.8", True)]


# ── where the owner sees it ───────────────────────────────────────────────────


def test_the_doctor_row_names_the_release_its_fix_and_the_ack(tmp_path, monkeypatch):
    """Run the way ``python scripts/doctor.py`` is documented: by an interpreter that is not
    the hub's. The row and ``--ack`` read the hub's ``<root>/.venv`` (as files), never only the
    interpreter running the doctor, which here holds no listed release."""
    import shutil

    from scripts import doctor

    assert dep_audit.detect_compromised() == ([], [])           # the test interpreter is clean
    root, site = _checkout(tmp_path, ("litellm", "1.82.8"))
    venv = str(root / ".venv")
    monkeypatch.setattr(doctor, "resolve_data_root", lambda root, env=None: tmp_path / "data")

    row = doctor.check_installed_advisories(root, {})
    assert (row.status, row.reason) == (doctor.WARN, "compromised_version_installed")
    assert "litellm==1.82.8" in row.detail and f"nerva doctor --ack {LITELLM}" in row.detail
    assert venv in row.detail and row.data["read"] == venv           # where it was found
    assert row.data["steps"] and doctor.help_for(row) == "docs/TROUBLESHOOTING.md#symptom-cause-fix"
    text = doctor.format_report(doctor.DoctorReport(ok=True, root="r", checks=[row]))
    assert "Rotate every credential" in text

    assert doctor.main(["--root", str(root), "--ack", LITELLM]) == 0
    stored = json.loads(tmp_path.joinpath("data", *dep_audit.ADVISORY_ACK_FILE).read_text(encoding="utf-8"))
    assert [(r["id"], r["package"], r["version"]) for r in stored["acknowledged"]] == [(LITELLM, "litellm", "1.82.8")]
    row = doctor.check_installed_advisories(root, {})
    assert (row.status, row.reason) == (doctor.WARN, "acknowledged_still_installed")
    assert "litellm==1.82.8" in row.detail

    shutil.rmtree(site / "litellm-1.82.8.dist-info")
    row = doctor.check_installed_advisories(root, {})
    assert (row.status, row.reason) == (doctor.OK, "no_compromised_release") and venv in row.detail
    assert doctor.main(["--root", str(root), "--ack", LITELLM]) == 1   # nothing installed to acknowledge
    assert doctor.main(["--root", str(root), "--ack", "no-such-advisory"]) == 2
    assert "no_compromised_pkg" in doctor.ADVISORY and "no_compromised_pkg" not in doctor.REQUIRED


@pytest.mark.parametrize("layout", ["no_hub_venv", "takes_base_packages", "no_pyvenv_cfg",
                                    "no_site_packages"])
def test_the_doctor_row_is_never_ok_when_it_cannot_read_the_hubs_packages(tmp_path, monkeypatch, layout):
    """Clean as far as it could read is not clean: without a hub venv only the doctor's own
    interpreter can be read, and a venv that also takes packages from its base interpreter
    (or whose layout cannot be read) holds packages only that interpreter can list."""
    import shutil

    from scripts import doctor

    monkeypatch.setattr(doctor, "resolve_data_root", lambda root, env=None: tmp_path / "data")
    if layout == "no_hub_venv":
        root, expected = tmp_path / "checkout", "not_hub_interpreter"
        root.mkdir()
    else:
        cfg = {"takes_base_packages": "home = /usr/bin\ninclude-system-site-packages = true\n",
               "no_pyvenv_cfg": None}.get(layout, "include-system-site-packages = false\n")
        root, site = _checkout(tmp_path, cfg=cfg)
        if layout == "no_site_packages":
            shutil.rmtree(site)
        expected = "hub_packages_partly_read"
    row = doctor.check_installed_advisories(root, {})
    assert (row.status, row.reason) == (doctor.SKIP, expected), row.detail
    outcome = doctor.ack_advisory(root, LITELLM, {})                   # nothing seen, nothing recorded
    assert outcome["status"] == "not_installed" and not outcome["ok"]
    assert not (tmp_path / "data").exists()


def test_without_a_hub_venv_a_release_this_interpreter_holds_is_still_named(tmp_path, monkeypatch):
    from scripts import doctor

    monkeypatch.setattr(doctor, "resolve_data_root", lambda root, env=None: tmp_path / "data")
    monkeypatch.setattr(sys, "path", [str(_site(tmp_path, ("mistralai", "2.4.6"))), *sys.path])
    root = tmp_path / "checkout"
    root.mkdir()
    row = doctor.check_installed_advisories(root, {})
    assert (row.status, row.reason) == (doctor.WARN, "compromised_version_installed")
    assert "mistralai==2.4.6" in row.detail and sys.executable in row.detail


def test_the_doctor_reads_its_own_interpreter_when_that_is_the_hubs(tmp_path, monkeypatch):
    """``nerva doctor`` runs in the hub's venv: then that interpreter, with everything on its
    path, is what is read (the venv's own folder here is empty)."""
    from scripts import doctor

    root, _empty = _checkout(tmp_path)
    monkeypatch.setattr(sys, "prefix", str(root / ".venv"))
    monkeypatch.setattr(sys, "path", [str(_site(tmp_path, ("mistralai", "2.4.6"))), *sys.path])
    monkeypatch.setattr(doctor, "resolve_data_root", lambda root, env=None: tmp_path / "data")
    assert doctor._hub_packages(root)["scope"] == "hub_interpreter"
    row = doctor.check_installed_advisories(root, {})
    assert (row.status, row.reason) == (doctor.WARN, "compromised_version_installed")
    assert doctor.main(["--root", str(root), "--ack", MISTRAL]) == 0


def test_the_doctor_row_is_skipped_not_ok_when_it_cannot_tell(tmp_path):
    from scripts import doctor

    def broken(**kwargs):
        raise ImportError("no packaging")

    row = doctor.check_installed_advisories(tmp_path, {"JARVIS_HOME": str(tmp_path)}, posture=broken)
    assert (row.status, row.reason) == (doctor.SKIP, "advisories_unavailable")
    unknown = {"status": "unknown", "hits": [], "errors": [{"location": "x"}], "checked": []}
    row = doctor.check_installed_advisories(tmp_path, {"JARVIS_HOME": str(tmp_path)},
                                            posture=lambda **kwargs: unknown)
    assert (row.status, row.reason) == (doctor.SKIP, "inventory_incomplete")


def test_the_doctor_runs_the_row_before_the_host_rows(tmp_path):
    from scripts import doctor

    report = doctor.run_doctor(ROOT, env={"JARVIS_HOME": str(tmp_path)},
                               opener=lambda *a, **k: (_ for _ in ()).throw(OSError("down")))
    names = [c.name for c in report.checks]
    assert names == list(doctor.REQUIRED) + list(doctor.ADVISORY)
    assert names.index("no_compromised_pkg") < names.index("host_not_root")


def test_nerva_doctor_forwards_the_ack(monkeypatch):
    from agents.cli import nerva
    from scripts import doctor

    ns = nerva.build_parser().parse_args(["doctor", "--ack", LITELLM, "--json"])
    captured = []
    monkeypatch.setattr(doctor, "main", lambda argv=None, *, env=None: captured.append(argv) or 0)
    assert nerva.cmd_doctor(ns, nerva.Context(environ={})) == 0
    assert captured == [["--json", "--ack", LITELLM]]


def test_the_security_posture_reports_the_advisories(monkeypatch):
    from agents.core.routers import security

    orch = SimpleNamespace(skills=None, sandbox=None, get_setting=lambda k, d=None: d, _runtime_settings={})
    monkeypatch.setattr(security, "get_orch", lambda: orch)
    listed = {"status": "warn", "hits": [{"id": LITELLM, "acknowledged": True}], "unacknowledged": 0}
    monkeypatch.setattr(dep_audit, "advisory_posture", lambda **kwargs: listed)
    body = json.loads(asyncio.run(security.security_posture()).body)
    assert body["advisories"] == listed

    def broken(**kwargs):
        raise OSError("site-packages unreadable")

    monkeypatch.setattr(dep_audit, "advisory_posture", broken)
    body = json.loads(asyncio.run(security.security_posture()).body)
    assert body["advisories"]["status"] == "unknown" and body["advisories"]["hits"] == []
