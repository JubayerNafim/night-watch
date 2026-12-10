"""Session machine unit tests — CONTRACT §7 (ordering, gaps, idempotency), §1.

Everything here drives ``app.engine.session.submit`` against a real
``MemoryStore``; the pipeline is replaced by a recording fake, so the tests pin
exactly the sequencing behaviour and nothing else.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from typing import Any

from app.engine.session import GapMode, canonical_payload, remember_error, submit
from app.models.decision import Decision
from app.models.envelope import BaseEvent
from app.models.events import (
    AccountConfig,
    Counterparty,
    Customer,
    DefaultOutcome,
    LoginEvent,
    RulesConfig,
    SessionConfig,
    TransferEvent,
)
from app.models.rules_ast import RuleSet, ThenClause
from app.models.state_types import SessionState
from app.state.store import MemoryStore

DHAKA = timezone(timedelta(hours=6))
BASE = datetime(2026, 12, 10, 22, 30, tzinfo=DHAKA)
SESSION_ID = "S-SESSION-MACHINE"

ACK_BODY: dict[str, object] = {
    "decision": "ACK",
    "reason_codes": ["NONE"],
    "matched_rules": [],
    "actions": [],
}

CUSTOMER = Customer(
    id="C-1",
    segment="SALARIED",
    age_band="26-35",
    avg_monthly_out=30000,
    home_geo="Rajshahi",
    account_age_days=1460,
    last_active_days=1,
)


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #


def _config(gap_timeout_ms: int = 1500) -> SessionConfig:
    return SessionConfig(
        night_start=BASE,
        night_end=BASE + timedelta(hours=6),
        hold_capacity_per_hour=5,
        gap_timeout_ms=gap_timeout_ms,
        accounts=[
            AccountConfig(account_id="A-1", customer_id="C-1", balance=100_000),
            AccountConfig(account_id="A-2", customer_id="C-2", balance=5_000),
        ],
        rules=RulesConfig(
            version="T-1",
            default=DefaultOutcome(decision="APPROVE", reason="NONE"),
            rules=[],
        ),
    )


def _ruleset() -> RuleSet:
    return RuleSet(version="T-1", default=ThenClause(decision="APPROVE", reason="NONE"), rules=())


def _session(store: MemoryStore, gap_timeout_ms: int = 1500) -> SessionState:
    return store.build_session(SESSION_ID, _config(gap_timeout_ms), _ruleset())


def _at(minutes: int) -> datetime:
    return BASE + timedelta(minutes=minutes)


def _login(seq: int, minutes: int) -> LoginEvent:
    return _login_at(seq, _at(minutes))


def _login_at(seq: int, ts: datetime) -> LoginEvent:
    return LoginEvent(
        session_id=SESSION_ID,
        seq=seq,
        type="LOGIN",
        ts=ts,
        received_at=ts,
        customer=CUSTOMER,
        device_id="D-1",
        geo="Dhaka",
        success=False,
    )


def _transfer(seq: int, minutes: int) -> TransferEvent:
    ts = _at(minutes)
    return TransferEvent(
        session_id=SESSION_ID,
        seq=seq,
        type="TRANSFER",
        ts=ts,
        received_at=ts,
        customer=CUSTOMER,
        account_id="A-1",
        amount=1000,
        rail="INTERNAL",
        device_id="D-1",
        geo="Dhaka",
        counterparty=Counterparty(
            account_id="A-2", bank="Eastern Bank", name="Payee", first_seen=None
        ),
        memo=None,
    )


def _raw(seq: int) -> dict[str, Any]:
    return {
        "session_id": SESSION_ID,
        "seq": seq,
        "type": "LOGIN",
        "ts": _at(seq).isoformat(),
        "received_at": _at(seq).isoformat(),
        "device_id": "D-1",
        "geo": "Dhaka",
        "success": False,
    }


class _Recorder:
    """Recording stand-in for ``pipeline.process_event``."""

    def __init__(self) -> None:
        self.seqs: list[int] = []

    def __call__(self, event: BaseEvent, session: SessionState) -> Decision:
        self.seqs.append(event.seq)
        return Decision(decision="ACK", reason_codes=["NONE"], matched_rules=[], actions=[])


class _LockWatchingStore(MemoryStore):
    """Store that records the account locks the session machine takes (§9)."""

    def __init__(self) -> None:
        super().__init__()
        self.account_lock_keys: list[tuple[str, str]] = []

    def account_lock(self, session_id: str, account_id: str) -> asyncio.Lock:
        self.account_lock_keys.append((session_id, account_id))
        return super().account_lock(session_id, account_id)


# --------------------------------------------------------------------------- #
# Canonical payloads (§7 idempotency)
# --------------------------------------------------------------------------- #


def test_canonical_payload_is_type_strict() -> None:
    assert canonical_payload({"a": 1}) != canonical_payload({"a": True})
    assert canonical_payload({"a": 1}) != canonical_payload({"a": 1.0})
    assert canonical_payload({"a": True}) != canonical_payload({"a": 1.0})
    assert canonical_payload({"a": 0}) != canonical_payload({"a": False})


def test_canonical_payload_ignores_key_order_and_whitespace() -> None:
    assert canonical_payload({"a": 1, "b": [1, 2]}) == canonical_payload({"b": [1, 2], "a": 1})
    assert canonical_payload({"a": {"y": 1, "x": 2}}) == canonical_payload({"a": {"x": 2, "y": 1}})


def test_canonical_payload_preserves_json_scalars_and_unicode() -> None:
    assert canonical_payload({"memo": "invest bonus"}) == '{"memo":"invest bonus"}'
    assert canonical_payload({"memo": "bónus"}) == '{"memo":"bónus"}'
    assert canonical_payload({"ok": None, "n": -3, "f": 1.5}) == '{"f":1.5,"n":-3,"ok":null}'
    assert canonical_payload({"t": (1, 2)}) == canonical_payload({"t": [1, 2]})


def test_canonical_payload_is_valid_json() -> None:
    raw = _raw(1)
    expected = {k: v for k, v in raw.items() if k != "received_at"}
    assert json.loads(canonical_payload(raw)) == expected


def test_canonical_payload_ignores_received_at_for_duplicates() -> None:
    # §7 clarification: a duplicate may differ only in ``received_at``.
    base = _raw(1)
    changed = {**base, "received_at": "2026-12-11T01:00:00+06:00"}
    assert canonical_payload(base) == canonical_payload(changed)


# --------------------------------------------------------------------------- #
# In-order processing (§7)
# --------------------------------------------------------------------------- #


def test_in_order_events_process_and_cache_in_sequence() -> None:
    async def scenario() -> tuple[SessionState, _Recorder]:
        store = MemoryStore()
        session = _session(store)
        recorder = _Recorder()
        for seq in (1, 2, 3):
            status, body = await submit(_login(seq, seq), _raw(seq), session, store, recorder)
            assert (status, body) == (200, ACK_BODY)
        return session, recorder

    session, recorder = asyncio.run(scenario())

    assert recorder.seqs == [1, 2, 3]
    assert session.next_seq == 4
    assert sorted(session.cached) == [1, 2, 3]
    assert session.buffered == {}


def test_duplicate_seq_returns_the_cached_body() -> None:
    async def scenario() -> list[tuple[int, dict[str, object]]]:
        store = MemoryStore()
        session = _session(store)
        recorder = _Recorder()
        raw = _raw(1)
        first = await submit(_login(1, 1), raw, session, store, recorder)
        # Same payload, keys reordered: still the identical request (§7).
        reordered = dict(reversed(list(raw.items())))
        second = await submit(_login(1, 1), reordered, session, store, recorder)
        return [first, second]

    results = asyncio.run(scenario())

    assert results[0] == (200, ACK_BODY)
    assert results[1] == (200, ACK_BODY)


def test_duplicate_seq_with_different_payload_is_payload_mismatch() -> None:
    async def scenario() -> list[tuple[int, dict[str, object]]]:
        store = MemoryStore()
        session = _session(store)
        recorder = _Recorder()
        raw = _raw(1)
        first = await submit(_login(1, 1), raw, session, store, recorder)
        altered = {**raw, "geo": "Khulna"}
        second = await submit(_login(1, 1), altered, session, store, recorder)
        # The mismatch did not disturb the recorded payload: a true replay still wins.
        replay = await submit(_login(1, 1), raw, session, store, recorder)
        return [first, second, replay]

    first, altered, replay = asyncio.run(scenario())

    assert first == (200, ACK_BODY)
    assert altered == (409, {"error": "PAYLOAD_MISMATCH"})
    assert replay == (200, ACK_BODY)


def test_duplicate_with_boolean_where_int_was_recorded_is_mismatch() -> None:
    async def scenario() -> tuple[int, dict[str, object]]:
        store = MemoryStore()
        session = _session(store)
        recorder = _Recorder()
        raw = {**_raw(1), "amount": 1}
        await submit(_login(1, 1), raw, session, store, recorder)
        return await submit(_login(1, 1), {**raw, "amount": True}, session, store, recorder)

    assert asyncio.run(scenario()) == (409, {"error": "PAYLOAD_MISMATCH"})


def test_duplicate_after_rules_update_still_returns_cached_body() -> None:
    async def scenario() -> tuple[int, dict[str, object]]:
        store = MemoryStore()
        session = _session(store)
        recorder = _Recorder()
        raw = _raw(1)
        await submit(_login(1, 1), raw, session, store, recorder)
        session.ruleset = RuleSet(
            version="T-2", default=ThenClause(decision="DECLINE", reason="MULE_ACTIVITY")
        )
        return await submit(_login(1, 1), raw, session, store, recorder)

    assert asyncio.run(scenario()) == (200, ACK_BODY)


def test_closed_session_rejects_every_event_with_stale_seq() -> None:
    async def scenario() -> list[tuple[int, dict[str, object]]]:
        store = MemoryStore()
        session = _session(store)
        recorder = _Recorder()
        raw = _raw(1)
        await submit(_login(1, 1), raw, session, store, recorder)
        session.closed = True
        fresh = await submit(_login(2, 2), _raw(2), session, store, recorder)
        duplicate = await submit(_login(1, 1), raw, session, store, recorder)
        return [fresh, duplicate]

    fresh, duplicate = asyncio.run(scenario())

    assert fresh == (409, {"error": "STALE_SEQ"})
    # §7: "any later event for that session" once SESSION_END closed it.
    assert duplicate == (409, {"error": "STALE_SEQ"})


# --------------------------------------------------------------------------- #
# Out-of-order buffering (§7)
# --------------------------------------------------------------------------- #


def test_out_of_order_event_waits_for_the_gap_and_drains_in_order() -> None:
    async def scenario() -> tuple[SessionState, _Recorder, list[Any]]:
        store = MemoryStore()
        session = _session(store)
        recorder = _Recorder()
        await submit(_login(1, 1), _raw(1), session, store, recorder)

        waiting = asyncio.ensure_future(submit(_login(3, 3), _raw(3), session, store, recorder))
        await asyncio.sleep(0.02)
        buffered_before_fill = sorted(session.buffered)
        filler = await submit(_login(2, 2), _raw(2), session, store, recorder)
        out_of_order = await waiting
        return session, recorder, [buffered_before_fill, filler, out_of_order]

    session, recorder, results = asyncio.run(scenario())

    assert results == [
        [3],
        (200, ACK_BODY),
        (200, ACK_BODY),
    ]
    # The filler processes buffered events in seq order (§7).
    assert recorder.seqs == [1, 2, 3]
    assert session.next_seq == 4
    assert session.buffered == {}


def test_skip_mode_marks_missing_seqs_skipped_after_the_timeout() -> None:
    async def scenario() -> tuple[SessionState, tuple[int, dict[str, object]]]:
        store = MemoryStore()
        session = _session(store, gap_timeout_ms=20)
        recorder = _Recorder()
        await submit(_login(1, 1), _raw(1), session, store, recorder)
        # seq 3 arrives while seq 2 is missing: the 20 ms gap expires and seq 2 is
        # skipped so the request can be answered (§7).
        return session, await submit(_login(3, 3), _raw(3), session, store, recorder)

    session, out_of_order = asyncio.run(scenario())

    assert out_of_order == (200, ACK_BODY)
    assert session.skipped == {2}
    assert session.next_seq == 4
    assert 2 not in session.cached


def test_late_arrival_of_a_skipped_seq_is_stale() -> None:
    async def scenario() -> tuple[int, dict[str, object]]:
        store = MemoryStore()
        session = _session(store, gap_timeout_ms=20)
        recorder = _Recorder()
        await submit(_login(1, 1), _raw(1), session, store, recorder)
        await submit(_login(3, 3), _raw(3), session, store, recorder)
        return await submit(_login(2, 2), _raw(2), session, store, recorder)

    assert asyncio.run(scenario()) == (409, {"error": "STALE_SEQ"})


def test_skip_timeout_path_completes_without_deadlock() -> None:
    async def scenario() -> tuple[int, dict[str, object]]:
        store = MemoryStore()
        session = _session(store, gap_timeout_ms=50)
        recorder = _Recorder()
        await submit(_login(1, 1), _raw(1), session, store, recorder)
        # seq 4 never gets its predecessors: the skip path must still answer.
        return await submit(_login(4, 4), _raw(4), session, store, recorder)

    status, body = asyncio.run(asyncio.wait_for(scenario(), timeout=5))

    assert (status, body) == (200, ACK_BODY)


def test_lenient_mode_never_skips_a_gap() -> None:
    async def scenario() -> tuple[bool, SessionState]:
        store = MemoryStore()
        session = _session(store, gap_timeout_ms=20)
        recorder = _Recorder()
        await submit(_login(1, 1), _raw(1), session, store, recorder)
        timed_out = False
        try:
            await asyncio.wait_for(
                submit(_login(3, 3), _raw(3), session, store, recorder, gap_mode="lenient"),
                timeout=0.3,
            )
        except TimeoutError:
            timed_out = True
        return timed_out, session

    timed_out, session = asyncio.run(scenario())

    assert timed_out, "lenient mode must keep waiting instead of skipping (§7)"
    assert session.skipped == set()
    assert session.next_seq == 2


def test_lenient_mode_answers_once_the_gap_fills() -> None:
    async def scenario() -> tuple[int, dict[str, object]]:
        store = MemoryStore()
        session = _session(store, gap_timeout_ms=20)
        recorder = _Recorder()
        await submit(_login(1, 1), _raw(1), session, store, recorder)

        waiting = asyncio.ensure_future(
            submit(_login(3, 3), _raw(3), session, store, recorder, gap_mode="lenient")
        )
        await asyncio.sleep(0.05)
        await submit(_login(2, 2), _raw(2), session, store, recorder)
        return await waiting

    assert asyncio.run(scenario()) == (200, ACK_BODY)


# --------------------------------------------------------------------------- #
# ts ordering (§1)
# --------------------------------------------------------------------------- #


def test_equal_ts_for_a_higher_seq_is_invalid_field() -> None:
    async def scenario() -> tuple[int, dict[str, object]]:
        store = MemoryStore()
        session = _session(store)
        recorder = _Recorder()
        await submit(_login(1, 1), _raw(1), session, store, recorder)
        return await submit(_login_at(2, _at(1)), _raw(2), session, store, recorder)

    assert asyncio.run(scenario()) == (400, {"error": "INVALID_FIELD"})


def test_decreasing_ts_for_a_higher_seq_is_invalid_field() -> None:
    async def scenario() -> tuple[int, dict[str, object]]:
        store = MemoryStore()
        session = _session(store)
        recorder = _Recorder()
        await submit(_login(1, 5), _raw(1), session, store, recorder)
        return await submit(_login_at(2, _at(4)), _raw(2), session, store, recorder)

    assert asyncio.run(scenario()) == (400, {"error": "INVALID_FIELD"})


def test_ts_must_precede_the_smallest_buffered_higher_seq() -> None:
    async def scenario() -> tuple[int, dict[str, object]]:
        store = MemoryStore()
        session = _session(store, gap_timeout_ms=20)
        recorder = _Recorder()
        await submit(_login(1, 1), _raw(1), session, store, recorder)
        waiting = asyncio.ensure_future(submit(_login(4, 4), _raw(4), session, store, recorder))
        await asyncio.sleep(0.01)
        # seq 3 carries a ts later than buffered seq 4 (§1 pinned comparison).
        invalid = await submit(_login_at(3, _at(6)), _raw(3), session, store, recorder)
        await waiting
        return invalid

    assert asyncio.run(scenario()) == (400, {"error": "INVALID_FIELD"})


def test_ts_ordering_is_checked_after_duplicate_detection() -> None:
    async def scenario() -> tuple[int, dict[str, object]]:
        store = MemoryStore()
        session = _session(store)
        recorder = _Recorder()
        raw = _raw(1)
        await submit(_login(1, 1), raw, session, store, recorder)
        return await submit(_login(1, 1), raw, session, store, recorder)

    # Equal ts, but the seq is already processed: a replay, not an ordering error.
    assert asyncio.run(scenario()) == (200, ACK_BODY)


# --------------------------------------------------------------------------- #
# Consumed error responses (§1 COMPILATION_FAILED, §7)
# --------------------------------------------------------------------------- #


def test_remembered_error_is_replayed_but_only_for_the_same_payload() -> None:
    async def scenario() -> list[tuple[int, dict[str, object]]]:
        store = MemoryStore()
        session = _session(store)
        recorder = _Recorder()
        raw = _raw(1)
        await submit(_login(1, 1), raw, session, store, recorder)
        remember_error(session, 1, 422, {"error": "COMPILATION_FAILED"})
        replayed = await submit(_login(1, 1), raw, session, store, recorder)
        mismatched = await submit(_login(1, 1), {**raw, "geo": "Khulna"}, session, store, recorder)
        return [replayed, mismatched]

    replayed, mismatched = asyncio.run(scenario())

    assert replayed == (422, {"error": "COMPILATION_FAILED"})
    assert mismatched == (409, {"error": "PAYLOAD_MISMATCH"})


# --------------------------------------------------------------------------- #
# Locks (§9)
# --------------------------------------------------------------------------- #


def test_account_locks_of_an_internal_transfer_are_taken_under_the_session_lock() -> None:
    async def scenario() -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
        store = _LockWatchingStore()
        session = _session(store)
        recorder = _Recorder()
        await submit(_transfer(1, 1), _raw(1), session, store, recorder)
        return store.account_lock_keys, sorted(store.account_locks)

    taken, created = asyncio.run(scenario())

    assert taken == [(SESSION_ID, "A-1"), (SESSION_ID, "A-2")]
    assert created == [(SESSION_ID, "A-1"), (SESSION_ID, "A-2")]


def test_no_account_lock_is_taken_for_a_non_money_event() -> None:
    async def scenario() -> list[tuple[str, str]]:
        store = _LockWatchingStore()
        session = _session(store)
        recorder = _Recorder()
        await submit(_login(1, 1), _raw(1), session, store, recorder)
        return store.account_lock_keys

    assert asyncio.run(scenario()) == []


# --------------------------------------------------------------------------- #
# GapMode literal
# --------------------------------------------------------------------------- #


def test_gap_mode_literal_values() -> None:
    modes: list[GapMode] = ["skip", "lenient"]
    assert modes == ["skip", "lenient"]
