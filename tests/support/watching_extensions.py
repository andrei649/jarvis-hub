"""Activated extensions that watch events, in a pretended container (H567, H615).

The runtime, the consent and every gate are the product's. Pretended is the container: it says
what the extension declares, and for an event it notes what it was given and then does what the
test asks (``behave``). It can be cancelled, as ``DockerSandboxRunner`` can.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

from agents.core.extensions.consent import ExtensionConsentStore
from agents.core.extensions.manifest import parse_manifest
from agents.core.extensions.runtime import RESULT_PREFIX, ExtensionRuntime
from tests.test_extension_runtime import _Execution, _Packages, _Profile


def watcher(ident: str, *events: str, tools=()) -> dict:
    """The manifest of an extension that watches *events*."""
    return {"manifest_version": 1, "api_version": 1, "id": ident, "version": "1.0.0",
            "capabilities": [*(["tools"] if tools else []), "events.observe"], "tools": list(tools), "commands": [],
            "events": sorted(events), "requires": {"extensions": {}, "python": {}}}


class Container:
    """Stands in for Docker: one call of ``run`` is one container."""

    def __init__(self) -> None:
        self.declared: dict[str, dict] = {}
        self.told: list[tuple[str, dict]] = []       # (extension, payload), when its container starts
        self.done: list[tuple[str, dict]] = []       # the same, when it ended by itself
        self.cancelled: list[tuple[str, dict]] = []  # the same, when it was stopped from outside
        self.behave = None                           # async (extension, payload) -> exit code or None

    async def run(self, command, *, container_name):
        source, contract = Path(command[2]), Path(command[3])
        ident = source.joinpath("main.py").read_text(encoding="utf-8").removeprefix("# ")
        given = contract / "input.json"
        if not given.exists():
            manifest = self.declared[ident]
            registered = {"tools": [f"{ident}.{name}" for name in manifest["tools"]], "commands": [],
                          "events": manifest["events"]}
            return _Execution(0, RESULT_PREFIX + json.dumps({"ok": True, "registered": registered}))
        told = (ident, json.loads(given.read_text(encoding="utf-8"))["payload"])
        self.told.append(told)
        try:
            code = await self.behave(*told) if self.behave is not None else None
        except asyncio.CancelledError:
            self.cancelled.append(told)
            raise
        self.done.append(told)
        return _Execution(code or 0, "")

    def heard(self, ident: str) -> list[str]:
        return [payload["event"] for who, payload in self.told if who == ident]


class _Store:
    def __init__(self, root: Path) -> None:
        self.root, self.packages = root, {}

    def require_runnable(self, name):
        if name not in self.packages:
            self.packages[name] = _Packages(self.root / name, f"# {name}")
            self.packages[name].write(f"# {name}", name=name)
        return self.packages[name].require_runnable(name)


def watching_runtime(root: Path, *manifests: dict, consent: ExtensionConsentStore | None = None) -> SimpleNamespace:
    """A runtime whose owner agreed to *manifests*; ``await activate()`` turns them on."""
    container = Container()
    store = consent if consent is not None else ExtensionConsentStore(root / "consent.json")
    runtime = ExtensionRuntime(packages=_Store(root / "packages"), profile=_Profile(), runtime_root=root / "runs",
                               runner=container, consent=store, enabled=lambda: True)
    for manifest in manifests:
        container.declared[manifest["id"]] = manifest
        store.grant(parse_manifest(manifest))

    async def activate():
        for manifest in manifests:
            await runtime.activate(parse_manifest(manifest))

    return SimpleNamespace(runtime=runtime, container=container, consent=store, activate=activate)
