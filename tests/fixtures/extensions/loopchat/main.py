"""A messenger for the tests: what an author of a channel package writes, and nothing else.

The code gets data and returns data. It says which request to make and reads what came back;
Nerva makes the request, and puts the key in where the stand-in of the key is.
"""
import json


def register():
    return {"tools": [], "commands": ["loop_report"], "events": [], "channels": ["ext-loopchat-main"]}


def command(name, args):
    return "Report for " + args


def _headers(secrets):
    headers = {"Authorization": "Bearer " + secrets["bot_key"]}
    if secrets.get("workspace"):
        headers["X-Workspace"] = secrets["workspace"]
    return headers


def channel(name, step, data):
    if step == "poll":
        return {"method": "GET", "path": "/v1/updates", "query": {"after": str(data["cursor"] or 0)},
                "headers": _headers(data["secrets"])}
    if step == "received":
        page = json.loads(data["body"])["updates"]
        return {"cursor": str(page[-1]["n"]) if page else data["cursor"],
                "messages": [{"id": str(row["n"]), "chat": row["chat"], "sender": row["from"], "text": row["text"],
                              "direct": row["private"]} for row in page]}
    if step == "send":
        return {"method": "POST", "path": "/v1/messages", "headers": _headers(data["secrets"]),
                "json": {"chat": data["chat"], "text": data["text"]}}
    if step == "sent":
        answer = json.loads(data["body"])
        return {"ok": True} if answer.get("ok") else {"ok": False, "kind": "not_found"}
    raise ValueError(step)
