"""Concurrency burst tests (CONTRACT §9 locking, §11 burst gate).

Thirty ``POST /decide`` calls are fired at one account at the same time through
``httpx.ASGITransport`` — the real ASGI app, the real locks, no sockets and no
pytest-asyncio (``asyncio.run`` + ``asyncio.wait_for`` give the hard deadline, so
a lock-order deadlock fails the test instead of hanging the run).
"""

from __future__ import annotations

import asyncio
import json
import math
import time
import uuid
from collections.abc import Coroutine
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
import pytest

from app.main import app

BURST_SIZE = 30
ACCOUNT_ID = "A-BURST-1"
CUSTOMER_ID = "C-BURST-1"
COUNTERPARTY_ID = "X-BURST-1"
OPENING_BALANCE = 1_000_000
AMOUNT = 1000
PROBE_AMOUNT = 1
HARD_TIMEOUT_SECONDS = 60.0
P95_BUDGET_SECONDS = 8.0  # CONTRACT §0: every /decide answers within 8 s
DHAKA = timezone(timedelta(hours=6))
BASE_TS = datetime(2026, 12, 10, 22, 30, tzinfo=DHAKA)

CUSTOMER: dict[str, Any] = {
    "id": CUSTOMER_ID,
    "segment": "SALARIED",
    "age_band": "26-35",
    "avg_monthly_out": 30000,
    "home_geo": "Rajshahi",
    "account_age_days": 1460,
    "last_active_days": 1,
}

JSON_HEADERS = {"Content-Type": "application/json"}


def _client() -> httpx.AsyncClient:
    """Async client bound to the live app (500s surface as responses, not exceptions)."""
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    return httpx.AsyncClient(
        transport=transport,
        base_url="http://night-watch.test",
        timeout=HARD_TIMEOUT_SECONDS,
    )


def _fresh_session_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def _ts_for(seq: int) -> str:
    """Strictly increasing ``ts`` per ``seq`` (CONTRACT §1 pinned ordering rule)."""
    return (BASE_TS + timedelta(minutes=seq)).isoformat()


def _session_start(session_id: str, gap_timeout_ms: int) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": 1,
        "type": "SESSION_START",
        "ts": BASE_TS.isoformat(),
        "received_at": BASE_TS.isoformat(),
        "config": {
            "night_start": BASE_TS.isoformat(),
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": gap_timeout_ms,
            "accounts": [
                {"account_id": ACCOUNT_ID, "customer_id": CUSTOMER_ID, "balance": OPENING_BALANCE},
            ],
            "rules": {
                "version": "BURST-TEST",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [],
            },
        },
    }


def _transfer(session_id: str, seq: int, amount: int = AMOUNT) -> dict[str, Any]:
    ts = _ts_for(seq)
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "TRANSFER",
        "ts": ts,
        "received_at": ts,
        "customer": CUSTOMER,
        "account_id": ACCOUNT_ID,
        "amount": amount,
        "rail": "NPSB",
        "device_id": "D-BURST-1",
        "geo": "Dhaka",
        "counterparty": {
            "account_id": COUNTERPARTY_ID,
            "bank": "Eastern Bank",
            "name": "Burst Payee",
            "first_seen": None,
        },
        "memo": "burst",
    }


async def _post(client: httpx.AsyncClient, event: object) -> tuple[httpx.Response, float]:
    """POST one event and return the response plus its wall-clock latency."""
    started = time.perf_counter()
    response = await client.post("/decide", content=json.dumps(event), headers=JSON_HEADERS)
    return response, time.perf_counter() - started


async def _post_after(
    client: httpx.AsyncClient, event: object, delay: float
) -> tuple[httpx.Response, float]:
    """POST one event after ``delay`` seconds, to build a deliberate arrival gap."""
    if delay > 0:
        await asyncio.sleep(delay)
    return await _post(client, event)


def _p95(latencies: list[float]) -> float:
    """Nearest-rank 95th percentile of an ascending latency list."""
    index = max(0, math.ceil(0.95 * len(latencies)) - 1)
    return latencies[index]


