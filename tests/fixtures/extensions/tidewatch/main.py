"""An extension for host API 1, as it was first published. Do not bring it up to date: it stands for the
ones that people wrote and that have to keep working (tests/test_h566_extension_host_api.py)."""


def register():
    return {"tools": ["tidewatch.highest"], "commands": ["tide_report"],
            "events": ["command.completed", "session.started", "tool.completed"]}


def call(tool, payload):
    levels = payload["levels"]
    if not levels:
        raise ValueError("no levels")
    return {"tool": tool, "highest": max(levels)}


def command(name, args):
    return name + ": " + args.upper()


def on_event(event, payload):
    if payload["event"] != event:
        raise ValueError("another event")
