"""Markdown to HTML for the documentation site (``scripts/build_docs.py``), with the standard library alone.

The same marks as the page in the app (``frontend/src/markdown.tsx``) and nested lists, quotes and code inside a
list item. Every character of a text is escaped, so raw HTML in a document is shown as the text it is. The one
exception is ``<a id="name"></a>``, a place to link to.
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterator

_FENCE = re.compile(r"^(\s*)(`{3,}|~{3,})\s*([\w+-]*)")
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_ITEM = re.compile(r"^(\s*)([-*+]|\d{1,3}[.)])(\s+)(.*)$")
_RULE = re.compile(r"^\s*(?:-{3,}|\*{3,}|_{3,})\s*$")
_DIVIDER = re.compile(r"^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$")
_PLACE = re.compile(r"""<a id="([A-Za-z0-9_.-]+)"></a>""")
_INLINE = re.compile(r"(?P<tick>`+)(?P<code>.+?)(?P=tick)(?!`)|(?P<image>!?)\[(?P<label>(?:[^\[\]]|\[[^\[\]]*\])*)\]\((?P<url>[^()\s]*(?:\([^()\s]*\)[^()\s]*)*)\)"
                     r"|<(?P<auto>https?://[^\s<>]+)>|(?P<bare>https?://[^\s<>()\[\]`*]+[^\s<>()\[\]`*.,;:!?'\"])"
                     r"|\*\*(?P<bold>(?=\S)[^\n]+?(?<=\S))\*\*|(?<![\w*])\*(?P<italic>[^\s*](?:[^*\n]*[^\s*])?)\*(?![\w*])"
                     r"|(?<![\w_])_(?P<under>[^\s_](?:[^_\n]*[^\s_])?)_(?![\w_])|\\(?P<raw>[\\`*_{}\[\]()#+.!|<>-])")


def inline(text: str) -> str:
    out, at = [], 0
    for found in _INLINE.finditer(text):
        out.append(html.escape(text[at:found.start()], quote=False))
        at = found.end()
        kind = found.lastgroup if found["label"] is None else "link"
        if found["code"] is not None:
            code = found["code"]
            code = code[1:-1] if code[:1] == code[-1:] == " " and code.strip() else code
            out.append(f"<code>{html.escape(code, quote=False)}</code>")
        elif kind == "link":
            label = inline(found["label"])
            out.append(label if found["image"] or not _may_lead(found["url"]) else f'<a href="{html.escape(found["url"])}">{label}</a>')
        elif url := found["auto"] or found["bare"]:
            out.append(f'<a href="{html.escape(url)}">{html.escape(url, quote=False)}</a>')
        elif found["bold"] is not None:
            out.append(f"<strong>{inline(found['bold'])}</strong>")
        elif (words := found["italic"] or found["under"]) is not None:
            out.append(f"<em>{inline(words)}</em>")
        else:
            out.append(html.escape(found["raw"], quote=False))
    out.append(html.escape(text[at:], quote=False))
    return "".join(out)


def _may_lead(url: str) -> bool:
    """An address of the web or of this site: never ``javascript:`` or ``data:``."""
    return bool(re.match(r"(?i)https?://[^/\\]", url)) or not re.match(r"[^/#?.]*:|//|/\\", url)


def _cells(row: str) -> list[str]:
    row = re.sub(r"^\s*\||\|\s*$", "", row)
    return [cell.strip().replace("\\|", "|") for cell in re.split(r"(?<!\\)\|", row)]


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def render(markdown: str, anchors: Iterator[str]) -> str:
    """*markdown* as HTML. *anchors* gives the names of its headings, in their order."""
    return "\n".join(_blocks(markdown.expandtabs(4).split("\n"), anchors))


def _blocks(lines: list[str], anchors: Iterator[str]) -> list[str]:
    out, at = [], 0
    while at < len(lines):
        line = lines[at]
        if not line.strip():
            at += 1
        elif fence := _FENCE.match(line):
            end = next((n for n in range(at + 1, len(lines)) if lines[n].strip().startswith(fence[2]) and not lines[n].strip().strip(fence[2][0])), len(lines))
            code = "\n".join(row[min(len(fence[1]), _indent(row)):] for row in lines[at + 1:end])
            out.append(f"<pre><code>{html.escape(code, quote=False)}</code></pre>")
            at = end + 1
        elif heading := _HEADING.match(line):
            level = len(heading[1])
            out.append(f'<h{level} id="{html.escape(next(anchors))}">{inline(heading[2])}</h{level}>')
            at += 1
        elif _RULE.match(line):
            out.append("<hr>")
            at += 1
        elif _PLACE.fullmatch(line.strip()):
            out.append(line.strip())
            at += 1
        elif line.lstrip().startswith(">"):
            end = at
            while end < len(lines) and (lines[end].lstrip().startswith(">") or (lines[end].strip() and not _starts(lines, end))):
                end += 1
            inner = [re.sub(r"^\s*> ?", "", row) for row in lines[at:end]]
            out += ["<blockquote>", *_blocks(inner, anchors), "</blockquote>"]
            at = end
        elif "|" in line and at + 1 < len(lines) and _DIVIDER.match(lines[at + 1]) and "|" in lines[at + 1]:
            head, end = _cells(line), at + 2
            while end < len(lines) and lines[end].strip().startswith("|"):
                end += 1
            rows = [_cells(row) for row in lines[at + 2:end]]
            out += ['<div class="wide"><table>', "<thead><tr>" + "".join(f"<th>{inline(cell)}</th>" for cell in head) + "</tr></thead>", "<tbody>",
                    *("<tr>" + "".join(f"<td>{inline(cell)}</td>" for cell in (row + [""] * len(head))[:len(head)]) + "</tr>" for row in rows), "</tbody></table></div>"]
            at = end
        elif item := _ITEM.match(line):
            at = _list(lines, at, item, anchors, out)
        else:
            end = at + 1
            while end < len(lines) and lines[end].strip() and not _starts(lines, end):
                end += 1
            words = "\n".join(row.strip() for row in lines[at:end])
            places = "".join(match[0] for match in _PLACE.finditer(words))
            out.append(f"{places}<p>{inline(_PLACE.sub('', words).replace(chr(10), ' '))}</p>")
            at = end
    return out


def _starts(lines: list[str], at: int) -> bool:
    """Whether a block of its own begins on this line, which ends the paragraph before it."""
    line = lines[at]
    item = _ITEM.match(line)
    return bool(_FENCE.match(line) or _HEADING.match(line) or _RULE.match(line) or line.lstrip().startswith(">")
                or (item and (item[2] in "-*+" or item[2][:-1] == "1"))
                or ("|" in line and at + 1 < len(lines) and _DIVIDER.match(lines[at + 1]) and "|" in lines[at + 1]))


def _list(lines: list[str], at: int, first: re.Match, anchors: Iterator[str], out: list[str]) -> int:
    base, ordered = len(first[1]), first[2][-1:] in ".)" and first[2][:1].isdigit()
    start = int(first[2][:-1]) if ordered else 1
    out.append((f'<ol start="{start}">' if start != 1 else "<ol>") if ordered else "<ul>")
    while at < len(lines):
        item = _ITEM.match(lines[at])
        if not item or len(item[1]) > base + 1 or len(item[1]) < base or (item[2][:1].isdigit() != ordered):
            break
        inside = len(item[1]) + len(item[2]) + min(len(item[3]), 4)
        body, at = [item[4]], at + 1
        while at < len(lines):
            line, blank = lines[at], not lines[at].strip()
            if blank:
                after = next((row for row in lines[at + 1:] if row.strip()), "")
                if not after or _indent(after) <= base:
                    break
                body.append("")
            elif _indent(line) > base:
                body.append(line[min(_indent(line), inside):])
            elif _starts(lines, at) or ((next_one := _ITEM.match(line)) and next_one[2][:1].isdigit() == ordered):
                break
            else:
                body.append(line.strip())         # a line that goes on without being moved in
            at += 1
        inner = _blocks(body, anchors)
        if inner and inner[0].startswith("<p>") and sum(part.startswith("<p>") for part in inner) == 1:
            inner[0] = inner[0][3:-4]             # one paragraph: a list as it is usually written
        out += [f"<li>{inner[0] if inner else ''}", *inner[1:], "</li>"]
        while at < len(lines) and not lines[at].strip():
            following = next((n for n in range(at, len(lines)) if lines[n].strip()), None)
            if following is None or not (again := _ITEM.match(lines[following])) or not base <= len(again[1]) <= base + 1:
                break
            at = following
    out.append("</ol>" if ordered else "</ul>")
    return at

