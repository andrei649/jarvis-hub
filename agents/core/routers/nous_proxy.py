"""H041: ``/v1/nous``, where the owner's own programs on this computer ask his Nous Portal model.

- ``GET  /v1/nous/models``: the one model the account is set up for.
- ``POST /v1/nous/chat/completions``: OpenAI's request and answer, whole or streamed.

Both need all of: the OpenAI-compatible API is on, an *owner* key of it (``routers/openai_compat.py``
admits it, with its rate and size limits), a caller on this computer, and the proxy turned on
(``nous_gateway``). The key is checked before anything is said about the account.
"""
from __future__ import annotations

import asyncio
import re

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from agents.core.llm import nous_proxy
from agents.core.openai_api import protocol
from agents.core.openai_api.protocol import ApiError

from . import openai_compat as api

router = APIRouter(tags=["openai-compatible"])
_NAME = re.compile(r"[A-Za-z0-9_-]{1,40}")


async def _admit_owner(request: Request):
    key = await api._admit(request)
    if not key.owner:
        raise ApiError(403, "Only a key of the owner's opens Nous Portal. Issue one with --owner.", code="owner_key_required")
    from agents import web

    if web._real_client_host(request) not in web._LOCALHOSTS:
        raise ApiError(403, "Nous Portal is lent to programs on this computer only.", code="this_computer_only")
    return key


def _refused(exc: nous_proxy.ProxyRefused) -> JSONResponse:
    return api._error(ApiError(exc.status, str(exc), code=exc.code,
                               err_type="server_error" if exc.status >= 500 else "invalid_request_error",
                               headers={"Retry-After": exc.retry_after} if exc.retry_after else None))


@router.get("/v1/nous/models")
async def nous_proxy_models(request: Request):
    """The account's chosen model. Contacts nobody."""
    try:
        await _admit_owner(request)
        row = await asyncio.to_thread(nous_proxy.open_for, api._orch())
    except ApiError as exc:
        return api._error(exc)
    except nous_proxy.ProxyRefused as exc:
        return _refused(exc)
    return JSONResponse({"object": "list", "data": [{
        "id": row["id"], "object": "model", "created": 0, "owned_by": "nous-portal",
        **({"context_length": row["context"]} if row["context"] else {})}]}, headers=api._NO_STORE)


class _Ends:
    """Ends the request at the portal together with the key's place among the running ones."""

    def __init__(self, slot, answer):
        self.slot, self.answer = slot, answer

    def release(self) -> None:
        self.answer.end()
        self.slot.release()


@router.post("/v1/nous/chat/completions")
async def nous_proxy_chat(request: Request):
    slot = None
    try:
        key = await _admit_owner(request)
        _raw, body = await api._read_json(request)
        orch, stream = api._orch(), protocol.stream_flag(body)
        slot = api._Slot(key, api._limits(request))
        slot.take()
        answer = await nous_proxy.ask(orch, body, stream=stream)
    except ApiError as exc:
        return api._error(exc)
    except nous_proxy.ProxyRefused as exc:
        slot.release()
        return _refused(exc)
    except BaseException:
        if slot is not None:
            slot.release()
        raise
    unused = [name for name in nous_proxy.left_out(body) if _NAME.fullmatch(name)][:20]
    said = {"X-Nerva-Left-Out": ", ".join(unused)} if unused else {}
    if not stream:
        slot.release()
        return JSONResponse(answer.body, headers={**api._NO_STORE, **said})
    return api._SlotStreamingResponse(_Ends(slot, answer), answer.stream(), media_type="text/event-stream",
                                      headers={**api._SSE_HEADERS, **said})


__all__ = ["router"]
