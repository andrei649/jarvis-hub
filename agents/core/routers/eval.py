"""Dataset regression / eval endpoints (H9.3b) — extracted from web.py (CLN-3).

Covers the `/api/eval/datasets*` surface: list versioned eval datasets, recent
runs, run comparison, and running a dataset version through the live orchestrator.

The `_dataset_store` singleton + its accessor move here with the domain (no test
rebinds `web._dataset_store` — grep-confirmed), so this router owns it outright.
The orchestrator is resolved at request time via `get_orch()` (late binding to
`web.orch`), matching the other extracted routers — no static import edge into web.
"""

from typing import Optional

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from agents.core.app_state import get_orch
from agents.core.routers._deps import refused_to_guests, user_guard
from agents.core.session_access import kept_apart
from agents.core.turn_runtime import not_answered
from agents.core.web_helpers import nocache_json

router = APIRouter(tags=["eval"])

_dataset_store = None


def _get_dataset_store():
    global _dataset_store
    if _dataset_store is None:
        from agents.core.observability.datasets import DatasetStore
        _dataset_store = DatasetStore()
    return _dataset_store


def _owners_only():
    """H435: the refusal for a guest. A dataset's cases are turns of the owner's that were
    promoted from the review queue, and a run puts them before the model again."""
    return refused_to_guests("Eval datasets hold the owner's messages.")


class DatasetRunBody(BaseModel):
    name: str = Field(..., max_length=128)
    version: Optional[int] = None


@router.get("/api/eval/datasets", dependencies=[Depends(user_guard)])
async def list_eval_datasets():
    """List versioned eval datasets with their latest score (H9.3b)."""
    return nocache_json({"datasets": [] if kept_apart() else _get_dataset_store().list_datasets()})


@router.get("/api/eval/datasets/{name}/runs", dependencies=[Depends(user_guard)])
async def list_dataset_runs(name: str, limit: int = Query(20, ge=1, le=200)):
    """Recent run summaries for a dataset (most-recent first)."""
    return _owners_only() or nocache_json({"name": name, "runs": _get_dataset_store().runs(name, limit)})


@router.get("/api/eval/datasets/{name}/compare", dependencies=[Depends(user_guard)])
async def compare_dataset_runs(name: str, a: str = Query(...), b: str = Query(...)):
    """Diff two runs (a=baseline, b=candidate): regressions + score delta."""
    return _owners_only() or nocache_json(_get_dataset_store().compare(name, a, b))


@router.post("/api/eval/datasets/run", dependencies=[Depends(user_guard)])
async def run_eval_dataset(body: DatasetRunBody):
    """Run a dataset version through the live orchestrator and record the run."""
    refused = _owners_only()
    if refused is not None:
        return refused
    orch = get_orch()
    if not orch:
        return nocache_json({"error": "not initialized"}, status_code=503)

    async def _runner(prompt: str) -> str:
        reply = await orch.handle_input(prompt, channel="eval")
        if not_answered(reply):
            raise RuntimeError(reply)          # the case failed; that text is not its answer
        return reply

    result = await _get_dataset_store().run_dataset(body.name, _runner, body.version)
    status = 404 if result.get("error") else 200
    return nocache_json(result, status_code=status)
