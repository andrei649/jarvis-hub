"""H573 — the life of the service is written down for every way to run Nerva, and what is written works.

``docs/SERVICE_LIFECYCLE.md`` is read against the templates this repository ships: a column for each of them, no
step left out, and every command in a cell known to the program it calls. The container column is also gone
through for real by ``scripts/container_acceptance.py``.
"""

import plistlib
import re
import shlex
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent
PAGE = REPO / "docs" / "SERVICE_LIFECYCLE.md"
STEPS = ("State", "Log", "Stop", "Restart", "Backup", "Restore, running", "Restore, stopped", "Update",
         "Remove the service", "Remove the data")


def _section(title: str) -> str:
    text = PAGE.read_text(encoding="utf-8")
    return re.split(r"^## ", text.split(f"## {title}\n", 1)[1], maxsplit=1, flags=re.M)[0]


def _table(title: str) -> dict[str, dict[str, str]]:
    """``{column: {row: cell}}`` of the table under *title*."""
    lines = [line for line in _section(title).splitlines() if line.startswith("|")]
    rows = [[cell.strip() for cell in line.strip().strip("|").split("|")] for line in lines]
    head, body = rows[0], rows[2:]
    assert all(len(row) == len(head) for row in body)
    return {name.strip("`"): {row[0].strip("*"): row[at] for row in body} for at, name in enumerate(head) if at}


SERVICES, CONTAINERS = _table("With a service of the system"), _table("As a container")


def _codes(cell: str) -> list[str]:
    return re.findall(r"`([^`]+)`", cell)


def test_every_supported_launcher_documents_start_stop_restore_and_removal():
    assert set(CONTAINERS) == {path.name for path in REPO.glob("docker-compose*.yml")}
    templates = " ".join(column["Template"] for column in SERVICES.values())
    shipped = {str(path.relative_to(REPO).as_posix()) for path in (REPO / "deploy").glob("*/*")
               if path.name == "jarvis-hub.service" or path.name.startswith("install-")}
    assert shipped == set(_codes(templates))
    for name, column in {**SERVICES, **CONTAINERS}.items():
        for step in (*STEPS, *(("Install", "Start") if name in SERVICES else ("Install and start",))):
            assert column[step], (name, step)
            if step != "Update":                      # a page of its own for a service
                assert _codes(column[step]) or "](" in column[step], (name, step)
        assert "ARCHIVE" in column["Restore, running"] and "accept" in column["Restore, running"], name
        assert "--confirm RESTORE" in column["Restore, stopped"], name
        assert column["Restore, stopped"].startswith("stop,") and column["Restore, stopped"].endswith("start"), name
    # the coordinator, the second unit and service, is on the page too
    assert "`jarvis-runtime.service`" in _section("The coordinator") and "`runtime-coordinator`" in _section("The coordinator")


def _nerva(text: str) -> list[str]:
    found = []
    for code in re.findall(r"`([^`\n]+)`", text) + re.findall(r"```\w*\n(.*?)```", text, re.S):
        for line in code.splitlines():
            line = line.split("#")[0]
            for start in (r"^\s*nerva ", r"\b(?:nerva|jarvis) nerva ", r"\bscripts[\\/]nerva\.py ", r"^\s*as_nerva "):
                if (match := re.search(start, line)) and '"$@"' not in line:
                    found.append(line[match.end():].strip())
                    break
    return found


@pytest.mark.parametrize("page", ["docs/SERVICE_LIFECYCLE.md", "docs/CONTAINER.md", "deploy/systemd/README.md", "deploy/windows/README.md"])
def test_every_nerva_command_on_the_pages_is_one_the_program_takes(page, capsys):
    from agents.cli import nerva

    parser = nerva.build_parser()
    commands = [words for words in _nerva((REPO / page).read_text(encoding="utf-8")) if "…" not in words]
    assert any(words.startswith("backup restore ARCHIVE") for words in commands), page
    for words in commands:
        try:
            parser.parse_args(shlex.split(words))
        except SystemExit:
            named_in_a_sentence = len(words.split()) <= 2 and "arguments are required" in capsys.readouterr().err
            assert named_in_a_sentence, f"{page}: nerva {words}"


def test_every_service_that_a_container_command_names_is_in_its_compose_file():
    for name, column in CONTAINERS.items():
        services = yaml.safe_load((REPO / name).read_text(encoding="utf-8"))["services"]
        for step, cell in column.items():
            for code in _codes(cell):
                if match := re.match(r"docker compose (?:exec|restart|logs -f|run --rm(?: --no-deps)?) (.+)", code):
                    named = match[1].split() if "logs" in code or "restart" in code else match[1].split()[:1]
                    assert set(named) <= set(services), (name, step)
        # the hub is what is restored, and the others work on what it restores
        assert (services["jarvis"] if name == "docker-compose.yml" else services["nerva"])["volumes"] == ["nerva_data:/data"]


