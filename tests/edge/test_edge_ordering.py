"""Edge-case ordering, idempotency and gap tests (CONTRACT §7)."""

from __future__ import annotations

import asyncio

from app.engine.decide import ingest
from app.state.store import MemoryStore
from tests.conftest import (
    encode,
    get_session,
    login,
    replay,
    salary,
    session_end,
    session_start,
)

SID = "S-EDGE-ORDER"


# --------------------------------------------------------------------------- #
# Idempotency (§7)
# --------------------------------------------------------------------------- #


def test_duplicate_money_event_is_idempotent_and_does_not_double_debit() -> None:
    cred = salary(SID, 2, amount=5000)
    (results, store) = replay([session_start(SID), cred, cred])
    assert results[1][0] == 200
    assert results[2][0] == 200
    assert results[2] == results[1]  # exact replay of the first body
    assert get_session(store, SID).accounts["A-1"].balance == 85_000


def test_duplicate_with_key_reordering_is_idempotent() -> None:
    ev = login(SID, 2)
    (results, store) = replay([session_start(SID), ev])
    # Reorder the JSON keys: still the identical canonical payload.
    reordered = {k: ev[k] for k in reversed(list(ev.keys()))}
    status, body = asyncio.run(ingest(encode(reordered), store=store))
    assert (status, body) == results[1]


def test_duplicate_with_changed_payload_is_payload_mismatch() -> None:
    ev = login(SID, 2, geo="Dhaka")
    (results, store) = replay([session_start(SID), ev])
    altered = {**ev, "geo": "Khulna"}
    status, body = asyncio.run(ingest(encode(altered), store=store))
    assert (status, body) == (409, {"error": "PAYLOAD_MISMATCH"})


def test_payload_mismatch_preserves_original_state() -> None:
    cred = salary(SID, 2, amount=5000)
    (results, store) = replay([session_start(SID), cred])
    altered = {**cred, "amount": 9999}
    status, _ = asyncio.run(ingest(encode(altered), store=store))
    assert status == 409
    # Original 5000 credit stands; the 9999 was rejected.
    assert get_session(store, SID).accounts["A-1"].balance == 85_000


def test_boolean_vs_int_in_duplicate_payload_is_mismatch() -> None:
    # LOGIN ignores unknown extra fields, so `amount` is not validated — it lives
    # only in the canonical payload. `1` vs `true` are distinct JSON types (§7).
    ev = login(SID, 2)
    ev["amount"] = 1
    (results, store) = replay([session_start(SID), ev])
    altered = {**ev, "amount": True}
    status, _ = asyncio.run(ingest(encode(altered), store=store))
    assert status == 409


# --------------------------------------------------------------------------- #
# Gap / out-of-order (§7)
# --------------------------------------------------------------------------- #


def test_out_of_order_event_buffers_and_drains_in_seq_order() -> None:
    async def scenario() -> None:
        store = MemoryStore()
        await ingest(encode(session_start(SID, gap_timeout_ms=2000)), store=store)
        # Deliver seq 3 first (it must buffer and wait), then seq 2 fills the gap.
        waiting = asyncio.ensure_future(ingest(encode(login(SID, 3)), store=store))
        await asyncio.sleep(0.02)
        assert sorted(get_session(store, SID).buffered) == [3]
        filler_status, _ = await ingest(encode(login(SID, 2)), store=store)
        ooo_status, _ = await waiting
        assert filler_status == 200
        assert ooo_status == 200
        assert [p.seq for p in get_session(store, SID).history] == [1, 2, 3]

    asyncio.run(asyncio.wait_for(scenario(), timeout=10))


def test_expired_gap_skips_missing_seq_and_late_is_stale() -> None:
    (results, store) = replay(
        [session_start(SID, gap_timeout_ms=60), login(SID, 3)],
    )
    assert results[1][0] == 200
    assert get_session(store, SID).skipped == {2}

    (late_results, _) = replay([], store=store)
    status, body = asyncio.run(ingest(encode(login(SID, 2)), store=store))
    assert (status, body) == (409, {"error": "STALE_SEQ"})


def test_closed_session_rejects_all_later_events() -> None:
    (results, store) = replay([session_start(SID), session_end(SID, 2)])
    assert results[1][0] == 200
    status, body = asyncio.run(ingest(encode(login(SID, 3)), store=store))
    assert (status, body) == (409, {"error": "STALE_SEQ"})


def test_ts_decreasing_for_higher_seq_is_invalid_field() -> None:
    ev = login(SID, 2)
    ev["ts"] = "2026-12-10T22:00:00+06:00"  # before SESSION_START ts
    (results, _) = replay([session_start(SID), ev])
    assert results[1] == (400, {"error": "INVALID_FIELD"})


def test_ts_equal_for_higher_seq_is_invalid_field() -> None:
    ev = login(SID, 2)
    ev["ts"] = "2026-12-10T22:30:00+06:00"  # equal to SESSION_START ts
    (results, _) = replay([session_start(SID), ev])
    assert results[1] == (400, {"error": "INVALID_FIELD"})


def test_session_isolation_between_two_nights() -> None:
    (results, store) = replay(
        [
            session_start("S-A"),
            session_start("S-B"),
            salary("S-A", 2, amount=1000),
            salary("S-B", 2, amount=9000),
        ]
    )
    assert results[2][0] == 200
    assert results[3][0] == 200
    assert get_session(store, "S-A").accounts["A-1"].balance == 81_000
    assert get_session(store, "S-B").accounts["A-1"].balance == 89_000


# --------------------------------------------------------------------------- #
# Concurrency burst on one account (§9)
# --------------------------------------------------------------------------- #


def test_30_concurrent_salary_credits_settle_serially() -> None:
    async def scenario() -> None:
        store = MemoryStore()
        await ingest(encode(session_start(SID, gap_timeout_ms=5000)), store=store)
        results = await asyncio.gather(
            *(ingest(encode(salary(SID, seq, amount=1)), store=store) for seq in range(2, 32))
        )
        assert all(status == 200 for status, _ in results)
        assert get_session(store, SID).accounts["A-1"].balance == 80_000 + 30

    asyncio.run(asyncio.wait_for(scenario(), timeout=30))
