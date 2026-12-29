"""Read-only extension diagnostics, without candidate imports or runtime startup.

S2 gave extensions a way to become callable, so these reports now have to answer a
second question honestly: not just "is this descriptor well formed" but "has the
owner agreed to it, and is it live". Both answers are read, never established —
inspecting an extension still activates nothing, composes nothing and imports no
candidate code.
"""

from __future__ import annotations

from importlib import metadata

from .consent import ExtensionConsentStore
from .manifest import (
    API_VERSION,
    MANIFEST_VERSION,
    MAX_EXTENSIONS,
    ManifestError,
    load_manifest,
    parse_manifest,
    validate_catalog,
)


def _declarations(manifest):
    row = {
        "id": manifest.id, "version": manifest.version,
        "manifest_version": MANIFEST_VERSION, "api_version": API_VERSION,
        "declared_tools": list(manifest.qualified_tools),
        "declared_commands": list(manifest.commands), "declared_events": list(manifest.events),
        "command_requires_args": list(manifest.command_requires_args),
        "capabilities": list(manifest.capabilities),
        "execution_available": False, "callable_tools": [], "callable_commands": [],
        "reason": "sdk_dispatch_unavailable",
    }
    if manifest.channels:
        row["declared_channels"] = list(manifest.qualified_channels)
    return row


def _consent(manifest, store=None):
    """What the owner agreed to for this exact declared surface.

    An unreadable consent store reports ``not_granted``, never "unknown": the
    runtime treats it as not granted, and a report that said otherwise would be
    describing a permission that does not exist.
    """
    try:
        return (store or ExtensionConsentStore()).check(manifest).as_dict()
    except Exception:
        return {"consent": "not_granted", "declared_digest": "", "granted_digest": None,
                "added_declarations": [], "removed_declarations": []}


def doctor_paths(paths) -> dict:
    """Validate a complete named descriptor set; a valid descriptor grants nothing.

    Package requirements describe exact distribution metadata in this interpreter,
    not an isolated backend image. No install/import/availability probe is made.
    """
    result = {"ok": False, "mode": "inspection_only", "extensions": [], "errors": [], "order": []}
    if not isinstance(paths, (list, tuple)) or not 1 <= len(paths) <= MAX_EXTENSIONS:
        result["errors"] = [{"reason": "extension_capacity"}]
        return result
    manifests = []
    for index, path in enumerate(paths):
        try:
            manifests.append(load_manifest(path))
        except (ManifestError, TypeError) as exc:
            # The normalized reason is safe; descriptor paths/content are not
            # reflected into terminal output (including terminal escape codes).
            reason = str(exc) if isinstance(exc, ManifestError) else "manifest_unreadable"
            result["errors"].append({"index": index, "reason": reason})
    if result["errors"]:
        return result
    return _doctor_manifests(manifests, result)


def doctor_installed(*, distributions=None) -> dict:
    """H570 — the same report for descriptors installed Python distributions declare
    through the ``nerva.extensions`` entry-point group, read from metadata only.

    Nothing is imported: :mod:`.distribution` reads ``entry_points.txt``, ``RECORD``
    and one bounded JSON file per entry. A bad entry is reported and skipped on its own.
    """
    from .distribution import installed_declarations

    result = {"ok": False, "mode": "inspection_only", "extensions": [], "errors": [], "order": []}
    found = installed_declarations(distributions=distributions)
    result["errors"] = [dict(row) for row in found["errors"]]
    manifests = [row["manifest"] for row in found["extensions"]]
    origin = {row["manifest"].id: {"distribution": row["distribution"],
                                   "distribution_version": row["distribution_version"],
                                   "descriptor": row["member"]} for row in found["extensions"]}
    if not manifests:
        result["ok"] = not result["errors"]
        return result
    errors = result["errors"]
    result = _doctor_manifests(manifests, result)
    for row in result["extensions"]:
        row["source"] = "installed_distribution"
        row.update(origin.get(row["id"], {}))
    result["errors"] = errors + [error for error in result["errors"] if error not in errors]
    result["ok"] = result["ok"] and not result["errors"]
    return result


def _doctor_manifests(manifests, result) -> dict:
    try:
        catalog = validate_catalog(manifests)
    except ManifestError as exc:
        result["errors"] = [{"reason": str(exc)}]
        return result
    result["order"] = catalog["order"]
    result["dependency_issues"] = catalog["issues"]
    by_id = {manifest.id: manifest for manifest in manifests}
    rows, installed, consent = {}, {}, ExtensionConsentStore()
    for name in catalog["order"]:
        manifest = by_id[name]
        row = _declarations(manifest)
        row.update({"source": "unsigned_descriptor", "trust": "unverified", "python_dependencies": [], "issues": []})
        row.update(_consent(manifest, consent))
        row["issues"].extend(issue["reason"] for issue in catalog["issues"] if issue["extension"] == name)
        for distribution, required in manifest.python_requires:
            if distribution not in installed:
                try:
                    installed[distribution] = metadata.version(distribution)
                except metadata.PackageNotFoundError:
                    installed[distribution] = None
                except Exception:
                    installed[distribution] = "unavailable"
            version = installed[distribution]
            satisfied = version == required
            row["python_dependencies"].append({"distribution": distribution, "required": required, "installed": version, "satisfied": satisfied})
            if not satisfied:
                row["issues"].append("python_dependency_missing" if version is None else "python_version_mismatch")
        for dependency, _ in manifest.extension_requires:
            if dependency in rows and not rows[dependency]["dependencies_satisfied"]:
                row["issues"].append("extension_dependency_unavailable")
        row["issues"] = sorted(set(row["issues"]))
        row["dependencies_satisfied"] = not row["issues"]
        rows[name] = row
    result["extensions"] = list(rows.values())
    result["ok"] = all(row["dependencies_satisfied"] for row in rows.values())
    return result


