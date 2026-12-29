"""Persistent curated market watchlist (0.39) — the saved-watchlist CRUD surface.

`routers/market.py` evaluates band rules against quotes you *provide* each request;
this persists the watchlist itself so the owner curates it once. Kept in its own
module (not folded into `market.py`) so the two concerns stay separable.

Read-mostly + offline: it holds `{symbol, low, high, note}` entries only — no quotes
are fetched and no trade is ever proposed (acting on a signal stays a kernel-gated,
approval-held action; live quotes / bank data are owner-gated wiring).
"""

import time
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from agents.core.routers._deps import user_guard
from agents.core.security.store_seal import MaskedEdit, restore_edit
from agents.core.session_access import without_words
from agents.core.web_helpers import MaskedRoute, error_json, nocache_json

router = APIRouter(tags=["market"], route_class=MaskedRoute)      # H495


#: A limit that is kept: every answer with the list has to carry it, so it is a number JSON has.
Amount = Annotated[float, Field(ge=-1e15, le=1e15, allow_inf_nan=False)]


class SaveWatchBody(BaseModel):
    symbol: str = Field(..., max_length=24)
    low: Amount | None = None
    high: Amount | None = None
    note: str = Field("", max_length=200)


@router.get("/api/market/watchlist/saved", dependencies=[Depends(user_guard)])
async def market_watchlist_saved():
    """The curated, persisted watchlist + stats (symbols/bands the owner saved once)."""
    from agents.core.market.watchlist_store import WatchlistStore
    s = WatchlistStore()
    return nocache_json({"watches": without_words(s.list(), "note"), "stats": s.stats()})


@router.post("/api/market/watchlist/saved", dependencies=[Depends(user_guard)])
async def market_watchlist_save(body: SaveWatchBody):
    """Add/upsert a symbol in the curated watchlist (one entry per symbol)."""
    from agents.core.market.watchlist_store import WatchlistStore
    try:
        store = WatchlistStore()
        note = restore_edit((store.get(body.symbol) or {}).get("note", ""), body.note)      # H495: as the list showed it
        item = store.add(symbol=body.symbol, low=body.low, high=body.high, note=note, now=time.time())
    except MaskedEdit as e:
        return nocache_json({"ok": False, "error": str(e)}, status_code=422)
    except ValueError as e:
        # CWE-209: never echo the raw exception text back to the client. error_json
        # logs the full detail server-side and returns only this static message.
        return error_json(
            e, 422,
            "invalid watch: symbol is required and low must not exceed high",
            extra={"ok": False},
        )
    return nocache_json({"ok": True, "watch": item})


@router.delete("/api/market/watchlist/saved/{symbol}", dependencies=[Depends(user_guard)])
async def market_watchlist_remove(symbol: str):
    """Remove a symbol from the curated watchlist."""
    from agents.core.market.watchlist_store import WatchlistStore
    return nocache_json({"ok": True, "removed": WatchlistStore().remove(symbol)})
