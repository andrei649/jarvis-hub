"""``nerva sessions search``: owner search over message text, through the desktop's own route."""
from __future__ import annotations

import json
import re

from agents.core.validation import is_valid_session_id

from .client import HubError, HubUnavailable
from .session_history import MAX_OUTPUT_BYTES, display_text

MAX_PAGES = 100
MAX_LIMIT = 20
_CURSOR = re.compile(r"[1-9][0-9]{0,8}\.[0-9a-f]{64}")
_INVALID = "Invalid search page"


def register(verbs) -> None:
    import argparse

    search = verbs.add_parser(
        "search", help="find messages in retained native, archived and imported conversations",
        description="Search the text of retained conversations as the owner. All words must appear in "
                    "one message. Nothing is sent to a model.",
        epilog="Resume with --cursor TOKEN and the same words. If the order changed, run the search "
               "again without --cursor. Read a match with: nerva sessions transcript SESSION_ID")
    search.add_argument("query", help="words to find, 1..256 characters")
    search.add_argument("--limit", type=int, default=MAX_LIMIT, help="matches per page, 1..20 (default 20)")
    search.add_argument("--cursor", help="continuation from an earlier page")
    search.add_argument("--all", dest="all_pages", action="store_true",
                        help=f"follow every page, up to {MAX_PAGES}")
    search.add_argument("--json", action="store_true", default=argparse.SUPPRESS)


#: H693: what the hub says about its search index when the index did not answer alone.
_INDEX_SAYS = {
    "damaged": "The search index was damaged. These matches come from the saved conversations themselves, and "
               "Nerva makes the index again.",
    "filling": "The search index is still being filled; the rest was read from the saved conversations.",
    "unavailable": "The search index cannot be used now; these matches come from the saved conversations themselves.",
}


def _page(raw: object, limit: int) -> dict:
    """The public contract of one page; anything else is refused rather than printed."""
    if (not isinstance(raw, dict) or not isinstance(raw.get("hits"), list) or len(raw["hits"]) > limit
            or type(raw.get("truncated")) is not bool
            or not isinstance(raw.get("stopped_by"), (str, type(None)))
            or raw.get("index") not in (None, *_INDEX_SAYS)):
        raise ValueError(_INVALID)
    cursor = raw.get("next_cursor")
    if cursor is not None and (not isinstance(cursor, str) or not _CURSOR.fullmatch(cursor)):
        raise ValueError(_INVALID)
    hits = []
    for hit in raw["hits"]:
        if (not isinstance(hit, dict) or not is_valid_session_id(hit.get("session_id"))
                or type(hit.get("turn")) is not int or hit.get("role") not in ("user", "assistant")
                or not isinstance(hit.get("snippet"), str)
                or any(not isinstance(hit.get(key), (str, type(None))) for key in ("timestamp", "agent_id"))):
            raise ValueError(_INVALID)
        hits.append({key: hit.get(key) for key in
                     ("session_id", "turn", "role", "timestamp", "agent_id", "snippet")})
    return {"hits": hits, "truncated": raw["truncated"], "stopped_by": raw["stopped_by"], "next_cursor": cursor,
            "index": raw.get("index")}


def collect(client, query: str, *, limit: int, cursor: str | None, all_pages: bool) -> dict:
    hits, pages, seen, incomplete, index = [], 0, {cursor}, None, None
    for _ in range(MAX_PAGES):
        page = _page(client.post("/sessions/search", {"query": query, "limit": limit,
                                                      **({"cursor": cursor} if cursor else {})}), limit)
        hits += page["hits"]
        pages += 1
        # A page stops for its size or because some history could not be searched. Only the
        # second is still true once the next page is read.
        if page["stopped_by"] not in (None, "limit", "page_budget"):
            incomplete = page["stopped_by"]
        index = index or page["index"]
        cursor = page["next_cursor"]
        if cursor is None or not all_pages:
            break
        if cursor in seen:
            raise ValueError(_INVALID)
        seen.add(cursor)
    stopped_by = incomplete or page["stopped_by"]
    return {"hits": hits, "pages": pages, "truncated": stopped_by is not None,
            "stopped_by": stopped_by, "next_cursor": cursor, **({"index": index} if index else {})}


def run(ns, ctx) -> int:
    from .nerva import EXIT_FAILED, EXIT_NO_HUB, EXIT_OK, EXIT_USAGE, not_let_in

    if (not ns.query.strip() or len(ns.query) > 256 or not 1 <= ns.limit <= MAX_LIMIT
            or (ns.cursor is not None and not _CURSOR.fullmatch(ns.cursor))):
        ctx.err.write("Invalid search options; see sessions search --help.\n")
        return EXIT_USAGE
    try:
        found = collect(ctx.client(), ns.query, limit=ns.limit, cursor=ns.cursor, all_pages=ns.all_pages)
        encoded = json.dumps(found, ensure_ascii=False, indent=2) + "\n"
        if len(encoded.encode("utf-8")) > MAX_OUTPUT_BYTES:
            raise ValueError(_INVALID)
    except HubUnavailable:
        ctx.err.write("Conversation search hub unavailable.\n")
        return EXIT_NO_HUB
    except HubError as exc:
        if exc.status in (401, 403):
            return not_let_in(ctx, exc, "Conversation search refused.")
        if exc.status == 409:
            ctx.err.write("The order of matches changed. Run the search again without --cursor.\n")
        elif exc.status == 400:
            ctx.err.write("The hub refused these words. Use up to 8 words in one search.\n")
        else:
            ctx.err.write("Conversation search refused.\n")
        return EXIT_FAILED
    except (ValueError, TypeError, RecursionError, UnicodeError):
        ctx.err.write("Could not read the search results.\n")
        return EXIT_FAILED
    if ns.json:
        ctx.out.write(encoded)
        return EXIT_OK
    for hit in found["hits"]:
        ctx.say("  ".join(display_text(value) for value in (
            hit["session_id"], f"#{hit['turn']}", hit["timestamp"], hit["agent_id"] or hit["role"], hit["snippet"])))
    if not found["hits"]:
        ctx.say("No matching messages on this page." if found["truncated"] else "No matching messages.")
    if found["next_cursor"]:
        ctx.err.write(f"More to search. Resume with --cursor {found['next_cursor']} and the same words.\n")
    if found["stopped_by"] not in (None, "limit", "page_budget"):
        ctx.err.write(f"Some conversations could not be searched ({display_text(found['stopped_by'])}).\n")
    if found.get("index"):
        ctx.err.write(_INDEX_SAYS[found["index"]] + "\n")
    return EXIT_OK
