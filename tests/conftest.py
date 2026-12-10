"""Shared fixtures and builders for the edge-case test suite.

Every builder produces a *fully valid* wire payload so that only the targeted
behaviour can fire. ``replay`` drives the real ``app.engine.decide.ingest``
against a fresh ``MemoryStore``, so tests exercise the exact path the grader
hits — validation, the session machine, the pipeline and the facts engine.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from app.engine.decide import ingest
from app.models.state_types import SessionState
from app.state.store import MemoryStore

DHAKA = timezone(timedelta(hours=6))
BASE = datetime(2026, 12, 10, 22, 30, tzinfo=DHAKA)

CUSTOMER: dict[str, Any] = {
    "id": "C-1",
    "segment": "SALARIED",
    "age_band": "26-35",
    "avg_monthly_out": 30000,
    "home_geo": "Rajshahi",
    "account_age_days": 1460,
    "last_active_days": 1,
}

ACK_BODY: dict[str, Any] = {
    "decision": "ACK",
    "reason_codes": ["NONE"],
    "matched_rules": [],
    "actions": [],
}


def ts(seq: int, base: datetime | None = None) -> str:
    """A strictly increasing Dhaka timestamp for ``seq`` (CONTRACT §1 ordering)."""
    origin = base if base is not None else BASE
    return (origin + timedelta(minutes=seq)).isoformat()


def ts_at(minutes: int, base: datetime | None = None) -> str:
    origin = base if base is not None else BASE
    return (origin + timedelta(minutes=minutes)).isoformat()


def rules_config(
    rules: list[dict[str, Any]] | None = None,
    *,
    version: str = "R-1",
    decision: str = "APPROVE",
    reason: str = "NONE",
) -> dict[str, Any]:
    return {
        "version": version,
        "default": {"decision": decision, "reason": reason},
        "rules": rules if rules is not None else [],
    }


def session_start(
    session_id: str,
    *,
    gap_timeout_ms: int = 1500,
    hold_capacity_per_hour: int = 5,
    accounts: list[dict[str, Any]] | None = None,
    rules: dict[str, Any] | None = None,
    base: datetime | None = None,
) -> dict[str, Any]:
    origin = base if base is not None else BASE
    return {
        "session_id": session_id,
        "seq": 1,
        "type": "SESSION_START",
        "ts": origin.isoformat(),
        "received_at": origin.isoformat(),
        "config": {
            "night_start": origin.isoformat(),
            "night_end": (origin + timedelta(hours=6)).isoformat(),
            "hold_capacity_per_hour": hold_capacity_per_hour,
            "gap_timeout_ms": gap_timeout_ms,
            "accounts": accounts
            if accounts is not None
            else [{"account_id": "A-1", "customer_id": "C-1", "balance": 80_000}],
            "rules": rules if rules is not None else rules_config(),
        },
    }


def login(
    session_id: str,
    seq: int,
    *,
    success: bool = False,
    geo: str = "Dhaka",
    device_id: str = "D-1",
    customer: dict[str, Any] | None = None,
    base: datetime | None = None,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "LOGIN",
        "ts": ts(seq, base),
        "received_at": ts(seq, base),
        "customer": customer if customer is not None else dict(CUSTOMER),
        "device_id": device_id,
        "geo": geo,
        "success": success,
    }


def sim_swap(
    session_id: str,
    seq: int,
    *,
    customer: dict[str, Any] | None = None,
    base: datetime | None = None,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "SIM_SWAP",
        "ts": ts(seq, base),
        "received_at": ts(seq, base),
        "customer": customer if customer is not None else dict(CUSTOMER),
    }


def transfer(
    session_id: str,
    seq: int,
    *,
    amount: int = 1000,
    rail: str = "NPSB",
    account_id: str = "A-1",
    counterparty_id: str = "X-1",
    first_seen: Any = None,
    memo: str | None = None,
    geo: str = "Dhaka",
    customer: dict[str, Any] | None = None,
    base: datetime | None = None,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "TRANSFER",
        "ts": ts(seq, base),
        "received_at": ts(seq, base),
        "customer": customer if customer is not None else dict(CUSTOMER),
        "account_id": account_id,
        "amount": amount,
        "rail": rail,
        "device_id": "D-1",
        "geo": geo,
        "counterparty": {
            "account_id": counterparty_id,
            "bank": "Eastern Bank",
            "name": "Payee",
            "first_seen": first_seen,
        },
        "memo": memo,
    }


def cashout(
    session_id: str,
    seq: int,
    *,
    amount: int = 1000,
    account_id: str = "A-1",
    agent_id: str = "AG-1",
    geo: str = "Dhaka",
    customer: dict[str, Any] | None = None,
    base: datetime | None = None,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "MFS_CASHOUT",
        "ts": ts(seq, base),
        "received_at": ts(seq, base),
        "customer": customer if customer is not None else dict(CUSTOMER),
        "account_id": account_id,
        "amount": amount,
        "agent_id": agent_id,
        "geo": geo,
        "memo": None,
    }


def card(
    session_id: str,
    seq: int,
    *,
    amount: int = 1000,
    account_id: str = "A-1",
    card_id: str = "CARD-1",
    merchant_category: str = "GROCERY",
    entry_mode: str = "ONLINE",
    customer: dict[str, Any] | None = None,
    base: datetime | None = None,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "CARD_TXN",
        "ts": ts(seq, base),
        "received_at": ts(seq, base),
        "customer": customer if customer is not None else dict(CUSTOMER),
        "account_id": account_id,
        "amount": amount,
        "card_id": card_id,
        "merchant": {"id": "M-1", "category": merchant_category, "country": "BD"},
        "entry_mode": entry_mode,
    }


def bill(
    session_id: str,
    seq: int,
    *,
    amount: int = 1000,
    account_id: str = "A-1",
    biller_category: str = "ELECTRICITY",
    customer: dict[str, Any] | None = None,
    base: datetime | None = None,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "BILL_PAY",
        "ts": ts(seq, base),
        "received_at": ts(seq, base),
        "customer": customer if customer is not None else dict(CUSTOMER),
        "account_id": account_id,
        "amount": amount,
        "biller_category": biller_category,
    }


def salary(
    session_id: str,
    seq: int,
    *,
    amount: int = 5000,
    account_id: str = "A-1",
    customer: dict[str, Any] | None = None,
    base: datetime | None = None,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "SALARY_CREDIT",
        "ts": ts(seq, base),
        "received_at": ts(seq, base),
        "customer": customer if customer is not None else dict(CUSTOMER),
        "account_id": account_id,
        "amount": amount,
        "source": "EMPLOYER",
    }


def remittance(
    session_id: str,
    seq: int,
    *,
    amount: int = 5000,
    account_id: str = "A-1",
    customer: dict[str, Any] | None = None,
    base: datetime | None = None,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "REMITTANCE_IN",
        "ts": ts(seq, base),
        "received_at": ts(seq, base),
        "customer": customer if customer is not None else dict(CUSTOMER),
        "account_id": account_id,
        "amount": amount,
        "source_country": "UAE",
    }


def device_change(
    session_id: str,
    seq: int,
    *,
    old_device_id: str = "D-1",
    new_device_id: str = "D-2",
    customer: dict[str, Any] | None = None,
    base: datetime | None = None,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "DEVICE_CHANGE",
        "ts": ts(seq, base),
        "received_at": ts(seq, base),
        "customer": customer if customer is not None else dict(CUSTOMER),
        "old_device_id": old_device_id,
        "new_device_id": new_device_id,
    }


def password_reset(
    session_id: str,
    seq: int,
    *,
    method: str = "SMS_OTP",
    device_id: str = "D-1",
    customer: dict[str, Any] | None = None,
    base: datetime | None = None,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "PASSWORD_RESET",
        "ts": ts(seq, base),
        "received_at": ts(seq, base),
        "customer": customer if customer is not None else dict(CUSTOMER),
        "device_id": device_id,
        "method": method,
    }


def beneficiary_add(
    session_id: str,
    seq: int,
    *,
    beneficiary_id: str = "X-9",
    customer: dict[str, Any] | None = None,
    base: datetime | None = None,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "BENEFICIARY_ADD",
        "ts": ts(seq, base),
        "received_at": ts(seq, base),
        "customer": customer if customer is not None else dict(CUSTOMER),
        "beneficiary": {"account_id": beneficiary_id, "bank": "Eastern Bank", "name": "Payee"},
    }


def verdict(
    session_id: str, seq: int, ref_seq: int, value: str, *, base: datetime | None = None
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "ANALYST_VERDICT",
        "ts": ts(seq, base),
        "received_at": ts(seq, base),
        "ref_seq": ref_seq,
        "verdict": value,
    }


def rules_update(
    session_id: str, seq: int, rules: dict[str, Any], *, base: datetime | None = None
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "RULES_UPDATE",
        "ts": ts(seq, base),
        "received_at": ts(seq, base),
        "rules": rules,
    }


def session_end(session_id: str, seq: int, *, base: datetime | None = None) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "SESSION_END",
        "ts": ts(seq, base),
        "received_at": ts(seq, base),
    }


def encode(event: dict[str, Any]) -> bytes:
    return json.dumps(event).encode("utf-8")


def replay(
    events: list[dict[str, Any]],
    *,
    store: MemoryStore | None = None,
    gap_mode: Literal["skip", "lenient"] = "skip",
) -> tuple[list[tuple[int, dict[str, Any]]], MemoryStore]:
    """Feed events to ``ingest`` in order; return ``(results, store)``."""
    target = store if store is not None else MemoryStore()

    async def run() -> list[tuple[int, dict[str, Any]]]:
        results: list[tuple[int, dict[str, Any]]] = []
        for event in events:
            status, body = await ingest(encode(event), store=target, gap_mode=gap_mode)
            results.append((status, body))
        return results

    return asyncio.run(run()), target


def get_session(store: MemoryStore, session_id: str) -> SessionState:
    """Type-narrowed ``store.get`` for tests (raises if the night was never created)."""
    session = store.get(session_id)
    assert session is not None, f"session {session_id} was never created"
    return session
