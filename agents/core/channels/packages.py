"""packages.py — the messengers that extension packages add: which there are, and which are on (H091).

A channel of a package runs only when all of this holds, and each part is the owner's own act:

1. the package was installed on an approval card and activated, under a consent whose screen named the
   service, the keys and the governed kinds of the channel (``docs/EXTENSIONS.md``);
2. the keys it needs were entered;
3. the owner turned it on (:meth:`PackagedChannels.enable`). It is off until then, also after an update
   whose declaration is another one: the switch is stored with the revision of the consent it was
   given under, so a new agreement starts with the channel off.

Withdrawing the consent turns it off, and every request asks for the consent again besides. The switch
and the service's page mark are in ``<data>/extensions/channels.json``, the keys in the hub's encrypted
store under the channel *and the host* they were entered for: a declaration that names another host finds
no key. All of it lies below the data folder, so a profile has channels of its own.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..extensions.manifest import ChannelDeclaration, ExtensionManifest
from ..extensions.runtime import ExtensionRuntimeError
from ..http_client import PluginTimeouts, RequiredEgressHTTPClient
from ..persistence import JsonStore
from . import catalog
from .packaged import MAX_CURSOR, PackagedChannel, descriptor_of

logger = logging.getLogger("jarvis.channels.packages")

PLUGIN = "packaged-channels"
KEY_PREFIX = "integration.channel."
#: How long turning a channel on waits to say whether the service answered.
FIRST_ANSWER_SECONDS = 45.0
_REVISION = re.compile(r"[0-9a-f]{64}")

#: What the short words of a failure mean, for the owner.
_WHY = {
    "missing_key": "a key it needs is not set",
    "pairing_off": "sender pairing is switched off (NERVA_CHANNEL_PAIRING=0), and this channel has no other way to "
                   "know who may write",
    "unauthorized": "the service does not accept the key", "forbidden": "the service refuses the key",
    "not_found": "the service does not know the address the package asked for",
    "network": "the service cannot be reached", "timeout": "the service did not answer in time",
    "proxy_error": "the proxy did not open the way to the service", "tls_error": "the connection could not be verified",
    "rate_limited": "the service asked to wait", "server_error": "the service has a fault",
    "consent_required": "your agreement was withdrawn", "consent_changed": "the agreement is another one than when it was turned on",
    "extensions_disabled": "acquired packages are switched off (acquisition.enabled)",
    "package_unavailable": "the package is no longer installed", "package_changed": "the package was installed again: activate it",
    "version_mismatch": "another version of the package was installed: activate it", "bad_request": "the package asked for a request that Nerva does not make",
    "key_in_body": "the package put a key into a message", "bad_answer": "the package could not read the service's answer",
    "page_too_large": "the service sent more at once than Nerva reads", "extension_failed": "the package's code failed",
    "egress_refused": "outgoing requests are stopped",
}


class UnknownChannel(KeyError):
    """No activated package declares this channel or key."""


@dataclass(frozen=True)
class Declared:
    """A channel of an activated package, and the agreement it stands under."""

    id: str
    manifest: ExtensionManifest
    channel: ChannelDeclaration
    grant_revision: str
    package_hash: str


class ChannelSwitches(JsonStore):
    """Which packaged channels the owner turned on, under which agreement, and where each stopped reading."""

    def _serialize(self) -> dict:
        return {"version": 1, "channels": self._rows}

    def _deserialize(self, raw: Any) -> None:
        rows = raw.get("channels") if isinstance(raw, dict) and raw.get("version") == 1 else None
        self._rows: dict[str, dict] = {
            name: {"grant_revision": row["grant_revision"], "on": row.get("on") is True,
                   "cursor": row.get("cursor") if isinstance(row.get("cursor"), str) and len(row["cursor"]) <= MAX_CURSOR else None}
            for name, row in (rows.items() if isinstance(rows, dict) else ())
            if isinstance(row, dict) and isinstance(row.get("grant_revision"), str) and _REVISION.fullmatch(row["grant_revision"])}

    def row(self, channel: str) -> dict:
        with self._lock:
            return dict(self._rows.get(channel) or {})

    def on(self, channel: str, grant_revision: str) -> bool:
        row = self.row(channel)
        return row.get("on") is True and row.get("grant_revision") == grant_revision

    def set(self, channel: str, grant_revision: str, on: bool) -> None:
        with self._lock:
            before = self._rows.get(channel) or {}
            kept = before.get("cursor") if before.get("grant_revision") == grant_revision else None
            self._rows[channel] = {"grant_revision": grant_revision, "on": on, "cursor": kept}
            self._save()

    def keep_cursor(self, channel: str, cursor: str | None) -> None:
        with self._lock:
            if channel in self._rows:
                self._rows[channel]["cursor"] = cursor
                self._save()

    def forget(self, extension: str) -> list[str]:
        """Turn off, and drop, every channel of *extension*. Their ids."""
        prefix = f"{catalog.PACKAGED_PREFIX}{extension}-"
        with self._lock:
            gone = [name for name in self._rows if name.startswith(prefix)]
            for name in gone:
                del self._rows[name]
            if gone:
                self._save()
        return gone


def _key_name(found: Declared, name: str) -> str:
    if all(item.name != name for item in found.channel.secrets):
        raise UnknownChannel(name)
    return f"{KEY_PREFIX}{found.id}@{found.channel.api_host}.{name}"


def stored_keys(found: Declared) -> dict[str, str]:
    """The keys entered for this channel and this host."""
    from agents.core import integration_keys

    if not found.channel.secrets or not integration_keys._store_path().exists():
        return {}
    store = integration_keys._store()
    held = {item.name: store.get(_key_name(found, item.name)) for item in found.channel.secrets}
    return {name: value for name, value in held.items() if value}


class _Steps:
    """The package's code, reached through the extension runtime and all of its gates."""

    def __init__(self, service: PackagedChannels, found: Declared) -> None:
        self._service, self._found = service, found
        self._activating = asyncio.Lock()

    def ready(self) -> None:
        self._runtime().require_channel(self._found.id, self._found.grant_revision)

    def _runtime(self) -> Any:
        acquisition = getattr(self._service.orch, "acquisition", None)
        runtime = acquisition.composed_extensions() if acquisition is not None else None
        if runtime is None:
            raise ExtensionRuntimeError("extensions_disabled")
        return runtime

    async def step(self, step: str, data: dict, *, then: dict | None = None) -> Any:
        if step in ("poll", "send") and self._service.stopped():
            raise ExtensionRuntimeError("egress_refused")   # what it describes would not be sent: do not run it
        async with self._activating:
            try:
                self.ready()
            except ExtensionRuntimeError as exc:
                if exc.reason != "channel_not_activated":
                    raise
                # The hub restarted. The same package is activated again, under the same agreement: both
                # are pinned, so this can bring back only what the owner had activated.
                await self._runtime().activate(self._found.manifest, expected_package_hash=self._found.package_hash,
                                               expected_grant_revision=self._found.grant_revision)
        return await self._runtime().channel_step(self._found.id, step, data, then=then,
                                                  grant_revision=self._found.grant_revision)