async def _start_session(client: httpx.AsyncClient, session_id: str, gap_timeout_ms: int) -> None:
    response, _ = await _post(client, _session_start(session_id, gap_timeout_ms))
    assert response.status_code == 200, response.text
    assert response.json()["decision"] == "ACK"


def _assert_approved_burst(
    results: list[tuple[httpx.Response, float]],
    *,
    label: str,
) -> None:
    statuses = [response.status_code for response, _ in results]
    assert 500 not in statuses, f"{label}: server error under burst ({statuses})"
    assert statuses == [200] * BURST_SIZE, f"{label}: statuses {statuses}"
    decisions = [response.json()["decision"] for response, _ in results]
    assert decisions == ["APPROVE"] * BURST_SIZE, f"{label}: decisions {decisions}"
    latencies = sorted(latency for _, latency in results)
    assert _p95(latencies) < P95_BUDGET_SECONDS, f"{label}: p95 {_p95(latencies):.3f}s over budget"


async def _run_in_order_burst() -> None:
    """Thirty simultaneous in-order money-outs against one account."""
    session_id = _fresh_session_id("S-BURST")
    async with _client() as client:
        await _start_session(client, session_id, gap_timeout_ms=5000)

        results = await asyncio.gather(
            *(_post(client, _transfer(session_id, seq)) for seq in range(2, 2 + BURST_SIZE))
        )
        _assert_approved_burst(list(results), label="in-order burst")

        # Serial expectation: every APPROVE debits exactly its amount, so the
        # final available balance is opening − 30 × 1000 − probe (CONTRACT §8).
        probe, _ = await _post(
            client, _transfer(session_id, 2 + BURST_SIZE, amount=PROBE_AMOUNT)
        )
        assert probe.status_code == 200, probe.text
        body = probe.json()
        assert body["decision"] == "APPROVE"
        assert body["balance_after"] == OPENING_BALANCE - BURST_SIZE * AMOUNT - PROBE_AMOUNT


async def _run_out_of_order_burst() -> None:
    """Thirty simultaneous money-outs delivered newest-first across a short gap."""
    session_id = _fresh_session_id("S-BURST-OOO")
    gap_timeout_ms = 200  # short on purpose: the gap must fill, not expire
    async with _client() as client:
        await _start_session(client, session_id, gap_timeout_ms=gap_timeout_ms)

        seqs = list(range(2, 2 + BURST_SIZE))
        # Newest seq first and the missing seq 2 held back 20 ms, so every early
        # delivery really has to buffer and wait for the gap (CONTRACT §7).
        results = await asyncio.gather(
            *(
                _post_after(client, _transfer(session_id, seq), 0.02 if seq == 2 else 0.0)
                for seq in reversed(seqs)
            )
        )
        _assert_approved_burst(list(results), label="out-of-order burst")

        assert gap_timeout_ms < 250, "this scenario is meant to run with a short gap timeout"
        probe, _ = await _post(
            client, _transfer(session_id, 2 + BURST_SIZE, amount=PROBE_AMOUNT)
        )
        assert probe.status_code == 200, probe.text
        body = probe.json()
        assert body["decision"] == "APPROVE"
        assert body["balance_after"] == OPENING_BALANCE - BURST_SIZE * AMOUNT - PROBE_AMOUNT


def _run_with_deadline(scenario: Coroutine[Any, Any, None]) -> None:
    """Run ``scenario`` under a hard timeout so a deadlock fails fast."""
    try:
        asyncio.run(asyncio.wait_for(scenario, timeout=HARD_TIMEOUT_SECONDS))
    except TimeoutError:
        pytest.fail(f"burst deadlocked: no completion within {HARD_TIMEOUT_SECONDS:.0f}s")


def test_burst_of_30_concurrent_decisions() -> None:
    _run_with_deadline(_run_in_order_burst())


def test_burst_with_out_of_order_gap() -> None:
    _run_with_deadline(_run_out_of_order_burst())
