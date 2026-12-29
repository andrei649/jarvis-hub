"""Start the real hub for the short browser check (``playwright.smoke.config.ts``).

A chat turn needs a model, so this runs ``tests/support/fake_openai_server.py`` on a free
loopback port and points the hub's LM Studio address at it. As in ``workspace_hub.py``, the hub
gets a new empty home and none of the developer's keys, hub settings or ``.env``: the check
gives the same answer on every machine and never touches the developer's own data. A proxy on a
closed port keeps the hub's own web requests from leaving the machine.

The hub's output is in ``frontend/e2e/.results/smoke-hub.log`` after a run. The home is
deleted when the hub stops; one left by a killed run (Playwright kills on Windows) goes with the
first run twelve hours later.

Usage (from the repository root): ``python frontend/e2e/support/smoke_hub.py <port>``
"""

from __future__ import annotations

import os
import re
import shutil
import sys
import tempfile
import time
from contextlib import suppress
from pathlib import Path

from workspace_hub import REPO, run_hub, scrubbed

sys.path.insert(0, str(REPO / "tests" / "support"))

from fake_openai_server import FakeOpenAIServer  # noqa: E402 — found through the path above

CLOSED = "http://127.0.0.1:9"
#: What the model of this check always says (``e2e/smoke.spec.ts`` looks for it).
ANSWER = "The smoke lamp is green."


class OneAnswer(FakeOpenAIServer):
    """The stand-in model, without its choice of an answer by the words of the prompt: what the hub
    writes before the question changes with every release."""

    def reply(self, system: str, prompt: str) -> str:
        return ANSWER


#: Beyond what the Workspace lane drops: any variable named like a key, and the machine's proxies.
PRIVATE = re.compile(r"KEY|TOKEN|SECRET|PASSW|CREDENTIAL|PROXY", re.IGNORECASE)


RUN_PREFIX = "nerva-e2e-smoke-"
KEEP_SECONDS = 12 * 60 * 60


def remove_old_runs() -> None:
    for left in Path(tempfile.gettempdir()).glob(f"{RUN_PREFIX}*"):
        with suppress(OSError):  # gone already, or not ours to remove
            if time.time() - left.stat().st_mtime > KEEP_SECONDS:
                shutil.rmtree(left)


def hub_environment(run_dir: Path, *, port: int, model_url: str) -> dict[str, str]:
    env = {name: value for name, value in scrubbed(dict(os.environ)).items() if not PRIVATE.search(name)}
    for name in ("home", "keys"):
        (run_dir / name).mkdir()
    env.update({
        "PYTHON_DOTENV_DISABLED": "1",
        "PYTHONUNBUFFERED": "1",
        "JARVIS_HOME": str(run_dir / "home"),
        "JARVIS_KEY_DIR": str(run_dir / "keys"),
        "JARVIS_PORT": str(port),
        "JARVIS_LOG_LEVEL": "warning",
        "JARVIS_LLM_WARMUP": "0",
        "JARVIS_LM_STUDIO_URL": model_url,
        "JARVIS_OLLAMA_URL": CLOSED,
        "HTTP_PROXY": CLOSED, "HTTPS_PROXY": CLOSED, "ALL_PROXY": CLOSED,
        "NO_PROXY": "127.0.0.1,localhost",
    })
    return env


def main(argv: list[str]) -> int:
    port = int(argv[0])
    results = REPO / "frontend" / "e2e" / ".results"
    results.mkdir(parents=True, exist_ok=True)
    log = results / "smoke-hub.log"
    log.unlink(missing_ok=True)
    remove_old_runs()
    with OneAnswer() as model, \
            tempfile.TemporaryDirectory(prefix=RUN_PREFIX, ignore_cleanup_errors=True) as run_dir:
        return run_hub(hub_environment(Path(run_dir), port=port, model_url=model.url), log, "smoke_hub.py")


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