def _activation_shared_current(extensions, live, verified) -> bool:
    """Check the read-only gates shared by tool and command dispatch."""
    try:
        extensions._require_enabled()
        extensions._require_consent(live.manifest, live.grant_revision)
        current = extensions._require_package(live.manifest)
        return (current.package_hash == live.package_hash
                and current.package_hash == verified.package_hash
                and current.version == live.version)
    except Exception:
        return False


def _activation_commands_current(extensions, live) -> bool:
    """Check command-only namespace and exact registry ownership gates."""
    try:
        # H570: only the granted commands were bound; a declined one is not callable.
        surface = live.surface
        extensions._check_commands(surface)
        if not surface.commands:
            return True
        owned = extensions._command_registrations.get(surface.id, ())
        if len(owned) != len(surface.commands):
            return False
        return all(extensions.commands.get(name) is command
                   for name, command in zip(surface.commands, owned, strict=True))
    except Exception:
        return False


def inspect_acquisition(runtime) -> dict:
    """Project already-composed signed packages; never initialize or promote them.

    An acquired package's legacy sandbox tool is not an S2 extension handler. The
    projection identifies its declared entrypoint but advertises no SDK callables.
    Signature validity is not proof of approval or of a usable isolated runtime.
    """
    result = {"mode": "inspection_only", "extensions": [], "reason": "acquisition_unavailable"}
    if runtime is None:
        return result
    try:
        if runtime.is_enabled() is not True:
            result["reason"] = "acquisition_disabled"
            return result
        packages = runtime.package_store
        if packages is None:
            result["reason"] = "acquisition_not_composed"
            return result
        extensions = getattr(runtime, "extension_runtime", None)
        active = {row.manifest.id: row for row in extensions.active()} if extensions is not None else {}
        records = packages.list_records(include_retained=True)
        if len(records) > MAX_EXTENSIONS:
            result["reason"] = "extension_capacity"
            return result
        rows = []
        for record in records:
            source = record.manifest
            manifest = parse_manifest({
                "manifest_version": 1, "api_version": 1,
                "id": source["name"], "version": source["version"],
                "capabilities": ["tools"], "tools": [source["entrypoint"]],
                "commands": [], "events": [], "requires": {"extensions": {}, "python": {}},
            })
            row = _declarations(manifest)
            row.update({"source": "acquired_manifest_projection", "signature_verified": False,
                        "approval_verified": False, "quarantine_state": "not_inspected",
                        "lifecycle_status": record.status, "reason": "acquired_inactive"})
            verified = None
            if record.active and record.status == "active":
                row["reason"] = "acquired_integrity_unverified"
                try:
                    verified = packages.require_runnable(record.name)
                    if (verified.package_hash == record.package_hash and verified.manifest == source
                            and record.name == manifest.id and record.version == manifest.version):
                        row["signature_verified"] = True
                        row["reason"] = "sdk_dispatch_unavailable"
                except Exception:
                    row.update({"signature_verified": False,
                                "reason": "acquired_integrity_unverified"})
            # Read an already-composed runtime; never compose one from a read. This
            # goes last on purpose: the integrity block above also writes `reason`,
            # and a live activation is the more specific truth about this row.
            live = active.get(record.name)
            # The activation was proved against one signed package. Never attribute
            # its declaration to a replaced or retained package with the same name.
            if (live is not None and verified is not None and row["signature_verified"]
                    and verified.package_hash == live.package_hash
                    and verified.version == live.version):
                row.update({
                    "declared_tools": list(live.manifest.qualified_tools),
                    "declared_commands": list(live.manifest.commands),
                    "declared_events": list(live.manifest.events),
                    "command_requires_args": list(live.manifest.command_requires_args),
                    # A client from before H091 refuses a capability it does not know, and with it the
                    # whole report. ``declared_channels`` says this one.
                    "capabilities": [name for name in live.manifest.capabilities if name != "channels"],
                })
                if live.manifest.channels:
                    row["declared_channels"] = list(live.manifest.qualified_channels)
                if _activation_shared_current(extensions, live, verified):
                    surface = live.surface
                    callable_tools = list(surface.qualified_tools)
                    callable_commands = (list(surface.commands)
                                         if _activation_commands_current(extensions, live) else [])
                    available = bool(callable_tools or callable_commands or surface.events or surface.channels)
                    row.update({"execution_available": available,
                                "callable_tools": callable_tools,
                                "callable_commands": callable_commands,
                                "reason": "activated" if available else "sdk_dispatch_unavailable"})
            rows.append(row)
        result.update({"extensions": rows,
                       "reason": "activated" if any(row["execution_available"] for row in rows)
                       else "sdk_dispatch_unavailable"})
    except Exception:
        result.update({"extensions": [], "reason": "acquisition_inspection_unavailable"})
    return result