def test_a_stop_waits_longer_than_the_hub_needs_wherever_it_is_said_to():
    from agents.cli import service_install

    drain = int(re.search(r'env_int\("JARVIS_SHUTDOWN_TIMEOUT", (\d+)\)', (REPO / "serve.py").read_text(encoding="utf-8"))[1])
    assert f"({drain} seconds as shipped" in PAGE.read_text(encoding="utf-8")
    unit = (REPO / "deploy/systemd/jarvis-hub.service").read_text(encoding="utf-8")
    mine = service_install.systemd_user_unit("/usr/bin/python3", REPO)
    waits = [int(re.search(r"^TimeoutStopSec=(\d+)$", text, re.M)[1]) for text in (unit, mine)]
    for name in CONTAINERS:
        services = yaml.safe_load((REPO / name).read_text(encoding="utf-8"))["services"]
        waits += [int(body["stop_grace_period"].removesuffix("s")) for body in services.values() if "build" in body]
    waits.append(plistlib.loads(service_install.launchd_plist("/usr/bin/python3", REPO, REPO))["ExitTimeOut"])
    assert set(waits) == {20} and drain < 20
    said = [column["Stop"] for column in (SERVICES["systemd, for the computer"], *CONTAINERS.values())]
    assert all("killed after 20 s" in cell for cell in said)


def test_the_shipped_unit_lets_a_forget_keep_its_copy_beside_the_data():
    from agents.core import backup

    unit = (REPO / "deploy/systemd/jarvis-hub.service").read_text(encoding="utf-8")
    root = re.search(r"^Environment=JARVIS_HOME=(\S+)$", unit, re.M)[1]
    beside = backup.pre_forget_dir(Path(root)).as_posix()
    assert f"ReadWritePaths=-{beside}\n" in unit                    # "-": an installation without it still starts
    guide = (REPO / "deploy/systemd/README.md").read_text(encoding="utf-8")
    assert re.search(rf"^sudo install -d -o jarvis -g jarvis {root} {beside}$", guide, re.M)


def test_the_exit_statuses_on_the_page_are_the_ones_the_launchers_use():
    rows = {row[0]: row for row in ([cell.strip() for cell in line.strip("|").split("|")]
                                    for line in _section("When it does not stay up").splitlines() if line.startswith("|"))}
    assert {"75", "78", "125"} <= set(rows)
    hub = (REPO / "deploy/systemd/jarvis-hub.service").read_text(encoding="utf-8")
    runtime = (REPO / "deploy/systemd/jarvis-runtime.service").read_text(encoding="utf-8")
    nssm = (REPO / "deploy/windows/install-service.ps1").read_text(encoding="utf-8")
    assert "RestartPreventExitStatus=78" in hub and "AppExit 78 Exit" in nssm and "stays stopped" in rows["78"][2]
    assert "RestartPreventExitStatus=125" in runtime and "stays stopped" in rows["125"][2]
    assert re.search(r"^RESTART_EXIT_CODE = 75$", (REPO / "serve.py").read_text(encoding="utf-8"), re.M)
    for name in CONTAINERS:                             # Docker has no status that it does not start again on
        services = yaml.safe_load((REPO / name).read_text(encoding="utf-8"))["services"]
        assert all(body["restart"] == "unless-stopped" for body in services.values()), name
    assert "tries again" in rows["78"][3]


def test_other_formats_wait_for_a_decision_and_no_guide_says_that_there_is_no_image():
    said = " ".join(_section("Other formats").split())
    for name in ("apt", "dnf", "Nix", "Helm", "Snap", "Flatpak"):
        assert name in said
    assert "needs a decision of the owner" in said
    for pattern in ("**/flake.nix", "**/Chart.yaml", "**/*.spec", "**/snapcraft.yaml"):
        assert not list((REPO / "deploy").glob(pattern)), pattern
    guide = (REPO / "deploy/README.md").read_text(encoding="utf-8")
    assert "not yet shipped" not in guide and "docs/SERVICE_LIFECYCLE.md" in guide
    for page in ("deploy/systemd/README.md", "deploy/windows/README.md", "docs/CONTAINER.md", "docs/MAINTENANCE_RUNBOOK.md"):
        assert "SERVICE_LIFECYCLE.md" in (REPO / page).read_text(encoding="utf-8"), page
