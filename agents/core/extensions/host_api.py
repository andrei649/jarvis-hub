"""H566: the host API that an extension is written against, as one versioned contract.

Fields, events, refusals, modules and limits in ``contract()`` are read off the parts that keep them (the
parser, the runtime, the event list, the static checks). ``HANDLERS`` and ``withheld`` are written here; the
tests of the extensions call every handler with these arguments. What it says is published twice:
``docs/extension-host-api-v1.json`` for a person or a tool without a checkout, and ``nerva extensions
api`` for the Nerva that is installed. ``tests/test_h566_extension_host_api.py`` holds the published
file to the live contract, and the live contract to the one that was first published: inside a version
something may be added, and nothing that an author relies on may go or become narrower.
"""

from __future__ import annotations

from dataclasses import fields

from . import events, manifest, runtime, submission

#: What Nerva calls in ``main.py``: positional arguments in this order, what may come back, when.
HANDLERS = {
    "register": {"arguments": [], "returns": "the declared tools, commands and events (and channels, when there are any)",
                 "when": "before every use of the package, in the same container"},
    "call": {"arguments": ["tool", "payload"], "returns": "any value that JSON can hold",
             "when": "a tool of the extension is called; tool is <id>.<name>, payload is an object"},
    "command": {"arguments": ["name", "args"], "returns": "a text",
                "when": "the owner types a command of the extension; args is the text behind it"},
    "on_event": {"arguments": ["event", "payload"], "returns": "nothing that is read",
                 "when": "a declared event happened"},
    "channel": {"arguments": ["name", "step", "data"], "returns": "what the step asks for",
                "when": "a messenger of the extension is turned on; step is poll, received, send or sent"},
}


def contract() -> dict:
    """The host API as this checkout keeps it. Data only; reads no store and starts nothing."""
    from agents.core.acquisition.generator import STDLIB_ALLOWLIST
    from agents.core.acquisition.sandbox_profile import AcquisitionSandboxProfile

    sandbox = {item.name: item.default for item in fields(AcquisitionSandboxProfile)}
    return {
        "api_version": manifest.API_VERSION,
        "supported_api_versions": list(manifest.SUPPORTED_API_VERSIONS),
        "manifest_version": manifest.MANIFEST_VERSION,
        "files": [submission.DESCRIPTOR_FILE, submission.SOURCE_FILE, submission.TEST_FILE],
        "descriptor": {"required": sorted(manifest.REQUIRED_FIELDS), "optional": sorted(manifest.OPTIONAL_FIELDS),
                       "channel_fields": sorted(manifest._CHANNEL_FIELDS)},
        "capabilities": dict(sorted(submission.HANDLERS.items())),
        "handlers": HANDLERS,
        "events": {name: ["event", "event_id", "occurred_at", *events.FIELDS[name]] for name in sorted(manifest.EVENTS)},
        "refusals": {str(code): reason for code, reason in sorted(runtime.EXIT_REASONS.items())},
        "imports": list(STDLIB_ALLOWLIST),
        "limits": {
            "descriptor_bytes": manifest.MAX_MANIFEST_BYTES,
            "source_bytes": submission.MAX_SOURCE_BYTES,
            "declarations_each": manifest.MAX_DECLARATIONS,
            "channels": manifest.MAX_CHANNELS,
            "input_bytes": runtime.MAX_INPUT_BYTES,
            "output_bytes": sandbox["max_output_bytes"],
            "channel_input_bytes": runtime.MAX_CHANNEL_INPUT_BYTES,
            "channel_output_bytes": runtime.MAX_CHANNEL_OUTPUT_BYTES,
            "event_field_characters": events.MAX_FIELD_CHARS,
            "event_seconds": int(events.DELIVERY_TIMEOUT_SECONDS),
            "events_in_flight": events.MAX_PENDING,
            "events_in_flight_each": events.MAX_PENDING_EACH,
            "run_seconds": int(sandbox["timeout_seconds"]),
            "memory_mb": sandbox["memory_mb"],
            "processes": sandbox["pids_limit"],
        },
        "withheld": ["network", "host files", "keys", "host context object", "overriding a tool or command of Nerva"],
    }


def render(found: dict) -> list[str]:
    """The contract as lines for a terminal."""
    lines = [f"Extension host API {found['api_version']} (descriptor format {found['manifest_version']}). "
             f"This Nerva takes: {', '.join(map(str, found['supported_api_versions']))}.",
             f"An extension is a folder with {', '.join(found['files'])}.",
             "Nerva calls in main.py:"]
    for name, row in found["handlers"].items():
        lines.append(f"  {name}({', '.join(row['arguments'])}) -> {row['returns']}")
        lines.append(f"    {row['when']}")
    lines.append("Events and what they carry:")
    lines += [f"  {name}: {', '.join(carried)}" for name, carried in found["events"].items()]
    lines.append(f"It may import: {', '.join(found['imports'])}")
    lines.append("Limits:")
    lines += [f"  {name.replace('_', ' ')}: {value}" for name, value in found["limits"].items()]
    lines.append(f"Reasons when it cannot answer: {', '.join(found['refusals'].values())}")
    lines.append(f"It never gets: {', '.join(found['withheld'])}.")
    return lines


__all__ = ["HANDLERS", "contract", "render"]
