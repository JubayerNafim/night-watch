"""Regression: a buffered RULES_UPDATE must take effect before higher-seq drains.

Scenario (skip gap mode): seq 4 arrives first and is buffered, seq 3
(RULES_UPDATE) arrives next and is buffered while seq 2 is missing, then seq 2
arrives and one drain pass processes 2 -> 3 -> 4. The TRANSFER at seq 4 must be
evaluated under the ruleset introduced by seq 3, not the previous one.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from app.engine.decide import ingest
from app.state.store import MemoryStore

CUSTOMER: dict[str, Any] = {
    "id": "C-1",
    "segment": "SALARIED",
    "age_band": "26-35",
    "avg_monthly_out": 30000,
    "home_geo": "Rajshahi",
    "account_age_days": 400,
    "last_active_days": 1,
}

BASE_RULES: dict[str, Any] = {
    "version": "R-1",
    "default": {"decision": "APPROVE", "reason": "NONE"},
    "rules": [],
}

NEW_RULES: dict[str, Any] = {
    "version": "R-2",
    "default": {"decision": "APPROVE", "reason": "NONE"},
    "rules": [
        {
            "id": "R-X",
            "priority": 10,
            "enabled": True,
            "text": (
                "If the amount is at least 1 Taka, decline it as mule activity, "
                "and don't check any further rules."
            ),
        }
    ],
}


def _envelope(seq: int, event_type: str, minute: int) -> dict[str, Any]:
    return {
        "session_id": "S-DRAIN",
        "seq": seq,
        "type": event_type,
        "ts": f"2026-12-10T22:{minute:02d}:00+06:00",
        "received_at": f"2026-12-10T22:{minute:02d}:01+06:00",
    }


def _session_start() -> dict[str, Any]:
    return {
        **_envelope(1, "SESSION_START", 30),
        "config": {
            "night_start": "2026-12-10T22:30:00+06:00",
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": 5,
            "gap_timeout_ms": 1500,
            "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 100000}],
            "rules": BASE_RULES,
        },
    }


def _login(seq: int, minute: int) -> dict[str, Any]:
    return {
        **_envelope(seq, "LOGIN", minute),
        "customer": CUSTOMER,
        "device_id": "D-1",
        "geo": "Dhaka",
        "success": True,
    }


def _rules_update(seq: int, minute: int) -> dict[str, Any]:
    return {**_envelope(seq, "RULES_UPDATE", minute), "rules": NEW_RULES}


def _transfer(seq: int, minute: int) -> dict[str, Any]:
    return {
        **_envelope(seq, "TRANSFER", minute),
        "customer": CUSTOMER,
        "account_id": "A-1",
        "amount": 100,
        "rail": "NPSB",
        "device_id": "D-1",
        "geo": "Dhaka",
        "counterparty": {
            "account_id": "X-9",
            "bank": "Eastern Bank",
            "name": "Rakib Traders",
            "first_seen": None,
        },
    }


def _body(event: dict[str, Any]) -> bytes:
    return json.dumps(event).encode("utf-8")


async def _scenario() -> None:
    store = MemoryStore()

    status, body = await ingest(_body(_session_start()), store, gap_mode="skip")
    assert (status, body) == (
        200,
        {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []},
    )

    t4 = asyncio.create_task(ingest(_body(_transfer(4, 33)), store, gap_mode="skip"))
    await asyncio.sleep(0.05)
    t3 = asyncio.create_task(ingest(_body(_rules_update(3, 32)), store, gap_mode="skip"))
    await asyncio.sleep(0.05)

    status2, body2 = await ingest(_body(_login(2, 31)), store, gap_mode="skip")
    assert status2 == 200

    status3, body3 = await asyncio.wait_for(t3, timeout=5.0)
    assert status3 == 200
    assert body3["decision"] == "ACK"

    status4, body4 = await asyncio.wait_for(t4, timeout=5.0)
    assert status4 == 200
    assert body4["decision"] == "DECLINE", body4
    assert body4["reason_codes"] == ["MULE_ACTIVITY"]
    assert body4["matched_rules"] == ["R-X"]

    status5, body5 = await ingest(_body(_transfer(5, 34)), store, gap_mode="skip")
    assert status5 == 200
    assert body5["decision"] == "DECLINE"
    assert body5["matched_rules"] == ["R-X"]


def test_buffered_rules_update_applies_before_drained_transfer() -> None:
    asyncio.run(_scenario())
