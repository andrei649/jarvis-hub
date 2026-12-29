"""A language server that knows a whole project, for tests: ``USE(name)`` is an error in every file
unless some file of the project says ``DEF(name)``.

Like the real ones it believes the text of an open document over the disk, reads each file from the
disk once and again only when it is told that it changed, checks every open file after any change
and publishes each answer with the version it is about. A text that says ``SLOW`` is answered only with the
next change, ``DEAF`` makes it stop reading, ``ESCAPED`` makes it spell the file's address in another way. Each start appends its process id to ``starts`` in its state directory.
"""
from __future__ import annotations

import stat
import sys
from pathlib import Path

SOURCE = r'''
import json, os, pathlib, re, sys, time
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname

def read():
    length = None
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            sys.exit(0)
        line = line.strip()
        if not line:
            if length is None:
                continue
            return json.loads(sys.stdin.buffer.read(length))
        name, _, value = line.decode().partition(":")
        if name.lower() == "content-length":
            length = int(value)

def send(msg):
    body = json.dumps({"jsonrpc": "2.0", **msg}).encode()
    sys.stdout.buffer.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
    sys.stdout.buffer.flush()

def path_of(uri):
    return pathlib.Path(url2pathname(urlparse(uri).path) if os.name == "nt" else unquote(urlparse(uri).path))

def load(path):
    try:
        disk[path] = path.read_text(encoding="utf-8")
    except OSError:
        disk.pop(path, None)

def units(text):
    return len(text.encode("utf-16-le")) // 2

def check():
    texts = {**disk, **{path_of(uri): text for uri, (_, text) in docs.items()}}
    known = {name for text in texts.values() for name in re.findall(r"DEF\((\w+)\)", text)}
    for uri, (version, text) in docs.items():
        if "SLOW" in text and (uri, text) not in late:
            late.add((uri, text))
            continue
        found = []
        for n, line in enumerate(re.split(r"\r\n|\n|\r", text)):
            for use in re.finditer(r"USE\((\w+)\)", line):
                if use[1] not in known:
                    found.append({"range": {"start": {"line": n, "character": units(line[:use.start(1)])},
                                            "end": {"line": n, "character": units(line[:use.end(1)])}},
                                  "severity": 1, "code": "undefined", "source": "fake",
                                  "message": '"%s" is not defined' % use[1]})
        if "ESCAPED" in text:             # the same file, spelled as another library would
            uri = uri[:-1] + "%%%02x" % ord(uri[-1])
        send({"method": "textDocument/publishDiagnostics",
              "params": {"uri": uri, "version": version, "diagnostics": found}})

docs, disk, late = {}, {}, set()
with open("starts", "a") as fh:
    fh.write("%d\n" % os.getpid())
while True:
    msg = read()
    method, params = msg.get("method"), msg.get("params") or {}
    if method == "initialize":
        root = pathlib.Path(params["rootPath"])
        for path in root.rglob("*.py"):
            load(path)
        send({"id": msg["id"], "result": {"capabilities": {"textDocumentSync": 1, "definitionProvider": True}}})
    elif method == "exit":
        break
    elif method in ("textDocument/didOpen", "textDocument/didChange"):
        doc = params["textDocument"]
        text = doc["text"] if method == "textDocument/didOpen" else params["contentChanges"][-1]["text"]
        if "DEAF" in text:
            time.sleep(600)
        docs[doc["uri"]] = (doc["version"], text)
        check()
    elif method == "textDocument/didClose":
        docs.pop(params["textDocument"]["uri"], None)
        check()
    elif method == "workspace/didChangeWatchedFiles":
        for change in params["changes"]:
            load(path_of(change["uri"]))
        check()
    elif method == "textDocument/definition":
        uri, at = params["textDocument"]["uri"], params["position"]
        line = docs[uri][1].splitlines()[at["line"]]
        name = next((m[1] for m in re.finditer(r"USE\((\w+)\)", line) if units(line[:m.start(1)]) <= at["character"] <= units(line[:m.end(1)])), None)
        texts = {**disk, **{path_of(u): t for u, (_, t) in docs.items()}}
        places = []
        for path, text in texts.items():
            for n, row in enumerate(text.splitlines()):
                for m in re.finditer(r"DEF\((\w+)\)", row):
                    if m[1] == name:
                        places.append({"uri": path.as_uri(), "range": {
                            "start": {"line": n, "character": units(row[:m.start(1)])},
                            "end": {"line": n, "character": units(row[:m.end(1)])}}})
        if name == "outside":
            places.append({"uri": pathlib.Path(os.path.abspath(os.sep), "etc", "hosts").as_uri(), "range": {
                "start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 1}}})
        send({"id": msg["id"], "result": places})
    elif "id" in msg and method:
        send({"id": msg["id"], "result": None})
'''


def install(tools: Path, name: str = "pyright-langserver") -> Path:
    """Put the server where an approved install would leave *name*."""
    folder = tools / "npm" / "node_modules" / ".bin"
    folder.mkdir(parents=True, exist_ok=True)
    script = folder / name
    script.write_text(f"#!{sys.executable}\n" + SOURCE, encoding="utf-8", newline="\n")
    script.chmod(script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    if sys.platform == "win32":
        (folder / f"{name}.cmd").write_text(f'@echo off\r\n"{sys.executable}" "%~dp0{name}" %*\r\n', encoding="utf-8")
    return script


def starts(tools: Path) -> list[int]:
    """The process id of every start so far."""
    return [int(line) for file in (tools / "state").rglob("starts") for line in file.read_text().split()]
