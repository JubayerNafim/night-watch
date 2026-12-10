"""Session machine: ordering, out-of-order gaps and idempotency (CONTRACT §7).

``submit`` is the only entry point the request orchestrator needs. It owns the
per-session sequencing (§7), the out-of-order buffer plus the gap
``asyncio.Event`` machine (§7), duplicate/stale/closed detection and the ``ts``
ordering rule (§1), and it calls the injected ``process`` callback under the
pinned lock order (§9).

Lock discipline (§9)
--------------------
The session lock is held while sequencing, buffering and processing; the account
locks of every account the event may touch are taken *inside* the session lock,
so the acquisition order is always session → account and no two ledger writers
can interleave. No lock is ever held across a gap ``Event.wait()``: a waiter
releases the session lock before awaiting the gap and re-acquires it afterwards.

Bookkeeping outside the frozen ``SessionState``
-----------------------------------------------
Three things §7 needs have no field on the frozen state object: the canonical JSON
of every accepted payload (idempotency needs the *payload*, while ``cached``
only holds ``Decision``), the error responses consumed under a ``seq``
(``422 COMPILATION_FAILED`` must be replayed, §1/§7) and the ``ts`` of the last
processed event (the §1 ordering rule compares against it). All three are
attached to the session object itself, so they live and die with that session and
can never leak between stores, tests or nights (§7 isolation).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from contextlib import AsyncExitStack
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal, cast

from app.models.decision import Decision
from app.models.envelope import BaseEvent
from app.models.errors import ErrorCode
from app.models.events import AnalystVerdictEvent, Counterparty, Event, TransferEvent
from app.models.state_types import SessionState

if TYPE_CHECKING:
    from app.state.store import MemoryStore

__all__ = ["GapMode", "canonical_payload", "remember_error", "submit"]

GapMode = Literal["skip", "lenient"]

type Response = tuple[int, dict[str, object]]

_PAYLOADS_ATTR = "_nw_payloads"
_ERRORS_ATTR = "_nw_errors"
_LAST_TS_ATTR = "_nw_last_processed_ts"

_PAYLOAD_MISMATCH: Response = (409, {"error": ErrorCode.PAYLOAD_MISMATCH.value})
_STALE_SEQ: Response = (409, {"error": ErrorCode.STALE_SEQ.value})
_INVALID_FIELD: Response = (400, {"error": ErrorCode.INVALID_FIELD.value})


# --------------------------------------------------------------------------- #
# Canonical payloads (§7 idempotency)
# --------------------------------------------------------------------------- #


def _json_normalize(value: object) -> object:
    """Recursively reduce ``value`` to plain JSON types before canonical dumping."""
    if isinstance(value, dict):
        return {str(key): _json_normalize(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_normalize(item) for item in value]
    return value


def canonical_payload(raw: dict[str, Any]) -> str:
    """Type-strict canonical JSON for a raw event (CONTRACT §7 idempotency).

    ``json.dumps`` keeps JSON types apart — ``1`` dumps as ``"1"``, ``true`` as
    ``"true"`` and ``1.0`` as ``"1.0"`` — while ``sort_keys`` and the compact
    separators make object key order and whitespace irrelevant.

    ``received_at`` is dropped before comparison: a duplicate delivery may carry
    a different ``received_at`` (CONTRACT §7 clarification) and still be the
    same event; everything else in the payload must match exactly.
    """
    normalized = _json_normalize(raw)
    if isinstance(normalized, dict):
        normalized.pop("received_at", None)
    return json.dumps(
        normalized, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )


def _payloads(session: SessionState) -> dict[int, str]:
    """Per-session canonical payloads, created on first use."""
    existing = getattr(session, _PAYLOADS_ATTR, None)
    if isinstance(existing, dict):
        return cast("dict[int, str]", existing)
    created: dict[int, str] = {}
    setattr(session, _PAYLOADS_ATTR, created)
    return created


def _consumed_errors(session: SessionState) -> dict[int, Response]:
    """Per-session error responses consumed under a ``seq`` (created on first use)."""
    existing = getattr(session, _ERRORS_ATTR, None)
    if isinstance(existing, dict):
        return cast("dict[int, Response]", existing)
    created: dict[int, Response] = {}
    setattr(session, _ERRORS_ATTR, created)
    return created


def remember_error(session: SessionState, seq: int, status: int, body: dict[str, object]) -> None:
    """Cache an error response under ``seq`` so an identical replay returns it again.

    Used for ``422 COMPILATION_FAILED``: §1 pins that the event *consumes* its
    ``seq``, and §7 pins that a duplicate ``seq`` returns the cached body.
    """
    _consumed_errors(session)[seq] = (status, dict(body))


def _duplicate_response(session: SessionState, seq: int, canonical: str) -> Response | None:
    """The response for a ``seq`` this session already answered, or ``None``.

    A recorded error body (§1 ``422``) wins over the cached ``Decision``; either
    way the arriving payload must match the recorded one after canonicalization,
    else ``409 PAYLOAD_MISMATCH`` (§7) with the original state preserved.
    """
    stored_error = _consumed_errors(session).get(seq)
    cached = session.cached.get(seq)
    if stored_error is None and cached is None:
        return None
    recorded = _payloads(session).get(seq)
    if recorded is not None and recorded != canonical:
        return _PAYLOAD_MISMATCH
    if stored_error is not None:
        status, body = stored_error
        return status, dict(body)
    if cached is None:  # pragma: no cover - defensive: a record without a response
        return None
    return 200, cached.to_wire()


# --------------------------------------------------------------------------- #
# Ordering helpers (§1, §7)
# --------------------------------------------------------------------------- #


def _ts_ordered(session: SessionState, event: BaseEvent) -> bool:
    """``ts`` strictly increasing by ``seq`` (CONTRACT §1, pinned).

    The arriving event must be later than the last processed event and earlier
    than the smallest buffered event with a higher ``seq``.
    """
    last_ts = _last_processed_ts(session)
    if last_ts is not None and not last_ts < event.ts:
        return False
    higher = [seq for seq in session.buffered if seq > event.seq]
    if not higher:
        return True
    return event.ts < session.buffered[min(higher)].ts


def _last_processed_ts(session: SessionState) -> datetime | None:
    """``ts`` of the last event this session machine processed (``None`` before any)."""
    value = getattr(session, _LAST_TS_ATTR, None)
    return value if isinstance(value, datetime) else None


def _set_last_processed_ts(session: SessionState, ts: datetime) -> None:
    setattr(session, _LAST_TS_ATTR, ts)


def _advance(session: SessionState) -> None:
    """Move ``next_seq`` past every seq already skipped."""
    while session.next_seq in session.skipped:
        session.next_seq += 1


def _skip_through(session: SessionState, upto: int) -> None:
    """Mark ``(next_seq … upto-1)`` skipped, leaving buffered seqs to be drained."""
    for seq in range(session.next_seq, upto):
        if seq not in session.buffered:
            session.skipped.add(seq)
    _advance(session)


def _gap_event(session: SessionState, missing: int) -> asyncio.Event:
    """The (fresh, unset) ``asyncio.Event`` every waiter on ``missing`` blocks on.

    Reusing the registered event lets concurrent waiters share one wake-up; a
    still-set event is replaced so a stale set can never busy-spin the loop.
    """
    registered = session.gaps.get(missing)
    if registered is None or registered.is_set():
        registered = asyncio.Event()
        session.gaps[missing] = registered
    return registered


def _wake_gaps(session: SessionState) -> None:
    """Release every waiter whose missing seq is now resolved (or the night closed)."""
    for missing, gap in session.gaps.items():
        if session.closed or missing < session.next_seq:
            gap.set()


# --------------------------------------------------------------------------- #
# Ledger scope (§9)
# --------------------------------------------------------------------------- #


def _account_ids(event: BaseEvent) -> list[str]:
    """Ledger accounts named by ``event``: its own and, for INTERNAL, the receiver's."""
    ids: list[str] = []
    account_id = getattr(event, "account_id", None)
    if isinstance(account_id, str):
        ids.append(account_id)
    counterparty = getattr(event, "counterparty", None)
    if (
        isinstance(event, TransferEvent)
        and event.rail == "INTERNAL"
        and isinstance(counterparty, Counterparty)
    ):
        ids.append(counterparty.account_id)
    return ids


