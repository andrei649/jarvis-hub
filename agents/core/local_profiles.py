"""Discover running profiles on this installation for an explicit local owner request."""
from __future__ import annotations

import time
from collections.abc import Mapping
from http.client import HTTPConnection, HTTPException
from pathlib import Path

from agents.core import profile_endpoint as endpoint
from agents.core.paths import (
    PROFILE_ENV,
    data_root,
    install_root,
    profile_error,
    profile_name,
    profiles_root,
)


class ProfileError(ValueError):
    pass


def _linked(path: Path) -> bool:
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def _base(environ: Mapping[str, str]) -> Path:
    root = profiles_root(install_root(environ))
    if _linked(root) or (root.exists() and not root.is_dir()):
        raise ProfileError("profile directory is linked or is not a directory")
    return root


def _name(name: str) -> str:
    if name != name.strip() or name == "default" or not name:
        raise ProfileError("use a non-default profile name without surrounding spaces")
    refused = profile_error({PROFILE_ENV: name})
    if refused:
        raise ProfileError(refused)
    return name


def _selected(environ: Mapping[str, str]) -> str:
    raw = str(environ.get(PROFILE_ENV, "") or "")
    if raw != raw.strip():
        raise ProfileError("selected profile name must not have surrounding spaces")
    refused = profile_error(environ)
    if refused:
        raise ProfileError(refused)
    return profile_name(environ) or "default"


def status(environ: Mapping[str, str]) -> dict:
    active = _selected(environ)
    root = data_root(environ)
    if active != "default":
        _base(environ)
        if _linked(root):
            raise ProfileError("selected profile path is linked")
    return {"active": active, "data_root": str(root),
            "exists": root.is_dir()}


def list_profiles(environ: Mapping[str, str]) -> dict:
    active = _selected(environ)
    base = _base(environ)
    names = ["default"]
    if base.exists():
        for path in base.iterdir():
            if (path.name == path.name.strip() and path.name != "default"
                    and profile_error({PROFILE_ENV: path.name}) is None):
                if _linked(path):
                    raise ProfileError(f"profile path is linked: {path.name}")
                if path.is_dir():
                    names.append(path.name)
    return {"active": active, "profiles": [
        {"name": name, "data_root": str(data_root({**environ, PROFILE_ENV: name})),
         "active": name == active} for name in sorted(names)
    ]}


def create(environ: Mapping[str, str], name: str) -> dict:
    _selected(environ)
    _name(name)
    base = _base(environ)
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    root = base / name
    if _linked(base) or _linked(root):
        raise ProfileError("profile path is linked")
    root.mkdir(mode=0o700, exist_ok=False)
    return {"name": name, "data_root": str(root), "created": True}


def _origin(env: Mapping[str, str], root: Path, installation: str, deadline: float) -> str | None:
    try:
        port, marker = endpoint.read(env)
        host = endpoint.browser_host(root, installation)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        # No proxy, redirects, credentials or URLs supplied by a sibling profile.
        connection = HTTPConnection("127.0.0.1", port, timeout=min(remaining, 0.6))
        try:
            connection.request("GET", "/healthz", headers={
                "Host": f"{host}:{port}", endpoint.HEADER: "probe",
            })
            response = connection.getresponse()
            expected = "default" if env[PROFILE_ENV] == "default" else marker
            if response.status == 200 and response.getheader(endpoint.HEADER) == expected:
                return f"http://{host}:{port}"
        finally:
            connection.close()
    except (OSError, RuntimeError, ValueError, HTTPException):
        return None
    return None


def discover(environ: Mapping[str, str], installation: str) -> dict:
    inventory = list_profiles(environ)
    rows = sorted(inventory["profiles"], key=lambda row: (not row["active"], row["name"] != "default"))
    deadline = time.monotonic() + 3
    profiles = []
    for row in rows[:32]:
        if time.monotonic() >= deadline:
            break
        name = row["name"]
        origin = _origin({**environ, PROFILE_ENV: name}, Path(row["data_root"]), installation, deadline)
        profiles.append({"name": name, "origin": origin})
    return {"active": inventory["active"], "profiles": profiles, "truncated": len(profiles) < len(rows)}