class PackagedChannels:
    def __init__(self, orch: Any, gateway: Any, *, path: Path | None = None) -> None:
        from ..paths import data_path

        self.orch, self.gateway = orch, gateway
        self.switches = ChannelSwitches(path or data_path("extensions", "channels.json"))
        self._one_at_a_time = asyncio.Lock()

    # ── what there is ────────────────────────────────────────────────────────

    def declared(self) -> dict[str, Declared]:
        """The channels of the packages that are activated under the owner's current agreement. Read
        from the records of the activations, so a restart does not need the sandbox to answer this."""
        from ..extensions.activation_hints import ActivationHintStore
        from ..extensions.consent import ExtensionConsentStore

        acquisition = getattr(self.orch, "acquisition", None)
        if acquisition is None or not acquisition.is_enabled():
            return {}
        activated = {hint.manifest.id: (hint.manifest, hint.package_hash, hint.grant_revision)
                     for hint in ActivationHintStore().read_all()}
        runtime = acquisition.extension_runtime
        for live in runtime.active() if runtime is not None else ():
            activated[live.manifest.id] = (live.manifest, live.package_hash, live.grant_revision)
        consent, found = ExtensionConsentStore(), {}
        for manifest, package_hash, revision in activated.values():
            if not manifest.channels:
                continue
            decision = consent.check(manifest)
            if (not decision.allowed or decision.grant_revision != revision
                    or (decision.granted_capabilities is not None and "channels" not in decision.granted_capabilities)):
                continue
            for name, channel in zip(manifest.qualified_channels, manifest.channels, strict=True):
                found[name] = Declared(name, manifest, channel, revision, package_hash)
        return found

    def _find(self, channel: str) -> Declared:
        found = self.declared().get(channel)
        if found is None:
            raise UnknownChannel(channel)
        return found

    def _adapter(self, channel: str) -> PackagedChannel | None:
        adapter = (getattr(self.orch, "channels", None) or {}).get(channel)
        return adapter if isinstance(adapter, PackagedChannel) else None

    def listing(self) -> list[dict]:
        """Every channel of an activated package. A key only as set or not set."""
        rows = []
        for name, found in sorted(self.declared().items()):
            keys, adapter = stored_keys(found), self._adapter(name)
            health = adapter.health_snapshot() if adapter is not None else {}
            rows.append({
                "id": name, "extension": found.manifest.id, "version": found.manifest.version,
                "label": found.channel.label, "host": found.channel.api_host, "send_kinds": list(found.channel.send_kinds),
                "poll_seconds": found.channel.poll_seconds, "max_message_length": found.channel.max_message_length,
                "keys": [{"name": item.name, "label": item.label, "required": item.required, "set": item.name in keys}
                         for item in found.channel.secrets],
                "on": self.switches.on(name, found.grant_revision),
                "running": adapter is not None and adapter._running,
                "health": {key: health.get(key) for key in ("state", "error", "failures", "retry_in_s")} if health else None,
                "why": _WHY.get(str(health.get("error"))) if health.get("state") in ("retrying", "fatal") else None})
        return rows

    # ── keys ─────────────────────────────────────────────────────────────────

    def set_key(self, channel: str, name: str, value: str) -> None:
        from agents.core import integration_keys, managed_scope

        key = _key_name(self._find(channel), name)
        managed_scope.check_writable()
        integration_keys._store().set(key, integration_keys.clean_key(value))
        self._look_again(channel)

    def clear_key(self, channel: str, name: str) -> bool:
        from agents.core import integration_keys, managed_scope

        managed_scope.check_writable()
        # Also after the package or the agreement went, and for each host it was entered for.
        store = integration_keys._store() if integration_keys._store_path().exists() else None
        held = [key for key in (store.names() if store is not None else ())
                if key.startswith(f"{KEY_PREFIX}{channel}@") and key.rpartition(".")[2] == name]
        if not held:
            _key_name(self._find(channel), name)
        for key in held:
            store.delete(key)
        return bool(held)

    def _look_again(self, channel: str) -> None:
        adapter = self._adapter(channel)
        loop = adapter._loop.get_loop() if adapter is not None and adapter._loop is not None else None
        if adapter is not None and loop is not None and loop.is_running():
            loop.call_soon_threadsafe(adapter.look_again)

    # ── on and off ───────────────────────────────────────────────────────────

    async def enable(self, channel: str) -> dict:
        """The owner turns *channel* on, now and for later starts."""
        from agents.core import managed_scope
        from agents.core.channels.pairing import pairing_enabled

        async with self._one_at_a_time:
            found = await asyncio.to_thread(self._find, channel)
            await asyncio.to_thread(managed_scope.check_writable)
            if why := self.stopped():
                return self._said(channel, found.channel, False, "stopped", f"It was not turned on: {why}.")
            if not pairing_enabled() or getattr(self.gateway, "pairing", None) is None:
                return self._said(channel, found.channel, False, "pairing_off", f"It was not turned on: {_WHY['pairing_off']}.")
            keys = await asyncio.to_thread(stored_keys, found)
            missing = [item.label for item in found.channel.secrets if item.required and item.name not in keys]
            if missing:
                return self._said(channel, found.channel, False, "missing_key",
                                  f"It was not turned on: these keys are not set: {', '.join(missing)}.")
            await asyncio.to_thread(self.switches.set, channel, found.grant_revision, True)
            self._admit(found)
            status = (await self.orch.channel_manager.open(channel, build=lambda: self._build(found), anew=True))["status"]
            adapter = self._adapter(channel)
            if status != "resumed" or adapter is None:
                return self._said(channel, found.channel, False, status, f"It is on, but it could not be started ({status}). Turn it off and on again.")
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(adapter.tried.wait(), FIRST_ANSWER_SECONDS)
        health = adapter.health_snapshot()
        if health["state"] == "healthy":
            return self._said(channel, found.channel, True, "on", f"It is on, and {found.channel.api_host} answers. Whoever writes there first "
                                                 "waits until you let them in: nerva pairing list.")
        why = _WHY.get(str(health["error"]), str(health["error"] or "no answer yet"))
        again = "" if health["state"] == "stopped" or not adapter._running else " Nerva goes on trying."
        return self._said(channel, found.channel, False, "no_answer", f"It is on, but {why}.{again}")

    async def disable(self, channel: str) -> dict:
        """The owner turns *channel* off, now and for later starts. Its keys stay."""
        from agents.core import managed_scope

        async with self._one_at_a_time:
            found, adapter = (await asyncio.to_thread(self.declared)).get(channel), self._adapter(channel)
            if found is None and adapter is None:
                raise UnknownChannel(channel)
            await asyncio.to_thread(managed_scope.check_writable)
            if found is not None:
                await asyncio.to_thread(self.switches.set, channel, found.grant_revision, False)
            else:       # its package went, or declares something else now
                await asyncio.to_thread(self.switches.forget, channel.split("-")[1])
            stopped = await self._close(channel)
        shown = found.channel if found is not None else adapter.declaration
        return self._said(channel, shown, stopped, "off" if stopped else "stop_unconfirmed",
                          "It is off. Its keys stay stored." if stopped else
                          "It is off and sends nothing, but its last request has not ended yet.")

    async def withdraw(self, extension: str) -> list[str]:
        """The owner took the agreement to *extension* back: its channels stop now and forget their switch."""
        async with self._one_at_a_time:
            prefix = f"{catalog.PACKAGED_PREFIX}{extension}-"
            gone = set(await asyncio.to_thread(self.switches.forget, extension))
            gone |= {name for name in getattr(self.orch, "channels", None) or {} if name.startswith(prefix)}
            for name in sorted(gone):
                await self._close(name)
        return sorted(gone)

    def restore(self) -> list[str]:
        """At the hub's start: register the channels that are on. The sandbox is asked only when the
        channel begins to work, so a start never waits for it."""
        started = []
        for name, found in self.declared().items():
            if self.switches.on(name, found.grant_revision):
                self._admit(found)
                self.orch.channel_manager.register(self._build(found))
                started.append(name)
        return started

    def close(self) -> None:
        """The hub stops: nothing of this hub stays known to the process."""
        for name in [name for name in getattr(self.orch, "channels", None) or {} if self._adapter(name) is not None]:
            catalog.retire(name)
        self._hosts(())

    async def _close(self, channel: str) -> bool:
        catalog.retire(channel)     # first: from here on nothing can be sent there
        status = (await self.orch.channel_manager.deactivate(channel))["status"]
        self.gateway.unregister_channel(channel)
        self._hosts(self._open_hosts())
        return status == "stopped"

    def _admit(self, found: Declared) -> None:
        catalog.admit(found.id, descriptor_of(found.channel))
        self.gateway.register_channel(found.id)
        self._hosts({*self._open_hosts(), found.channel.api_host})

    def _open_hosts(self) -> set[str]:
        return {adapter.declaration.api_host for name in getattr(self.orch, "channels", None) or {}
                if (adapter := self._adapter(name)) is not None}

    @staticmethod
    def _hosts(hosts: Any) -> None:
        from ..plugin_gate import set_dynamic_domains

        set_dynamic_domains(PLUGIN, hosts)

    def _build(self, found: Declared) -> PackagedChannel:
        def admitted(sender: str) -> bool:
            return self.gateway.pairing is not None and self.gateway.pairing.is_allowed(found.id, sender) is True

        def keys() -> dict[str, str]:
            from .packaged import ChannelTrouble

            held = stored_keys(found)
            if any(item.required and item.name not in held for item in found.channel.secrets):
                raise ChannelTrouble("missing_key")
            return held

        return PackagedChannel(
            found.id, found.channel, steps=_Steps(self, found), keys=keys, client=lambda: self._client(found),
            cursor=self.switches.row(found.id).get("cursor"),
            keep_cursor=lambda cursor: self.switches.keep_cursor(found.id, cursor), admitted=admitted,
            handler=self.gateway.route)

    # ── what may leave ───────────────────────────────────────────────────────

    def stopped(self) -> str | None:
        """Why no request may be made now, or None. It writes no row, so a long stop leaves none."""
        from agents.core import estop, safe_mode

        from ..kernel import Action, Verdict
        from ..kernel.binding import make_action_kernel

        try:
            if safe_mode.enabled():
                return "Nerva runs in safe mode"
            switch = getattr(self.orch, "kill_switch", None)
            if estop.is_engaged() or (switch is not None and switch.is_halted()):
                return "the emergency stop is on"
            manifest = getattr(getattr(self.orch, "permission_gate", None), "plugins", {}).get(PLUGIN)
            if manifest is None or not manifest.enabled:
                return f"the plugin {PLUGIN} is switched off"
            kernel = make_action_kernel(self.orch, budget_ledger=getattr(self.orch, "budget_ledger", None))
            if kernel is None:      # the kernel is off on this hub; a shipped channel sends then as well
                return None
            decision = kernel.revalidate(Action(
                kind="plugin.egress", agent=PLUGIN, title="a request to a messenger the owner turned on",
                payload={"plugin": PLUGIN, "method": "POST", "host": "", "risk_tier": 2}, origin="generated"))
            return None if decision.verdict is Verdict.GRANT else f"the kernel refuses it ({decision.reason})"
        except Exception:
            logger.warning("the rules for packaged channels could not be read", exc_info=True)
            return "its rules could not be read"

    def _client(self, found: Declared) -> RequiredEgressHTTPClient:
        from ..resilience import CircuitBreaker

        def decide(plugin: str, _method: str, url: str, host: str) -> str | None:
            if plugin != PLUGIN or host != found.channel.api_host or not url.startswith(f"https://{host}/"):
                return "not_allowed"
            return self.stopped()

        # The channel has a circuit of its own, which knows what a poll and what a message is.
        return RequiredEgressHTTPClient(PLUGIN, PluginTimeouts(connect=10.0, read=40.0, total=40.0),
                                        CircuitBreaker(failure_threshold=1_000_000), authorize_egress=decide)

    def _said(self, channel: str, shown: ChannelDeclaration, ok: bool, status: str, detail: str) -> dict:
        row = next((row for row in self.listing() if row["id"] == channel), None)
        return {"ok": ok, "status": status, "detail": f"{shown.label}: {detail}", "channel": row}


__all__ = ["ChannelSwitches", "Declared", "KEY_PREFIX", "PLUGIN", "PackagedChannels", "UnknownChannel",
           "stored_keys"]
