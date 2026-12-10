"""Skip-mode gap semantics — CONTRACT §7 (out-of-order), §11 (no deadlock).

A synthetic ``SESSION_START`` with ``gap_timeout_ms = 100`` drives the real
``app.engine.decide.ingest`` against a fresh ``MemoryStore``:

* an out-of-order event is buffered and answered once the gap fills,
* an expired gap skips the missing seqs, answers, and makes late arrivals
  ``409 STALE_SEQ``,
* the timeout path finishes under a hard ``asyncio`` deadline (no deadlock),
* ``gap_mode="lenient"`` (offline replay only) never skips.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from datetime import datetime, timedelta, timezone
from typing import Any

from app.engine.decide import ingest
from app.state.store import MemoryStore

DHAKA = timezone(timedelta(hours=6))
BASE = datetime(2026, 12, 10, 22, 30, tzinfo=DHAKA)

SESSION_ID = "S-GAP-SKIP"
ACCOUNT_ID = "A-GAP-1"
CUSTOMER_ID = "C-GAP-1"
GAP_TIMEOUT_MS = 100
HARD_TIMEOUT_SECONDS = 10.0

ACK_BODY: dict[str, object] = {
    "decision": "ACK",
    "reason_codes": ["NONE"],
    "matched_rules": [],
    "actions": [],
}

CUSTOMER: dict[str, Any] = {
    "id": CUSTOMER_ID,
    "segment": "SALARIED",
    "age_band": "26-35",
    "avg_monthly_out": 30000,
    "home_geo": "Rajshahi",
    "account_age_days": 1460,
    "last_active_days": 1,
}


# --------------------------------------------------------------------------- #
# Event builders (fully valid payloads, so real validation accepts them)
# --------------------------------------------------------------------------- #


def _ts(seq: int) -> str:
    return (BASE + timedelta(minutes=seq)).isoformat()


def _session_start(session_id: str = SESSION_ID) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": 1,
        "type": "SESSION_START",
        "ts": BASE.isoformat(),
        "received_at": BASE.isoformat(),
        "config": {
            "night_start": BASE.isoformat(),
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": GAP_TIMEOUT_MS,
            "accounts": [
                {"account_id": ACCOUNT_ID, "customer_id": CUSTOMER_ID, "balance": 80000},
            ],
            "rules": {
                "version": "GAP-TEST",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [],
            },
        },
    }


def _login(seq: int, session_id: str = SESSION_ID) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "LOGIN",
        "ts": _ts(seq),
        "received_at": _ts(seq),
        "customer": CUSTOMER,
        "device_id": "D-GAP-1",
        "geo": "Dhaka",
        "success": False,
    }


def _encode(event: dict[str, Any]) -> bytes:
    return json.dumps(event).encode("utf-8")


async def _start(store: MemoryStore, session_id: str = SESSION_ID) -> None:
    status, body = await ingest(_encode(_session_start(session_id)), store=store)
    assert (status, body) == (200, ACK_BODY)


def _session(store: MemoryStore, session_id: str = SESSION_ID) -> Any:
    session = store.get(session_id)
    assert session is not None, f"session {session_id} was never created"
    return session


# --------------------------------------------------------------------------- #
# Buffering (§7)
# --------------------------------------------------------------------------- #


def test_out_of_order_event_buffers_until_the_gap_fills() -> None:
    async def scenario() -> tuple[int, dict[str, object], int, dict[str, object], list[int]]:
        store = MemoryStore()
        await _start(store)

        waiting = asyncio.ensure_future(ingest(_encode(_login(3)), store=store))
        await asyncio.sleep(0.02)
        buffered = sorted(_session(store).buffered)
        assert buffered == [3], "seq 3 must be buffered while seq 2 is missing"

        filler = await ingest(_encode(_login(2)), store=store)
        out_of_order = await waiting
        history = [processed.seq for processed in _session(store).history]
        return filler[0], filler[1], out_of_order[0], out_of_order[1], history

    filler_status, filler_body, ooo_status, ooo_body, history = asyncio.run(
        asyncio.wait_for(scenario(), timeout=HARD_TIMEOUT_SECONDS)
    )

    assert (filler_status, filler_body) == (200, ACK_BODY)
    assert (ooo_status, ooo_body) == (200, ACK_BODY)
    assert history == [1, 2, 3], "buffered events must drain in seq order"


# --------------------------------------------------------------------------- #
# Skip on expiry (§7)
# --------------------------------------------------------------------------- #


def test_expired_gap_skips_the_missing_seq_and_answers() -> None:
    async def scenario() -> tuple[int, dict[str, object], MemoryStore]:
        store = MemoryStore()
        await _start(store)
        status, body = await ingest(_encode(_login(3)), store=store)
        return status, body, store

    status, body, store = asyncio.run(
        asyncio.wait_for(scenario(), timeout=HARD_TIMEOUT_SECONDS)
    )

    assert (status, body) == (200, ACK_BODY)
    session = _session(store)
    assert session.skipped == {2}
    assert session.next_seq == 4
    assert 2 not in session.cached
    assert [processed.seq for processed in session.history] == [1, 3]


def test_late_arrival_of_a_skipped_seq_is_stale() -> None:
    async def scenario() -> tuple[int, dict[str, object], MemoryStore]:
        store = MemoryStore()
        await _start(store)
        await ingest(_encode(_login(3)), store=store)
        status, body = await ingest(_encode(_login(2)), store=store)
        return status, body, store

    status, body, store = asyncio.run(
        asyncio.wait_for(scenario(), timeout=HARD_TIMEOUT_SECONDS)
    )

    assert (status, body) == (409, {"error": "STALE_SEQ"})
    # The stale event never enters history (§7).
    assert [processed.seq for processed in _session(store).history] == [1, 3]
    assert _session(store).skipped == {2}


def test_timeout_path_completes_without_deadlock() -> None:
    async def scenario() -> tuple[list[tuple[int, dict[str, object]]], MemoryStore]:
        store = MemoryStore()
        await _start(store)
        # seq 5, 6 and 7 all wait on the same missing seqs 2-4 and must all answer
        # once the 100 ms gap expires, without holding a lock across the wait (§9).
        results = await asyncio.gather(
            ingest(_encode(_login(5)), store=store),
            ingest(_encode(_login(6)), store=store),
            ingest(_encode(_login(7)), store=store),
        )
        return list(results), store

    results, store = asyncio.run(asyncio.wait_for(scenario(), timeout=HARD_TIMEOUT_SECONDS))

    assert results == [(200, ACK_BODY)] * 3
    session = _session(store)
    assert session.skipped == {2, 3, 4}
    assert [processed.seq for processed in session.history] == [1, 5, 6, 7]


def test_concurrent_gap_fillers_do_not_double_process() -> None:
    async def scenario() -> tuple[list[tuple[int, dict[str, object]]], list[int]]:
        store = MemoryStore()
        await _start(store)
        results = await asyncio.gather(
            ingest(_encode(_login(2)), store=store),
            ingest(_encode(_login(3)), store=store),
            ingest(_encode(_login(4)), store=store),
        )
        history = [processed.seq for processed in _session(store).history]
        return list(results), history

    results, history = asyncio.run(asyncio.wait_for(scenario(), timeout=HARD_TIMEOUT_SECONDS))

    assert results == [(200, ACK_BODY)] * 3
    assert history == [1, 2, 3, 4]


# --------------------------------------------------------------------------- #
# Lenient mode (§7: offline replay only)
# --------------------------------------------------------------------------- #


def test_lenient_mode_never_skips_and_keeps_the_event_buffered() -> None:
    async def scenario() -> tuple[bool, MemoryStore]:
        store = MemoryStore()
        await _start(store)
        timed_out = False
        try:
            await asyncio.wait_for(
                ingest(_encode(_login(3)), store=store, gap_mode="lenient"), timeout=0.3
            )
        except TimeoutError:
            timed_out = True
        return timed_out, store

    timed_out, store = asyncio.run(
        asyncio.wait_for(scenario(), timeout=HARD_TIMEOUT_SECONDS)
    )

    assert timed_out, "lenient mode must wait for the gap instead of skipping it"
    session = _session(store)
    assert session.skipped == set()
    assert session.next_seq == 2
    assert sorted(session.buffered) == [3]


def test_lenient_mode_answers_after_the_gap_fills_and_replays_from_cache() -> None:
    async def scenario() -> tuple[
        tuple[int, dict[str, object]], tuple[int, dict[str, object]], MemoryStore
    ]:
        store = MemoryStore()
        await _start(store)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(
                ingest(_encode(_login(3)), store=store, gap_mode="lenient"), timeout=0.2
            )
        filler = await ingest(_encode(_login(2)), store=store, gap_mode="lenient")
        # seq 3 is now processed, so an identical replay is idempotent even though
        # nothing was ever skipped (§7).
        replay = await ingest(_encode(_login(3)), store=store, gap_mode="lenient")
        return filler, replay, store

    filler, replay, store = asyncio.run(
        asyncio.wait_for(scenario(), timeout=HARD_TIMEOUT_SECONDS)
    )

    assert filler == (200, ACK_BODY)
    assert replay == (200, ACK_BODY)
    assert [processed.seq for processed in _session(store).history] == [1, 2, 3]


# --------------------------------------------------------------------------- #
# Isolation (§7)
# --------------------------------------------------------------------------- #


def test_skip_state_is_scoped_to_one_session() -> None:
    async def scenario() -> tuple[MemoryStore, list[int], list[int]]:
        store = MemoryStore()
        await _start(store, "S-GAP-A")
        await _start(store, "S-GAP-B")
        await ingest(_encode(_login(3, "S-GAP-A")), store=store)
        await ingest(_encode(_login(2, "S-GAP-B")), store=store)
        return (
            store,
            [processed.seq for processed in _session(store, "S-GAP-A").history],
            [processed.seq for processed in _session(store, "S-GAP-B").history],
        )

    store, history_a, history_b = asyncio.run(
        asyncio.wait_for(scenario(), timeout=HARD_TIMEOUT_SECONDS)
    )

    assert history_a == [1, 3]
    assert history_b == [1, 2]
    assert _session(store, "S-GAP-A").skipped == {2}
    assert _session(store, "S-GAP-B").skipped == set()