def _referenced_event(session: SessionState, seq: int) -> BaseEvent | None:
    """The processed event with ``seq``, or ``None`` when it is not in history."""
    for processed in session.history:
        if processed.seq == seq:
            return processed.event
    return None


def _touched_accounts(session: SessionState, event: BaseEvent) -> tuple[str, ...]:
    """Accounts whose ledger the event may mutate, sorted for a stable lock order.

    Money-In and Money-Out touch their own ``account_id``; an ``INTERNAL``
    transfer also touches ``counterparty.account_id`` (§8). An
    ``ANALYST_VERDICT`` touches the account of the event it references (§8).
    """
    referenced: BaseEvent | None = event
    if isinstance(event, AnalystVerdictEvent):
        referenced = _referenced_event(session, event.ref_seq)
    ids = [] if referenced is None else _account_ids(referenced)
    return tuple(sorted({account_id for account_id in ids if account_id in session.accounts}))


async def _apply(
    store: MemoryStore,
    session: SessionState,
    event: BaseEvent,
    process: Callable[[BaseEvent, SessionState], Decision],
) -> Decision:
    """Process one contiguous event under the account locks, then cache and advance."""
    decision: Decision
    async with AsyncExitStack() as stack:
        for account_id in _touched_accounts(session, event):
            await stack.enter_async_context(store.account_lock(session.session_id, account_id))
        decision = process(event, session)
    session.cached[event.seq] = decision
    session.next_seq = event.seq + 1
    _set_last_processed_ts(session, event.ts)
    return decision


