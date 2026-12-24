"""
config.py — Jarvis configuration loader.

Loads agents.yaml and provides typed access to all config values.
Also the single home for storage location + tunable limits (audit Q4).
"""

from pathlib import Path
from typing import Optional

import yaml

from agents.core.config_read_errors import report_unreadable
from agents.core.llm.model_config import agent_model
from agents.core.paths import data_root  # config.py defines its own data_path() below
from agents.core.yaml_fast import safe_load

# ── storage location + tunable limits (Q4) ───────────────────────────────────
# Root directory for on-disk state (JSON stores, SQLite DBs, logs). Override
# with the JARVIS_MEMORY_DIR env var.
MEMORY_DIR = data_root()

NOTES_MAX_LEN = 20_000             # max chars of a session note (H10.21)
ROOM_HISTORY_CAP = 200             # max messages kept per chat room (H10.20)
RUN_HISTORY_MAX_PER_AGENT = 100    # workflow run-history ring per agent (H10.17)


def data_path(*parts: str) -> Path:
    """Build a path under the memory dir, e.g. ``data_path('widgets.json')``."""
    return MEMORY_DIR.joinpath(*parts)


class AgentConfig:
    def __init__(self, data: dict):
        self.id: str = data.get("id", "")
        self.name: str = data.get("name", self.id)
        self.status: str = data.get("status", "active")
        self.model: str = agent_model(data)

        channel_val = data.get("channel", "")
        if isinstance(channel_val, str):
            self.channel = channel_val
        else:
            self.channel = channel_val.get("primary", "voice")
        hb_raw = data.get("heartbeat", False)
        self.heartbeat = hb_raw
        self.has_heartbeat: bool = hb_raw is not False and hb_raw != "no"
        self.tier: str = data.get("tier", "foundation")
        self.llm_policy: str = data.get("llm_policy", "auto")
        # H23.2 — optional per-agent approved-model allowlist (model pinning /
        # reproducibility). Empty = unrestricted (today's behavior); when set, the
        # router refuses to run this agent on a model not on the list.
        self.approved_models: list[str] = data.get("approved_models", []) or []

        # Plugin permissions this agent needs
        self.plugins: list[str] = data.get("plugins", [])
        # Hermes absorption 3b — optional least-privilege list of tool names / glob patterns
        # the model loop may offer this agent. Absent (None) = whatever the surface posture
        # allows; present = that posture narrowed to these names (never widened).
        raw_tools = data.get("tools")
        self.tools: list[str] | None = (
            [str(item) for item in raw_tools] if isinstance(raw_tools, list) else None
        )


class JarvisConfig:
    def __init__(self, path: str = "agents/_system/agents.yaml"):
        # A relative path is anchored on the app root (repo checkout in dev,
        # PyInstaller bundle when frozen) instead of the CWD — identical when
        # running from the repo root, but works from anywhere / as an exe.
        p = Path(path)
        if not p.is_absolute():
            from .paths import app_root
            p = app_root() / p
        self.path = p
        self.agents: dict[str, AgentConfig] = {}
        self.general: dict = {}
        self.plugins: dict = {}
        self.bench: dict = {}
        #: H498: {agent id: what the administrator pinned over these files, and from which file}.
        self.pinned: dict[str, dict] = {}
        self._has_good_config = False
        self._load()

    def _load(self):
        from .env_config import env_flag

        public_profile = env_flag("NERVA_PUBLIC_PROFILE") and self.path.name == "agents.yaml"
        target_path = self.path.with_name("agents.public.yaml") if public_profile else self.path

        if not target_path.exists():
            if self._has_good_config:
                report_unreadable(target_path, FileNotFoundError(str(target_path)))
                return
            raise FileNotFoundError(f"Config not found: {target_path}")

        try:
            data = safe_load(target_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError(f"{target_path.name} must contain a mapping")
            agent_rows = data.get("agents", {})
            if not isinstance(agent_rows, dict) or (public_profile and not agent_rows):
                raise ValueError("agents must contain a non-empty mapping" if public_profile else "agents must contain a mapping")
            for agent_id, agent_data in agent_rows.items():
                if not isinstance(agent_data, dict):
                    raise ValueError(f"agent {agent_id!r} must contain a mapping")
            if public_profile:
                from .llm.hybrid_router import LOCAL_ONLY_AGENTS

                forbidden = sorted(
                    agent_id
                    for agent_id, agent_data in agent_rows.items()
                    if agent_id in LOCAL_ONLY_AGENTS
                    or agent_data.get("llm_policy") == "local"
                    or agent_data.get("channel") == "local-only"
                )
                if forbidden:
                    raise ValueError(
                        f"agents.public.yaml must not expose local-only agents: {', '.join(forbidden)}"
                    )
                merged_rows = agent_rows
            else:
                # H202: the owner's roster (agents they created, renamed or retired) lies over
                # the shipped registry; an unreadable roster is reported and leaves it alone.
                from .agent_roster import merge_rows

                merged_rows = merge_rows(agent_rows)
            from . import managed_agents

            merged_rows, pinned = managed_agents.over(merged_rows)
            agents = {}
            for agent_id, agent_data in merged_rows.items():
                agents[agent_id] = AgentConfig({**agent_data, "id": agent_id})
            for section in ("general", "plugins", "bench"):
                if not isinstance(data.get(section, {}) or {}, dict):
                    raise ValueError(f"{section} must contain a mapping")
        except (OSError, UnicodeError, yaml.YAMLError, AttributeError, TypeError, ValueError) as exc:
            report_unreadable(target_path, exc)
            if self._has_good_config:
                return
            raise RuntimeError(f"Config {target_path} is unreadable; refusing startup") from exc

        self.agents = agents
        self.pinned = pinned
        self.general = data.get("general", {}) or {}
        self.plugins = data.get("plugins", {}) or {}
        self.bench = {} if public_profile else (data.get("bench", {}) or {})
        self._has_good_config = True

    def get_promotion_rules(self) -> dict:
        """Derive bench-promotion rules from agents.yaml `bench:` entries that
        declare a machine-readable `triggers_on` source + `threshold`."""
        rules = {}
        for bench_id, entry in self.bench.items():
            if not isinstance(entry, dict):
                continue
            source = entry.get("triggers_on")
            if not source:
                continue
            rules[bench_id] = {
                "source": source,
                "threshold": int(entry.get("threshold", 20)),
                "window_days": int(entry.get("window_days", 30)),
            }
        return rules

    def get_active_agents(self) -> list[AgentConfig]:
        return [a for a in self.agents.values() if a.status == "active"]

    def get_agent(self, agent_id: str) -> Optional[AgentConfig]:
        return self.agents.get(agent_id)
