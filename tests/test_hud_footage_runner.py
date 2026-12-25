"""``node scripts/hud_footage.mjs`` starts on Windows, and its demo takes never open the owner's data.

The whole way is run: the real runner, the real ``playwright.config.ts``, the command that file gives for
the hub, and the real ``footage_hub.py``. Only the two ends are stand-ins: a Playwright that starts what
the config names, as Playwright does, and a ``serve.py`` that notes the environment it was started in.
"""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RUNBOOK = ROOT / "docs" / "marketing" / "FOOTAGE_RUNBOOK.md"

# Node on this machine, told that it runs on Windows.
WIN32 = "Object.defineProperty(process, 'platform', { value: 'win32' });"
PLAYWRIGHT = """
const fs = require('fs'); const { spawnSync } = require('child_process');
import('../../../playwright.config.ts').then(({ default: config }) => {
  const { command, reuseExistingServer } = config.webServer;
  const hub = spawnSync(command, { cwd: '..', shell: true, stdio: 'inherit', env: process.env });
  const run = process.env.FOOTAGE_RUN_DIR || null;
  const calls = fs.existsSync('../calls.json') ? JSON.parse(fs.readFileSync('../calls.json', 'utf8')) : [];
  calls.push({ node: process.execPath, cli: process.argv[1], args: process.argv.slice(2), platform: process.platform,
               source: process.env.FOOTAGE_SOURCE, still: process.env.FOOTAGE_STILL || null, run, reuse: reuseExistingServer,
               hub: hub.status === 0 ? JSON.parse(fs.readFileSync('../hub.json', 'utf8')) : null });
  fs.writeFileSync('../calls.json', JSON.stringify(calls));
}).catch((error) => { console.error(String(error)); process.exit(1); });
"""
SERVE = """
import json, os, pathlib
home = pathlib.Path(os.environ["JARVIS_HOME"])
(home / "written-by-the-hub").write_text("x", encoding="utf-8")
pathlib.Path("hub.json").write_text(json.dumps(dict(os.environ)), encoding="utf-8")
"""