async def _drain(
    store: MemoryStore,
    session: SessionState,
    process: Callable[[BaseEvent, SessionState], Decision],
) -> None:
    """Process every contiguous buffered event in ``seq`` order, then wake waiters."""
    _advance(session)
    while not session.closed:
        buffered = session.buffered.get(session.next_seq)
        if buffered is None:
            break
        await _apply(store, session, buffered, process)
        del session.buffered[buffered.seq]
        _advance(session)
    _wake_gaps(session)


# --------------------------------------------------------------------------- #
# Public entry point
# --------------------------------------------------------------------------- #


async def _wait(gap: asyncio.Event, timeout: float) -> bool:
    """Await ``gap`` for at most ``timeout`` seconds; ``False`` when it expired."""
    try:
        await asyncio.wait_for(gap.wait(), timeout=timeout)
    except TimeoutError:
        return False
    return True


async def submit(
    event: BaseEvent,
    raw: dict[str, Any],
    session: SessionState,
    store: MemoryStore,
    process: Callable[[BaseEvent, SessionState], Decision],
    gap_mode: GapMode = "skip",
) -> Response:
    """Sequence one validated event into its session (CONTRACT §7).

    Returns the ``(status, body)`` pair the API layer must answer with. ``process``
    is the pipeline (``app.engine.pipeline.process_event`` bound to a clock); it
    is called exactly once per accepted event, in ``seq`` order, under the
    session lock.
    """
    canonical = canonical_payload(raw)
    timeout = session.config.gap_timeout_ms / 1000.0
    session_id = session.session_id

    while True:
        async with store.session_lock(session_id):
            if session.closed:
                return _STALE_SEQ
            replay = _duplicate_response(session, event.seq, canonical)
            if replay is not None:
                return replay
            if event.seq < session.next_seq:
                return _STALE_SEQ
            already_buffered = event.seq in session.buffered
            if not already_buffered and not _ts_ordered(session, event):
                return _INVALID_FIELD
            recorded = _payloads(session).get(event.seq)
            if already_buffered and recorded is not None and recorded != canonical:
                return _PAYLOAD_MISMATCH
            if event.seq == session.next_seq:
                decision = await _apply(store, session, event, process)
                _payloads(session)[event.seq] = canonical
                await _drain(store, session, process)
                return 200, decision.to_wire()
            # Out of order: buffer under the lock, register the smallest missing
            # gap, then release everything before awaiting it (§9).
            session.buffered[event.seq] = cast("Event", event)
            _payloads(session)[event.seq] = canonical
            missing = session.next_seq
            gap = _gap_event(session, missing)

        filled = await _wait(gap, timeout)
        if filled or gap_mode == "lenient":
            # The gap filled: re-examine under the lock. In lenient mode a timeout
            # never skips (§7 offline replay only), so the wait simply continues.
            continue

        # skip mode: the gap expired, move past the missing seqs and drain.
        async with store.session_lock(session_id):
            if session.closed:
                return _STALE_SEQ
            _skip_through(session, event.seq)
            await _drain(store, session, process)
            replay = _duplicate_response(session, event.seq, canonical)
            if replay is not None:
                return replay
        # A buffered predecessor still blocks this seq: wait again for the new gap.
