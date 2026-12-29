"""The real hub over one disposable home, for the memory map's browser lane (H206, H445).

``python memory_graph_hub.py PORT HOME`` starts the full application on 127.0.0.1:PORT with
every piece of its data under HOME. The spec starts it, stops it and starts it again on the
same HOME: that is the restart the map's edits must outlive. No model is reachable, nothing
is inherited from the developer's settings, and only loopback can be connected to.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from workspace_hub import scrubbed

ROOT = Path(__file__).resolve().parents[3]


def loopback_only(event: str, args: tuple) -> None:
    if event == "socket.connect" and isinstance(args[1], tuple) and args[1][0] not in ("127.0.0.1", "::1"):
        raise PermissionError("the memory map lane permits loopback only")


def environment(port: int, home: Path) -> dict[str, str]:
    for part in ("profile", "keys", "user", "vault", "tmp"):
        (home / part).mkdir(parents=True, exist_ok=True)
    env = {name: value for name, value in scrubbed(dict(os.environ)).items()
           if name.upper() not in {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"}
           and not name.upper().startswith("KNOWLEDGE_GRAPH_")}
    user = str(home / "user")
    env.update(
        HOME=user, USERPROFILE=user, APPDATA=user, LOCALAPPDATA=user, XDG_CONFIG_HOME=user,
        TEMP=str(home / "tmp"), TMP=str(home / "tmp"), TMPDIR=str(home / "tmp"),
        JARVIS_HOME=str(home / "profile"), JARVIS_USER_HOME=user, JARVIS_KEY_DIR=str(home / "keys"),
        JARVIS_OS_VAULT_PATH=str(home / "vault"), JARVIS_OS_REPOSITORY_DOCS="0",
        JARVIS_HOST="127.0.0.1", JARVIS_PORT=str(port), JARVIS_ROOT_PATH="", JARVIS_LOG_LEVEL="warning",
        JARVIS_USER_TOKEN="memory-map-user", JARVIS_ADMIN_TOKEN="memory-map-admin",
        # On, so that every write of the lane crosses the kernel and a halt can refuse one.
        JARVIS_ACTION_KERNEL="1",
        JARVIS_STRICT_LOCAL="1", JARVIS_LLM_WARMUP="0", JARVIS_MCP_AUTOCONNECT="0",
        JARVIS_OLLAMA_URL="http://127.0.0.1:9", JARVIS_LM_STUDIO_URL="http://127.0.0.1:9",
        NERVA_WORKSPACE_SCHEDULER="0", MEMORY_EMBED_TURNS="0", PYTHON_DOTENV_DISABLED="1",
        NO_PROXY="127.0.0.1,localhost,::1",
    )
    return env


def learn_two_skills() -> None:
    """What the agent leaves behind after two tasks the owner approved, by the loader's own
    path: generated into quarantine, recorded as the agent's, then approved. No model runs
    in this lane, so none could write them later."""
    from agents.core.paths import data_path
    from agents.core.skills.loader import SkillLoader
    from agents.core.skills.usage import SkillUsageStore

    loader = SkillLoader()
    loader.attach_usage(SkillUsageStore(path=data_path("learning", "skill_usage.json")))
    loader.discover()
    for task in ("tidy the meeting notes", "water the garden"):
        loader.generate_skill("jarvis", task, ["open it", "do it"])
        name = next(n for n in loader.skills if n.lower().startswith(task.split()[0]))
        if not loader.approve_generated_skill(name, loader.pending_skill_fingerprint(name)):
            raise SystemExit("the lane's skills could not be approved")


def main() -> None:
    port, home = int(sys.argv[1]), Path(sys.argv[2]).resolve()
    if not 1024 < port < 65536 or port == 8080:
        raise SystemExit("choose a separate loopback test port")
    env = environment(port, home)
    os.environ.clear()
    os.environ.update(env)
    sys.addaudithook(loopback_only)
    sys.path[:0] = [str(ROOT), str(ROOT / "agents")]

    import uvicorn

    from agents import web
    from agents.core import paths

    if paths.data_root().resolve() != home / "profile":
        raise SystemExit("the hub's data must stay in the disposable home")
    if not (home / "user" / "skills").exists():
        learn_two_skills()
    uvicorn.run(web.app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
