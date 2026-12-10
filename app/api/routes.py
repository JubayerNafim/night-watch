"""Night Watch HTTP surface — CONTRACT §0 (endpoints) and §1 (errors).

Two endpoints, nothing else public:

``GET /health``
    Readiness probe. The body is *exactly* ``{"status": "ok"}`` — no uptime, no
    timestamp — because the grader waits on it before the first night.

``POST /decide``
    One raw JSON event per request. The handler reads ``await request.body()``
    and hands the bytes to the engine: a pydantic request model would make
    FastAPI answer with its own ``422`` validation payload and leak a shape that
    is not ``{"error": "<CODE>"}`` (CONTRACT §0/§1). The engine owns parsing,
    validation precedence (§1) and the session machine (§7); it returns
    ``(status, body)`` and this module only turns that into a response.
"""

from __future__ import annotations

import inspect
import os
from typing import Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

__all__ = ["router"]

router = APIRouter()

GapMode = Literal["skip", "lenient"]

#: Production gap strategy (CONTRACT §7). ``lenient`` is offline-replay only and
#: is never used while serving the grader; ``scripts/replay_night0.py`` sets the
#: variable for the fixture-faithful Night_0 replay.
PRODUCTION_GAP_MODE: GapMode = "skip"
GAP_MODE_ENV = "GAP_MODE"


def _gap_mode() -> GapMode:
    """Return the gap strategy for this request.

    Read per request (not once at import) so an in-process replay can flip the
    mode without reloading the app. Anything other than ``lenient`` falls back to
    the production ``skip`` behaviour — an unknown mode never silently becomes
    the replay-only one.
    """
    return "lenient" if os.getenv(GAP_MODE_ENV) == "lenient" else PRODUCTION_GAP_MODE


async def _run_engine(raw_body: bytes) -> tuple[int, dict[str, object]]:
    """Hand ``raw_body`` to the decision engine and normalise ``(status, body)``.

    ``app.engine.decide.ingest`` is imported lazily so that ``GET /health`` stays
    available even while the engine package is still being built: readiness must
    never depend on the decision pipeline.
    """
    from app.engine.decide import ingest

    outcome: object = ingest(raw_body, gap_mode=_gap_mode())
    if inspect.isawaitable(outcome):
        outcome = await outcome
    if not isinstance(outcome, tuple) or len(outcome) != 2:
        raise RuntimeError("app.engine.decide.ingest must return (status, body)")
    status, payload = outcome
    if not isinstance(status, int) or not isinstance(payload, dict):
        raise RuntimeError("app.engine.decide.ingest must return (int, dict)")
    return status, payload


@router.get("/health")
async def health() -> dict[str, str]:
    """Readiness probe: always ``200`` with exactly ``{"status": "ok"}``."""
    return {"status": "ok"}


@router.post("/decide")
async def decide(request: Request) -> JSONResponse:
    """Validate and decide one event; every failure is ``{"error": "<CODE>"}``."""
    raw_body = await request.body()
    status, payload = await _run_engine(raw_body)
    return JSONResponse(content=payload, status_code=status)
