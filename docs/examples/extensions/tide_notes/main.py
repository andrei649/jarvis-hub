"""Tide notes: finds high and low water in a list of measured levels.

Nothing here comes from Nerva. Nerva starts this file in a sealed container, asks ``register`` what it
offers and then calls one of the functions below it.
"""
import json


def register():
    return {"tools": ["tide_notes.turns"], "commands": ["tide_note"], "events": ["tool.completed"]}


def _turns(levels):
    found = []
    for before, now, after, at in zip(levels, levels[1:], levels[2:], range(1, len(levels)), strict=False):
        if before < now >= after:
            found.append({"at": at, "level": now, "turn": "high"})
        elif before > now <= after:
            found.append({"at": at, "level": now, "turn": "low"})
    return found


def call(tool, payload):
    """The assistant calls the tool with an object, here ``{"levels": [1.2, 2.0, 1.4]}``."""
    return {"turns": _turns([float(level) for level in payload.get("levels", [])])}


def command(name, args):
    """You type ``/tide_note 1.2 2.0 1.4``."""
    turns = _turns([float(word) for word in args.replace(",", " ").split()])
    if not turns:
        return "No high or low water in these levels."
    return "; ".join("{turn} water {level} at measurement {at}".format(**turn) for turn in turns)


def on_event(event, payload):
    """A tool of Nerva has finished. An observer cannot answer or change anything; what it gets is a
    name and a status, and this one only looks whether that is so."""
    if event != "tool.completed" or not {"tool", "status"} <= set(json.loads(json.dumps(payload))):
        raise ValueError("another event than the one that was asked for")
