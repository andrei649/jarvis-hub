"""One hub for the extension tests: the real routes, stores, promotion path, sandbox contract and
runtime, driven through the ``nerva`` command line. What is not real is said here:

* the container: ``LocalRunner`` runs the commands the hub builds with this interpreter;
* the approval queue: a list. ``accept`` hands a card to the executor the worker uses.
"""
from __future__ import annotations

import io
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from agents import web
from agents.cli.client import HubClient, HubError
from agents.cli.nerva import Context, main
from agents.core.acquisition.managed_signing import ManagedSigningKeyStore
from agents.core.acquisition.runtime import AcquisitionRuntime
from agents.core.acquisition.sandbox_profile import AcquisitionSandboxProfile
from agents.core.autonomy import irreversible
from agents.core.commands import CommandRegistry
from agents.core.extensions.activation_hints import ActivationHintStore
from agents.core.extensions.consent import ExtensionConsentStore
from agents.core.routers import autonomy, extension_packages, plugins
from agents.core.skills.marketplace import SkillMarketplace
from agents.core.tool_rpc import ToolRPCServer
from tests.test_h566_h571_extension_install import (
    DESCRIPTOR,
    PINNED_IMAGE,
    SOURCE,
    TEST,
    LocalRunner,
    author,
)

ADMIN = {"X-Admin-Token": "a", "X-User-Token": "u"}


class OverApp(HubClient):
    """The CLI's client over the test app instead of a socket; an error reads as the real one's."""

    def __init__(self, http, headers):
        self.http, self.sent, self.calls = http, headers, []

    def request(self, method, path, body=None, **_kw):
        self.calls.append((method, path, body))
        got = self.http.request(method, path, headers=self.sent, **({} if body is None else {"json": body}))
        data = got.json() if got.content else None
        if got.status_code >= 400:
            words = next((data[key] for key in ("detail", "error", "reason") if isinstance(data.get(key), str) and data[key]),
                         str(got.status_code))
            raise HubError(got.status_code, words, code=str(data.get("reason") or ""))
        return data


class Tty(io.StringIO):
    def isatty(self):
        return True


class Rig:
    def __init__(self, tmp_path, monkeypatch):
        self.tmp, self.patch = tmp_path, monkeypatch
        monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
        monkeypatch.setattr(web, "USER_TOKEN", "u")
        monkeypatch.setattr(web, "ADMIN_TOKEN", "a")
        ManagedSigningKeyStore(root=tmp_path / "acquisition" / "signing").provision(
            key_id="owner", version=1, key=b"k" * 32)
        (tmp_path / "scratch").mkdir()
        self.runner = LocalRunner(tmp_path / "scratch")
        monkeypatch.setattr(plugins, "_extension_sandbox_runner", lambda: self.runner)
        self.rpc = ToolRPCServer()
        self.tasks: dict[int, dict] = {}
        self.closed: set[int] = set()
        self.market = SkillMarketplace(skills_dir=str(tmp_path / "skills"), db_path=str(tmp_path / "market.db"))
        self.boot()

    def boot(self):
        """A hub on this data folder; called again, a restart."""
        self.acquisition = AcquisitionRuntime(enabled=lambda: True, root=self.tmp / "acquisition",
                                              commands=CommandRegistry())
        self.acquisition.bind_promotion(
            tool_rpc=self.rpc, marketplace=self.market, kernel_gate=lambda _payload: "queue",
            profile=AcquisitionSandboxProfile(image=PINNED_IMAGE))
        self.broker = self.acquisition.ensure_promotion()
        self.packages = self.acquisition.package_store
        self.runtime = self.acquisition.extensions()
        self.runtime.runner = self.runner
        queue = SimpleNamespace(mediation_mode="off", pending_decisions=self._waiting, get=self._task)
        self.orch = SimpleNamespace(autonomy=SimpleNamespace(govern_enqueue=self._enqueue, queue=queue),
                                    autonomy_queue=queue, acquisition=self.acquisition, intent_log=None)
        self.patch.setattr(web, "orch", self.orch)
        app = FastAPI()
        app.include_router(plugins.router)
        app.include_router(extension_packages.router)
        app.include_router(autonomy.router)
        self.http = TestClient(app)
        self.http.__enter__()

    def restart(self):
        self.close()
        self.rpc = ToolRPCServer()
        self.boot()

    def close(self):
        self.http.__exit__(None, None, None)

    # ── the queue ────────────────────────────────────────────────────────────
    def _enqueue(self, **task):
        self.tasks[len(self.tasks) + 1] = task
        return len(self.tasks)

    def _task(self, ident):
        found = self.tasks.get(ident)
        return found and SimpleNamespace(id=ident, status="done" if ident in self.closed else "blocked", **found)

    def _waiting(self, *, kind=None, limit=100):
        return [self._task(ident) for ident, task in self.tasks.items()
                if ident not in self.closed and kind in (None, task["kind"])][:limit]

    def accept(self, ident=None, *, by="owner", decision="accept"):
        ident = ident or len(self.tasks)
        self.closed.add(ident)
        task = self.tasks[ident]
        return self.run(irreversible.execute, SimpleNamespace(
            id=ident, kind=task["kind"], payload=dict(task["payload"]), decided_by=by, decision=decision), orch=self.orch)

    def run(self, call, *args, **kwargs):
        """An async function of the hub, on the hub's own loop."""
        async def go():
            return await call(*args, **kwargs)

        return self.http.portal.call(go)

    # ── the owner ────────────────────────────────────────────────────────────
    def nerva(self, *args, answer=None, headers=ADMIN):
        out, err = io.StringIO(), io.StringIO()
        inp = io.StringIO("") if answer is None else Tty(answer)
        self.client = OverApp(self.http, headers)
        code = main(["extensions", *map(str, args)], context=Context(
            environ={}, inp=inp, out=out, err=err, client_factory=lambda _env: self.client))
        return SimpleNamespace(code=code, out=out.getvalue(), err=err.getvalue(), all=out.getvalue() + err.getvalue())

    def call(self, tool, args):
        return self.run(self.rpc.handle, {"tool": tool, "args": args})

    def consents(self):
        return ExtensionConsentStore().granted_ids()

    def hints(self):
        return tuple(hint.manifest.id for hint in ActivationHintStore().read_all())

    def package_files(self):
        root = self.tmp / "acquisition" / "packages"
        return sorted(path.relative_to(root).as_posix() for path in root.rglob("*")
                      if path.is_file() and path.parent != root)


__all__ = ["ADMIN", "DESCRIPTOR", "SOURCE", "TEST", "Rig", "author"]
