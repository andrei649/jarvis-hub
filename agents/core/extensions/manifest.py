"""Versioned, data-only extension declarations. Parsing never registers handlers."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from ..channels.descriptor import DIALECT_MARKDOWN, DIALECT_PLAIN, SEND_KIND, SEND_KINDS

MANIFEST_VERSION = 1
API_VERSION = 1
#: Every version of the host API (``host_api.py``) that is still taken. A next one is added beside it.
SUPPORTED_API_VERSIONS = (API_VERSION,)
MAX_MANIFEST_BYTES = 64 * 1024
MAX_EXTENSIONS = 128
MAX_DECLARATIONS = 64
REQUIRED_FIELDS = frozenset({"manifest_version", "api_version", "id", "version", "capabilities", "tools", "commands",
                             "events", "requires"})
OPTIONAL_FIELDS = frozenset({"command_requires_args", "channels"})
CAPABILITIES = frozenset({"tools", "commands", "events.observe", "channels"})
EVENTS = frozenset({"command.started", "command.completed", "session.started", "session.ended", "tool.completed",
                    "approval.smart.requested", "approval.smart.decided", "message.received", "turn.completed",
                    "session.reset", "model.requested", "model.completed", "model.failed", "subagent.started",
                    "subagent.stopped", "task.claimed", "task.completed", "task.blocked", "reaction.changed",
                    "approval.waiting", "job.completed", "context.compacted"})
_NAME = re.compile(r"[a-z][a-z0-9_]{0,63}")
#: H091 - a channel of a package is always addressed as ``ext-<extension>-<channel>``, so it can never
#: take the name of a channel Nerva ships. The key of a conversation holds 32 characters of a channel's
#: id (``channels/session._slug``): two longer ids could share one conversation.
CHANNEL_PREFIX = "ext-"
MAX_CHANNEL_ID = 32
MAX_CHANNELS = 1
MAX_CHANNEL_SECRETS = 8
_CHANNEL_FIELDS = {"id", "label", "api_host", "send_kinds", "secrets", "dialect", "max_message_length", "poll_seconds"}
_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9 ,.()/-]{0,58}[A-Za-z0-9.)])?")
_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?")
_HOME_HOSTS = (".local", ".localhost", ".internal", ".home.arpa")
_VERSION = re.compile(r"(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})\.(?:0|[1-9][0-9]{0,8})(?:[-+][A-Za-z0-9.-]{1,40})?")
_DISTRIBUTION = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]{0,126}[A-Za-z0-9])?")
_PYTHON_VERSION = re.compile(r"[0-9]{1,9}(?:\.[0-9]{1,9}){0,3}(?:(?:a|b|rc|\.post|\.dev)[0-9]{1,9})?")


class ManifestError(ValueError):
    """Only bounded reason codes escape to CLI/HTTP; never candidate source text."""


@dataclass(frozen=True, slots=True)
class ChannelSecret:
    """A key the owner has to enter: its name for the code, and what the prompt calls it."""

    name: str
    label: str
    required: bool


@dataclass(frozen=True, slots=True)
class ChannelDeclaration:
    """H091 - one messenger a package adds. Everything the hub does for it is stated here."""

    id: str
    label: str
    api_host: str
    send_kinds: tuple[str, ...]
    secrets: tuple[ChannelSecret, ...]
    dialect: str
    max_message_length: int
    poll_seconds: int

    def as_dict(self) -> dict:
        return {**asdict(self), "send_kinds": list(self.send_kinds), "secrets": [asdict(item) for item in self.secrets]}


@dataclass(frozen=True, slots=True)
class ExtensionManifest:
    id: str
    version: str
    capabilities: tuple[str, ...]
    tools: tuple[str, ...]
    commands: tuple[str, ...]
    events: tuple[str, ...]
    extension_requires: tuple[tuple[str, str], ...]
    python_requires: tuple[tuple[str, str], ...]
    command_requires_args: tuple[str, ...] = ()
    channels: tuple[ChannelDeclaration, ...] = ()

    @property
    def qualified_channels(self) -> tuple[str, ...]:
        return tuple(f"{CHANNEL_PREFIX}{self.id}-{channel.id}" for channel in self.channels)

    @property
    def qualified_tools(self) -> tuple[str, ...]:
        return tuple(f"{self.id}.{name}" for name in self.tools)


def _names(value, *, allowed=None):
    if not isinstance(value, list) or len(value) > MAX_DECLARATIONS:
        raise ManifestError("invalid_declarations")
    if any(not isinstance(name, str) or (name not in allowed if allowed is not None else _NAME.fullmatch(name) is None) for name in value):
        raise ManifestError("invalid_declarations")
    if len(set(value)) != len(value):
        raise ManifestError("duplicate_declaration")
    return tuple(sorted(value))


def core_commands() -> frozenset[str]:
    # This imports only our in-tree registry, without invoking any handler.
    from ..commands import Principal, build_default_registry

    return frozenset(command.name.lower() for command in build_default_registry().visible(Principal(admin=True)))


def _dependencies(value, *, python=False):
    if not isinstance(value, dict) or len(value) > MAX_DECLARATIONS:
        raise ManifestError("invalid_dependencies")
    result = {}
    for name, version in value.items():
        pattern = _DISTRIBUTION if python else _NAME
        versions = _PYTHON_VERSION if python else _VERSION
        if not isinstance(name, str) or pattern.fullmatch(name) is None or not isinstance(version, str) or versions.fullmatch(version) is None:
            raise ManifestError("invalid_dependencies")
        canonical = re.sub(r"[-_.]+", "-", name).lower() if python else name
        if canonical in result:
            raise ManifestError("dependency_collision")
        result[canonical] = version
    return tuple(sorted(result.items()))


def _whole(value, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ManifestError("invalid_channel")
    return value


def _label(value) -> str:
    if not isinstance(value, str) or _LABEL.fullmatch(value) is None:
        raise ManifestError("invalid_channel")
    return value


def _channel_host(value) -> str:
    if (not isinstance(value, str) or len(value) > 253 or _HOST.fullmatch(value) is None
            or value.endswith(_HOME_HOSTS)):
        raise ManifestError("invalid_channel_host")
    return value


def _channel_secrets(value) -> tuple[ChannelSecret, ...]:
    if not isinstance(value, list) or len(value) > MAX_CHANNEL_SECRETS:
        raise ManifestError("invalid_channel_secrets")
    found = {}
    for item in value:
        if (not isinstance(item, dict) or set(item) != {"name", "label", "required"} or type(item["required"]) is not bool
                or not isinstance(item["name"], str) or _NAME.fullmatch(item["name"]) is None or item["name"] in found):
            raise ManifestError("invalid_channel_secrets")
        found[item["name"]] = ChannelSecret(item["name"], _label(item["label"]), item["required"])
    return tuple(found[name] for name in sorted(found))


def _send_kinds(value) -> tuple[str, ...]:
    """The governed kinds this channel sends under. A kind nobody declared, or one the kernel does
    not know, refuses the manifest: nothing may leave this hub on a path it cannot name."""
    if not isinstance(value, list) or not value:
        raise ManifestError("channel_kind_undeclared")
    if any(not isinstance(kind, str) or kind not in SEND_KINDS for kind in value):
        raise ManifestError("channel_kind_unknown")
    if len(set(value)) != len(value):
        raise ManifestError("duplicate_declaration")
    if SEND_KIND not in value:      # an answer to a message is one
        raise ManifestError("channel_kind_undeclared")
    return tuple(sorted(value))


def _channels(value, extension: str) -> tuple[ChannelDeclaration, ...]:
    if not isinstance(value, list):
        raise ManifestError("invalid_channel")
    if len(value) > MAX_CHANNELS:
        raise ManifestError("channel_capacity")
    channels = []
    for item in value:
        if not isinstance(item, dict):
            raise ManifestError("invalid_channel")
        if "send_kinds" not in item:
            raise ManifestError("channel_kind_undeclared")
        if set(item) != _CHANNEL_FIELDS:
            raise ManifestError("invalid_channel_fields")
        if not isinstance(item["id"], str) or _NAME.fullmatch(item["id"]) is None:
            raise ManifestError("invalid_channel")
        if len(f"{CHANNEL_PREFIX}{extension}-{item['id']}") > MAX_CHANNEL_ID:
            raise ManifestError("channel_id_too_long")
        if item["dialect"] not in (DIALECT_PLAIN, DIALECT_MARKDOWN):
            raise ManifestError("invalid_channel")
        channels.append(ChannelDeclaration(
            item["id"], _label(item["label"]), _channel_host(item["api_host"]), _send_kinds(item["send_kinds"]),
            _channel_secrets(item["secrets"]), item["dialect"], _whole(item["max_message_length"], 16, 20_000),
            _whole(item["poll_seconds"], 5, 300)))
    return tuple(channels)


def parse_manifest(value) -> ExtensionManifest:
    if (not isinstance(value, dict) or not set(value) >= REQUIRED_FIELDS
            or set(value) - REQUIRED_FIELDS - OPTIONAL_FIELDS):
        raise ManifestError("invalid_manifest_fields")
    if type(value["manifest_version"]) is not int or value["manifest_version"] != MANIFEST_VERSION:
        raise ManifestError("unsupported_manifest_version")
    if type(value["api_version"]) is not int or value["api_version"] not in SUPPORTED_API_VERSIONS:
        raise ManifestError("unsupported_api_version")
    if not isinstance(value["id"], str) or _NAME.fullmatch(value["id"]) is None:
        raise ManifestError("invalid_extension_id")
    if not isinstance(value["version"], str) or _VERSION.fullmatch(value["version"]) is None:
        raise ManifestError("invalid_extension_version")
    capabilities = _names(value["capabilities"], allowed=CAPABILITIES)
    tools, commands = _names(value["tools"]), _names(value["commands"])
    command_requires_args = _names(value.get("command_requires_args", []), allowed=commands)
    events = _names(value["events"], allowed=EVENTS)
    channels = _channels(value.get("channels", []), value["id"])
    required = {name for name, declarations in (("tools", tools), ("commands", commands), ("events.observe", events),
                                                ("channels", channels)) if declarations}
    if set(capabilities) != required:
        raise ManifestError("capability_declaration_mismatch")
    if set(commands) & core_commands():
        raise ManifestError("command_collision")
    requires = value["requires"]
    if not isinstance(requires, dict) or set(requires) != {"extensions", "python"}:
        raise ManifestError("invalid_dependencies")
    return ExtensionManifest(value["id"], value["version"], capabilities, tools, commands, events,
                             _dependencies(requires["extensions"]), _dependencies(requires["python"], python=True),
                             command_requires_args, channels)


def _unique_object(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise ManifestError("duplicate_json_key")
        result[name] = value
    return result


def load_manifest(path: str | Path) -> ExtensionManifest:
    path = Path(path)
    try:
        if path.is_symlink() or not path.is_file():
            raise ManifestError("manifest_not_regular_file")
        with path.open("rb") as handle:
            raw = handle.read(MAX_MANIFEST_BYTES + 1)
        if len(raw) > MAX_MANIFEST_BYTES:
            raise ManifestError("manifest_too_large")
        value = json.loads(raw, object_pairs_hook=_unique_object)
    except ManifestError:
        raise
    except (OSError, ValueError, RecursionError):
        raise ManifestError("manifest_unreadable") from None
    return parse_manifest(value)


def validate_catalog(manifests, *, reserved_commands=(), reserved_tools=()) -> dict:
    if not isinstance(manifests, (list, tuple)) or len(manifests) > MAX_EXTENSIONS:
        raise ManifestError("extension_capacity")
    by_id, commands, tools = {}, set(core_commands()) | set(reserved_commands), set(reserved_tools)
    for manifest in manifests:
        if not isinstance(manifest, ExtensionManifest):
            raise ManifestError("invalid_manifest")
        if manifest.id in by_id:
            raise ManifestError("extension_collision")
        if set(manifest.commands) & commands:
            raise ManifestError("command_collision")
        if set(manifest.qualified_tools) & tools:
            raise ManifestError("tool_collision")
        by_id[manifest.id] = manifest
        commands.update(manifest.commands)
        tools.update(manifest.qualified_tools)
    order, issues, visiting, visited = [], [], set(), set()

    def visit(name):
        if name in visiting:
            raise ManifestError("dependency_cycle")
        if name in visited:
            return
        visiting.add(name)
        for dependency, version in by_id[name].extension_requires:
            target = by_id.get(dependency)
            if target is None:
                reason = "extension_dependency_missing"
            else:
                visit(dependency)
                reason = "extension_version_mismatch" if version != target.version else None
            if reason:
                issues.append({"extension": name, "reason": reason, "dependency": dependency, "required": version})
        visiting.remove(name)
        visited.add(name)
        order.append(name)

    for name in sorted(by_id):
        visit(name)
    return {"order": order, "issues": issues}


def registration(manifest: ExtensionManifest) -> dict:
    """What ``register()`` has to return. ``channels`` belongs to it only for a package that
    declares one, so the code of an extension from before H091 stays right as it is."""
    names = {"tools": manifest.qualified_tools, "commands": manifest.commands, "events": manifest.events}
    if manifest.channels:
        names["channels"] = manifest.qualified_channels
    return {kind: sorted(value) for kind, value in names.items()}


def validate_registration(manifest: ExtensionManifest, registered: dict) -> None:
    """S2 must compare an isolated registration response before exposing it.

    This checks declaration equality only, and never grants permission to dispatch.
    """
    expected = registration(manifest)
    if not isinstance(registered, dict) or set(registered) != set(expected):
        raise ManifestError("registration_mismatch")
    for kind, names in expected.items():
        value = registered[kind]
        if not isinstance(value, (list, tuple)) or len(value) != len(names) or any(not isinstance(name, str) for name in value) or set(value) != set(names):
            raise ManifestError("registration_mismatch")