@pytest.fixture
def checkout(tmp_path):
    """A checkout with the real runner, config and footage hub, beside the owner's own data folder."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    app, mine, temp, path = (tmp_path / name for name in ("app", "mine", "temp", "bin"))
    for folder in (mine, temp, path):
        folder.mkdir()
    (mine / "queue.db").write_text("the owner's", encoding="utf-8")
    for name in ("scripts/hud_footage.mjs", "frontend/playwright.config.ts", "frontend/e2e/support/footage_hub.py"):
        (app / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, app / name)
    # footage_hub.py takes one constant from the hub's package; the package itself is not what is tested here.
    (app / "agents" / "core").mkdir(parents=True)
    names = re.search(r"^SYSTEM_ENV = frozenset\(\{.+?\}\)$",
                      (ROOT / "agents" / "core" / "local_profiles.py").read_text(encoding="utf-8"), re.S | re.M)[0]
    (app / "agents" / "core" / "local_profiles.py").write_text(names, encoding="utf-8")
    (app / "agents" / "web" / "v2").mkdir(parents=True)
    (app / "agents" / "web" / "v2" / "index.html").write_text("<html></html>", encoding="utf-8")
    (app / "serve.py").write_text(SERVE, encoding="utf-8")
    package = app / "frontend" / "node_modules" / "@playwright" / "test"
    package.mkdir(parents=True)
    (package / "cli.js").write_text(PLAYWRIGHT, encoding="utf-8")
    (package / "index.mjs").write_text("export const defineConfig = (c) => c; export const devices = {};", encoding="utf-8")
    (app / "frontend" / "package.json").write_text('{"type": "module"}', encoding="utf-8")
    (package / "package.json").write_text('{"name": "@playwright/test", "type": "commonjs", "exports": "./index.mjs"}',
                                          encoding="utf-8")
    preload = tmp_path / "win32.cjs"
    preload.write_text(WIN32, encoding="utf-8")
    for name in ("npx", "npx.cmd", "npm", "npm.cmd"):
        (path / name).write_text("#!/bin/sh\necho started > npx-was-started\n", encoding="utf-8")
        (path / name).chmod(0o755)
    env = {**os.environ, **dict.fromkeys(("TMPDIR", "TEMP", "TMP"), str(temp)), "E2E_PYTHON": sys.executable,
           "PATH": f"{path}{os.pathsep}{os.environ['PATH']}", "JARVIS_HOME": str(mine), "JARVIS_USER_HOME": str(mine)}
    for name in ("FOOTAGE", "FOOTAGE_SOURCE", "FOOTAGE_RUN_DIR", "FOOTAGE_STILL", "E2E_PORT", "CI", "NODE_OPTIONS"):
        env.pop(name, None)

    def film(*args, windows=False):
        for left in ("calls.json", "hub.json"):
            (app / left).unlink(missing_ok=True)
        run_env = {**env, "NODE_OPTIONS": f"--require {preload.as_posix()}"} if windows else env
        done = subprocess.run([node, str(app / "scripts" / "hud_footage.mjs"), *args], env=run_env,
                              capture_output=True, text=True, encoding="utf-8", timeout=60, check=False)
        calls = app / "calls.json"
        return done, json.loads(calls.read_text(encoding="utf-8")) if calls.exists() else []

    film.app, film.mine, film.temp, film.node, film.env = app, mine, temp, node, env
    return film


def _untouched(checkout):
    assert [path.name for path in checkout.mine.iterdir()] == ["queue.db"]
    assert (checkout.mine / "queue.db").read_text(encoding="utf-8") == "the owner's"
    assert list(checkout.temp.iterdir()) == []


def test_on_windows_the_runner_starts_playwright_with_its_own_node_and_no_npx(checkout):
    done, calls = checkout("--source", "demo", "--shot", "hero", windows=True)
    (call,) = calls
    assert call["platform"] == "win32"
    assert Path(call["node"]).resolve() == Path(checkout.node).resolve()
    assert Path(call["cli"]).resolve() == checkout.app / "frontend" / "node_modules" / "@playwright" / "test" / "cli.js"
    assert call["args"] == ["test", "--project=footage", "-g", "hero"]
    assert not list(checkout.app.rglob("npx-was-started")), done.stderr


@pytest.mark.parametrize("args", [(), ("--shot", "hero"), ("--still",)], ids=["all", "one", "still"])
def test_a_demo_run_films_a_throwaway_hub_and_never_opens_the_owners_data(checkout, args):
    done, calls = checkout(*args, *([] if "--still" in args else ["--source", "demo"]))
    (call,) = calls
    assert call["source"] == "demo" and bool(call["still"]) is ("--still" in args)
    hub, run = call["hub"], Path(call["run"])
    assert Path(hub["JARVIS_HOME"]) == run / "home" and run.parent == checkout.temp
    assert str(checkout.mine) not in hub.values() and hub["PYTHON_DOTENV_DISABLED"] == "1"
    assert call["reuse"] is False       # a hub of the owner's that already listens is not filmed either
    assert not run.exists(), done.stderr
    _untouched(checkout)


def test_a_demo_take_started_without_the_runner_is_refused_before_any_hub_starts(checkout):
    cli = checkout.app / "frontend" / "node_modules" / "@playwright" / "test" / "cli.js"
    done = subprocess.run([checkout.node, str(cli)], cwd=checkout.app / "frontend", capture_output=True, text=True,
                          env={**checkout.env, "FOOTAGE": "1", "FOOTAGE_SOURCE": " Demo "}, encoding="utf-8",
                          timeout=60, check=False)
    assert done.returncode == 1 and "node scripts/hud_footage.mjs --source demo" in done.stderr
    assert not (checkout.app / "hub.json").exists()
    _untouched(checkout)


def test_the_still_is_demo_only_and_is_one_picture(checkout):
    for args in (("--still", "--source", "live"), ("--still", "--shot", "hero")):
        done, calls = checkout(*args)
        assert (done.returncode, calls) == (2, []) and "one picture of the demo sample" in done.stderr


def test_on_windows_every_command_the_owner_is_given_runs_in_powershell(checkout):
    """PowerShell 5, the one Windows comes with, has no ``&&`` and may refuse to run ``npm.ps1``."""
    shutil.rmtree(checkout.app / "frontend" / "node_modules")
    done, _calls = checkout(windows=True)
    assert done.returncode == 1 and "npm.cmd ci" in done.stderr and "&&" not in done.stderr
    (checkout.app / "agents" / "web" / "v2" / "index.html").unlink()
    done, _calls = checkout(windows=True)
    assert done.returncode == 1 and "npm.cmd run build" in done.stderr and "&&" not in done.stderr
    block = re.search(r"```powershell\n(.+?)```", RUNBOOK.read_text(encoding="utf-8").split("## Run it")[1], re.S)[1]
    commands = [line for line in block.splitlines() if line and not line.startswith("#")]
    assert commands and not [line for line in commands if "&&" in line or re.match(r"np[mx] ", line)]
    assert "node scripts\\hud_footage.mjs --source demo --seconds 16" in commands
