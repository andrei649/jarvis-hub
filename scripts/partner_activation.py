#!/usr/bin/env python3
"""How many installs got a first action accepted, from the files design partners sent (GAP-0).

    python scripts/partner_activation.py ./partner-files

Reads the JSON files ``scripts/export_partner_feedback.py`` writes, one per install, on this
computer; sends nothing. A folder is searched with its subfolders. For the measure's own words
see ``docs/METRICS.md``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from agents.core.onboarding_steps import STEP_KEYS, WIZARD_STEPS, reached  # noqa: E402

SCHEMA_PREFIX = "jarvis-design-partner-export/"
MAX_BYTES = 20_000_000
WINDOWS = (("within_30_minutes", "within 30 minutes", 30 * 60.0),
           ("within_7_days", "within 7 days", 7 * 86_400.0))
GROUPS = (("install", "Counted from the installation"),
          ("inferred", "Counted from a later start (inferred, so the real time may be longer)"))
_TITLES = {step["key"]: step["title"] for step in WIZARD_STEPS}


class NotAPacket(ValueError):
    """The file is not one install's export; the message says why."""


def _seconds(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) and number >= 0 else None


def parse_packet(raw: bytes) -> dict:
    """``{"clock": "install" | "inferred" | None, "seconds", "waiting", "step"}`` of one file.

    The file came from someone else: numbers are checked and nothing else in it is repeated.
    """
    try:
        packet = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, RecursionError):
        raise NotAPacket("not a JSON file") from None
    meta = packet.get("meta") if isinstance(packet, dict) else None
    schema = meta.get("schema") if isinstance(meta, dict) else None
    if not isinstance(schema, str) or not schema.startswith(SCHEMA_PREFIX):
        raise NotAPacket("not a partner feedback export")
    onboarding = packet.get("onboarding")
    onboarding = onboarding if isinstance(onboarding, dict) else {}
    done = onboarding.get("completed_steps")
    done = done if isinstance(done, list) else []
    install = {"clock": None, "seconds": None, "waiting": None, "step": reached(onboarding),
               "all_steps_done": all(key in done for key in STEP_KEYS)}
    activation = packet.get("activation")
    if not isinstance(activation, dict) or activation.get("measured") is not True:
        return install
    activated, inferred = activation.get("activated"), activation.get("inferred_start")
    if not isinstance(activated, bool) or not isinstance(inferred, bool):
        raise NotAPacket("its activation block is damaged")
    install["seconds" if activated else "waiting"] = amount = _seconds(
        activation.get("seconds" if activated else "waiting_seconds"))
    if amount is None:
        raise NotAPacket("its activation block is damaged")
    install["clock"] = "inferred" if inferred else "install"
    return install


def _group(installs: list[dict]) -> dict:
    out: dict[str, Any] = {"installs": len(installs)}
    for key, _label, limit in WINDOWS:
        out[key] = {
            "accepted": sum(1 for i in installs if i["seconds"] is not None and i["seconds"] <= limit),
            # Exported before the window closed: neither a yes nor a no yet.
            "too_early": sum(1 for i in installs if i["waiting"] is not None and i["waiting"] < limit),
        }
    others = [i for i in installs if i["seconds"] is None or i["seconds"] > WINDOWS[-1][2]]
    steps = dict.fromkeys(("none", *STEP_KEYS, "all_done"), 0)
    for install in others:
        steps["all_done" if install["all_steps_done"] else install["step"] or "none"] += 1
    out["others"] = {"installs": len(others), "last_step": {k: n for k, n in steps.items() if n}}
    return out


def summarize(installs: list[dict]) -> dict:
    return {**{clock: _group([i for i in installs if i["clock"] == clock]) for clock, _ in GROUPS},
            "no_clock": sum(1 for i in installs if i["clock"] is None)}


def read_files(paths: list[Path]) -> tuple[list[dict], list[dict], int]:
    """``(installs, skipped files with the reason, identical copies left out)``."""
    files: list[Path] = []
    for path in paths:
        files += sorted(p for p in path.rglob("*.json") if p.is_file()) if path.is_dir() else [path]
    installs, skipped, seen, copies = [], [], set(), 0
    for path in dict.fromkeys(file.resolve() for file in files):
        try:
            with path.open("rb") as source:
                raw = source.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise NotAPacket("too large for an export")
            install = parse_packet(raw)
        except OSError as exc:
            skipped.append({"file": str(path), "reason": exc.strerror or type(exc).__name__})
            continue
        except NotAPacket as exc:
            skipped.append({"file": str(path), "reason": str(exc)})
            continue
        digest = hashlib.sha256(raw).digest()
        if digest in seen:
            copies += 1
            continue
        seen.add(digest)
        installs.append(install)
    return installs, skipped, copies


def _step_name(key: str) -> str:
    return {"none": "no first-run step opened", "all_done": "all five steps done"}.get(key) or (
        f"{_TITLES[key]} ({key})")


def render(report: dict) -> str:
    lines = []
    for clock, title in GROUPS:
        group = report[clock]
        total = group["installs"]
        if not total and clock == "inferred":
            continue
        lines.append(f"{title}: {total} install{'' if total == 1 else 's'}")
        if not total:
            continue
        for key, label, _limit in WINDOWS:
            early = group[key]["too_early"]
            lines.append(f"  first accepted action {label}: {group[key]['accepted']} of {total}"
                         + (f" ({early} exported before that time was up)" if early else ""))
        if group["others"]["installs"]:
            lines.append(f"  last first-run step of the {group['others']['installs']} without one in 7 days:")
            lines += [f"    {count}  {_step_name(key)}" for key, count in group["others"]["last_step"].items()]
    if report["no_clock"]:
        lines.append(f"Not counted, no usable activation clock in the file: {report['no_clock']}")
    if report["identical_copies"]:
        lines.append(f"Identical copies of a file, counted once: {report['identical_copies']}")
    for row in report["skipped"]:
        lines.append(f"Not read: {ascii(row['file'])}: {row['reason']}")
    lines.append("The files carry no install ID: two exports of one install count as two. Keep one per install.")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("paths", nargs="+", type=Path, help="exported JSON files, or folders that hold them")
    parser.add_argument("--json", action="store_true", help="machine-readable report")
    args = parser.parse_args(argv)
    installs, skipped, copies = read_files(args.paths)
    report = {**summarize(installs), "skipped": skipped, "identical_copies": copies}
    print(json.dumps(report, indent=2) if args.json else render(report))
    # A file left out changes the numbers, so a script must be able to notice it.
    return 0 if installs and not skipped else 1


if __name__ == "__main__":
    raise SystemExit(main())
