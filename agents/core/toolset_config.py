"""toolset_config.py — what each installed toolset is and where it is configured (H147).

One row per group of ``job_toolsets.CATALOG`` for the Skills page's Toolsets grid: what the
group does, which of its tools this hub registered, which need an approval, and the
settings, provider integrations, environment variables and Console pages that configure it.
Reading this changes nothing and grants nothing. An environment variable is reported as set
or not set, never by its value.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from typing import Any

from . import job_toolsets
from .env_config import other_spelling


@dataclass(frozen=True)
class _About:
    label: str
    about: str
    #: ``category.key`` of the settings that change how the group works.
    settings: tuple[str, ...] = ()
    #: The kind of provider integration behind it (``GET /api/admin/integrations``).
    integrations: str = ""
    #: Set in the hub's environment and read when it starts, so the page can only name them (it
    #: shows the ``NERVA_`` spelling).
    env: tuple[str, ...] = ()
    #: Console pages that hold the rest of its configuration.
    pages: tuple[str, ...] = ()
    #: H204: who does the work when one of its tools runs, and the kind of integration that
    #: lists the services which may (the Integrations page).
    served_by: str = "this hub"
    providers: str = ""


_ABOUT: dict[str, _About] = {
    "basic": _About("Basics", "Echo text and read the clock. There is nothing to configure."),
    "files": _About("Files", "Read, search and, with your approval, change files inside the folders you allow.",
                    env=("JARVIS_FILE_TOOLS", "JARVIS_FILE_ROOTS", "JARVIS_FILE_WRITE_ROOTS", "JARVIS_FILE_MAX_BYTES"),
                    pages=("files",)),
    "terminal": _About("Terminal", "Run one approved command on a target you allow.",
                       env=("JARVIS_TERMINAL_LOCAL_HOST", "JARVIS_TERMINAL_LOCAL_ROOTS", "JARVIS_TERMINAL_TARGETS",
                            "JARVIS_TERMINAL_TIMEOUT_S"), pages=("execution-targets", "terminal")),
    "video": _About("Video", "Describe a workspace video or a public video address with the configured model.",
                    integrations="video",
                    env=("JARVIS_VIDEO_ANALYSIS", "JARVIS_VIDEO_PROVIDER", "JARVIS_VIDEO_AUTO_PROXY")),
    "vision": _About("Vision", "Look at a picture and answer a question about it. A picture in a file also needs the "
                     "Files group, and one at a web address the Web group. A picture leaves this computer for an "
                     "image model only with your approval.",
                     env=("JARVIS_VLM_BACKEND", "JARVIS_VLM_MODEL", "JARVIS_VLM_URL")),
    "web": _About("Web", "Search the web and read pages.", integrations="search",
                  settings=("llm.tool_loop_web_search_cap",),
                  env=("JARVIS_WEB_BACKEND", "JARVIS_WEB_PROVIDER_TIER", "JARVIS_WEB_BLOCKED_DOMAINS")),
    "recall": _About("Recall", "Search past sessions and the memory of the household.",
                     settings=("memory.recall_enabled", "memory.recall_top_k", "memory.recall_query_rewrite"),
                     pages=("long-term-memory",)),
    "code": _About("Code", "Run code in the sandbox.",
                   settings=("llm.execute_code", "llm.execute_code_mode", "llm.execute_code_sessions",
                             "llm.execute_code_image", "llm.execute_code_target", "llm.execute_code_project_root",
                             "security.sandbox_timeout", "security.sandbox_memory"), pages=("sandbox",)),
    "skills": _About("Skills", "List and read skills, and propose a change to one for your approval.",
                     settings=("llm.skills_in_prompt", "skills.auto_generate"), pages=("pending-skills",)),
    "skill_scripts": _About("Skill scripts", "Run a script a skill ships, in a closed container and with your approval. "
                            "It needs Docker.", settings=("security.sandbox_timeout", "security.sandbox_memory"),
                            pages=("skills-import",)),
    "planning": _About("Planning", "Plan desktop and operator work before any of it runs.",
                       pages=("desktop-allowlist",)),
    "desktop": _About("Desktop", "Run an approved plan on this computer's desktop.",
                      env=("JARVIS_DESKTOP_HOST", "JARVIS_DESKTOP_ISOLATED"), pages=("desktop-allowlist",)),
    "image": _About("Images", "Propose an image from the local generator or a paid provider you approve.",
                    env=("JARVIS_LOCAL_IMAGE_GENERATION", "JARVIS_LOCAL_IMAGE_PROVIDERS",
                         "JARVIS_LOCAL_IMAGE_DEFAULT_BACKEND", "JARVIS_COMFYUI_URL", "JARVIS_COMFYUI_CHECKPOINT"),
                    pages=("images",)),
    "voice": _About("Voice", "Make a sound clip for you, or say one thing aloud on a room's speaker. A cloud voice "
                             "and a speaker wait for your approval.",
                    settings=("voice.tts_voice", "voice.speech_server_url", "voice.speech_server_model",
                              "voice.speech_server_voice", "voice.stt_engine", "voice.stt_server_url",
                              "voice.stt_server_model", "voice.stt_model_size", "voice.local_only"),
                    env=("JARVIS_MEDIA_DIRECTOR",), pages=("media-director",)),
    "notes": _About("Memory notes", "Keep and change the short notes an agent works with.",
                    settings=("memory.core_enabled", "memory.write_approval"), pages=("long-term-memory",)),
    "checklist": _About("Checklist", "Keep a checklist during one turn. There is nothing to configure."),
    "canvas": _About("Canvas", "Point at a part of the open canvas.", pages=("mission-canvas",)),
    "cronjob": _About("Scheduled jobs", "Propose, list and change scheduled jobs.",
                      settings=("autonomy.allow_agent_scheduling",), pages=("jobs",)),
}
_UNDESCRIBED = _About("", "No description yet.")
_SERVED: dict[str, tuple[str, str]] = {
    "files": ("this computer", ""),
    "terminal": ("this computer, or a target you allowed", ""),
    "video": ("the video model you set", ""),
    "vision": ("the image model you set; a picture leaves this computer only with your approval", ""),
    "web": ("a search service, and the sites it reads", "search"),
    "code": ("a closed container on this computer", ""),
    "skill_scripts": ("a closed container on this computer", ""),
    "desktop": ("this computer's desktop", ""),
    "image": ("the picture generator on this computer, or a service you approve for that picture", "image"),
    "voice": ("the voice on this computer, or a cloud voice you approve", "voice"),
}


def about(group: str) -> _About:
    """What is known of one toolset."""
    served_by, providers = _SERVED.get(group, ("this hub", ""))
    return replace(_ABOUT.get(group, _UNDESCRIBED), served_by=served_by, providers=providers)


def _is_set(name: str) -> bool:
    return any(os.environ.get(spelling, "").strip() for spelling in (name, other_spelling(name)) if spelling)


def grid(server: Any) -> list[dict]:
    """Every toolset of the catalog over what ``server`` (the ToolRPC server, or None) registered."""
    registered = {row["name"]: bool(row.get("gated")) for row in server.tools()} if server is not None else {}
    rows = []
    for key, names in job_toolsets.CATALOG.items():
        about_it = about(key)
        rows.append({
            "id": key, "label": about_it.label or key, "about": about_it.about,
            "available": all(name in registered for name in names),
            "tools": [{"name": name, "available": name in registered, "approval": registered.get(name, False)}
                      for name in names],
            "settings": [dict(zip(("category", "key"), s.split(".", 1), strict=True)) for s in about_it.settings],
            "integrations": about_it.integrations or None,
            "env": [{"name": other_spelling(name) or name, "set": _is_set(name)} for name in about_it.env],
            "pages": list(about_it.pages),
        })
    return rows
