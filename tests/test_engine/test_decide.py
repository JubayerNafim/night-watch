"""Orchestration tests for ``app.engine.decide.ingest`` — CONTRACT §1, §7.

These drive the real validation, the real rule compiler and the real session
machine, and pin the orchestration layer: session creation, ruleset replacement,
compilation failures (``422`` consumed under their ``seq``), ``UNKNOWN_ACCOUNT``
scope, ``ANALYST_VERDICT`` references, ordering and the closed night.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from typing import Any

from app.engine.decide import ingest
from app.state.store import MemoryStore

DHAKA = timezone(timedelta(hours=6))
BASE = datetime(2026, 12, 10, 22, 30, tzinfo=DHAKA)

ACCOUNT_ID = "A-ORCH-1"
OTHER_ACCOUNT_ID = "A-ORCH-2"
CUSTOMER_ID = "C-ORCH-1"
COUNTERPARTY_ID = "X-ORCH-1"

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

#: A rule sentence the compiler accepts: HOLD as account takeover (§4.4/§4.5).
HOLD_RULE_TEXT = (
    "If the customer has failed to log in 2 or more times in the 45 minutes before this event, "
    "hold it for the analysts as an account takeover, and keep checking the rest."
)

#: A decline rule driven by ``event.amount`` (§4.4 "the amount is at least N taka").
AMOUNT_RULE_TEXT = "If the amount is at least 50000 taka, decline it as mule activity."


# --------------------------------------------------------------------------- #
# Event builders
# --------------------------------------------------------------------------- #


def _ts(seq: int) -> str:
    return (BASE + timedelta(minutes=seq)).isoformat()


def _rules(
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


def _session_start(
    session_id: str,
    *,
    gap_timeout_ms: int = 1500,
    rules: dict[str, Any] | None = None,
    accounts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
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
            "gap_timeout_ms": gap_timeout_ms,
            "accounts": accounts
            if accounts is not None
            else [
                {"account_id": ACCOUNT_ID, "customer_id": CUSTOMER_ID, "balance": 80000},
                {"account_id": OTHER_ACCOUNT_ID, "customer_id": "C-ORCH-2", "balance": 5000},
            ],
            "rules": rules if rules is not None else _rules(),
        },
    }


def _rules_update(session_id: str, seq: int, rules: dict[str, Any]) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "RULES_UPDATE",
        "ts": _ts(seq),
        "received_at": _ts(seq),
        "rules": rules,
    }


def _login(session_id: str, seq: int, *, success: bool = False) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "LOGIN",
        "ts": _ts(seq),
        "received_at": _ts(seq),
        "customer": CUSTOMER,
        "device_id": "D-ORCH-1",
        "geo": "Dhaka",
        "success": success,
    }


def _transfer(
    session_id: str,
    seq: int,
    *,
    amount: int = 1000,
    rail: str = "NPSB",
    account_id: str = ACCOUNT_ID,
    counterparty_id: str = COUNTERPARTY_ID,
) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "TRANSFER",
        "ts": _ts(seq),
        "received_at": _ts(seq),
        "customer": CUSTOMER,
        "account_id": account_id,
        "amount": amount,
        "rail": rail,
        "device_id": "D-ORCH-1",
        "geo": "Dhaka",
        "counterparty": {
            "account_id": counterparty_id,
            "bank": "Eastern Bank",
            "name": "Orch Payee",
            "first_seen": None,
        },
        "memo": "invest bonus",
    }


def _session_end(session_id: str, seq: int) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "SESSION_END",
        "ts": _ts(seq),
        "received_at": _ts(seq),
    }


def _verdict(session_id: str, seq: int, ref_seq: int, verdict: str) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "seq": seq,
        "type": "ANALYST_VERDICT",
        "ts": _ts(seq),
        "received_at": _ts(seq),
        "ref_seq": ref_seq,
        "verdict": verdict,
    }


def _encode(event: dict[str, Any]) -> bytes:
    return json.dumps(event).encode("utf-8")


def _run(event: dict[str, Any], store: MemoryStore) -> tuple[int, dict[str, object]]:
    return asyncio.run(ingest(_encode(event), store=store))


def _start(
    store: MemoryStore,
    session_id: str,
    *,
    gap_timeout_ms: int = 1500,
    rules: dict[str, Any] | None = None,
) -> None:
    status, body = _run(
        _session_start(session_id, gap_timeout_ms=gap_timeout_ms, rules=rules), store
    )
    assert (status, body) == (200, ACK_BODY)


# --------------------------------------------------------------------------- #
# Validation precedence (§1)
# --------------------------------------------------------------------------- #


def test_malformed_json_is_rejected_first() -> None:
    store = MemoryStore()

    for raw in (b"{", b"[]", b'"event"', b"null", b"\xff"):
        assert asyncio.run(ingest(raw, store=store)) == (
            400,
            {"error": "MALFORMED_JSON"},
        )


def test_unknown_type_is_rejected() -> None:
    store = MemoryStore()
    event = {**_login("S-ORCH-TYPE", 1), "type": "REFUND_ISSUED"}

    assert _run(event, store) == (400, {"error": "UNKNOWN_TYPE"})


def test_unknown_session_is_rejected_for_non_session_start_events() -> None:
    store = MemoryStore()

    assert _run(_login("S-ORCH-NONE", 1), store) == (400, {"error": "UNKNOWN_SESSION"})


def test_unknown_account_is_rejected_for_a_money_event() -> None:
    store = MemoryStore()
    _start(store, "S-ORCH-ACCOUNT")

    assert _run(_transfer("S-ORCH-ACCOUNT", 2, account_id="A-NOT-CONFIGURED"), store) == (
        400,
        {"error": "UNKNOWN_ACCOUNT"},
    )


def test_unknown_account_is_rejected_for_an_internal_counterparty() -> None:
    store = MemoryStore()
    _start(store, "S-ORCH-INTERNAL")

    event = _transfer("S-ORCH-INTERNAL", 2, rail="INTERNAL", counterparty_id="A-UNKNOWN")
    assert _run(event, store) == (400, {"error": "UNKNOWN_ACCOUNT"})

    # A configured counterparty passes the check (§1).
    allowed = _transfer("S-ORCH-INTERNAL", 2, rail="INTERNAL", counterparty_id=OTHER_ACCOUNT_ID)
    status, body = _run(allowed, store)
    assert status == 200
    assert body["decision"] == "APPROVE"


def test_analyst_verdict_with_an_unknown_ref_seq_is_invalid_field() -> None:
    store = MemoryStore()
    _start(store, "S-ORCH-VERDICT")

    assert _run(_verdict("S-ORCH-VERDICT", 2, 9, "LEGIT"), store) == (
        400,
        {"error": "INVALID_FIELD"},
    )


def test_analyst_verdict_referencing_a_processed_event_acks() -> None:
    store = MemoryStore()
    _start(store, "S-ORCH-VERDICT-OK")
    assert _run(_login("S-ORCH-VERDICT-OK", 2), store) == (200, ACK_BODY)

    assert _run(_verdict("S-ORCH-VERDICT-OK", 3, 2, "FRAUD"), store) == (200, ACK_BODY)


def test_decreasing_ts_is_invalid_field() -> None:
    store = MemoryStore()
    _start(store, "S-ORCH-TS")
    assert _run(_login("S-ORCH-TS", 2), store) == (200, ACK_BODY)

    stale_ts = {**_login("S-ORCH-TS", 3), "ts": BASE.isoformat(), "received_at": _ts(3)}
    assert _run(stale_ts, store) == (400, {"error": "INVALID_FIELD"})


# --------------------------------------------------------------------------- #
# Session creation and rulesets (§7)
# --------------------------------------------------------------------------- #


def test_session_start_creates_the_night_with_the_compiled_ruleset() -> None:
    store = MemoryStore()
    rules = _rules([{"id": "R-HOLD", "priority": 10, "enabled": True, "text": HOLD_RULE_TEXT}])

    status, body = _run(_session_start("S-ORCH-START", rules=rules), store)

    assert (status, body) == (200, ACK_BODY)
    session = store.get("S-ORCH-START")
    assert session is not None
    assert session.ruleset.version == "R-1"
    assert [rule.id for rule in session.ruleset.rules] == ["R-HOLD"]
    assert sorted(session.accounts) == [ACCOUNT_ID, OTHER_ACCOUNT_ID]
    assert session.accounts[ACCOUNT_ID].balance == 80000
    assert session.next_seq == 2


def test_session_start_compilation_failure_is_422_and_keeps_the_default_rule() -> None:
    store = MemoryStore()
    broken = _rules(
        [
            {
                "id": "R-UNPARSABLE",
                "priority": 10,
                "enabled": True,
                "text": "If the customer is wearing a red shirt, decline it as mule activity.",
            }
        ]
    )

    status, body = _run(_session_start("S-ORCH-COMPILE", rules=broken), store)

    assert (status, body) == (422, {"error": "COMPILATION_FAILED"})
    session = store.get("S-ORCH-COMPILE")
    assert session is not None
    # §7: the night still runs, with the default outcome only.
    assert session.ruleset.rules == ()
    assert session.next_seq == 2
    # And the failure is consumed under seq 1: the night continues normally.
    assert _run(_transfer("S-ORCH-COMPILE", 2, amount=1000), store)[0] == 200


def test_compilation_failure_is_replayed_for_a_duplicate_seq() -> None:
    store = MemoryStore()
    broken = _rules([{"id": "R-X", "priority": 1, "enabled": True, "text": "Nonsense."}])
    event = _session_start("S-ORCH-COMPILE-REPLAY", rules=broken)

    assert _run(event, store) == (422, {"error": "COMPILATION_FAILED"})
    assert _run(event, store) == (422, {"error": "COMPILATION_FAILED"})
    altered = {**event, "config": {**event["config"], "gap_timeout_ms": 1234}}
    assert _run(altered, store) == (409, {"error": "PAYLOAD_MISMATCH"})


def test_rules_update_replaces_the_ruleset() -> None:
    store = MemoryStore()
    _start(store, "S-ORCH-UPDATE")
    replacement = _rules(
        [{"id": "R-HOLD", "priority": 10, "enabled": True, "text": HOLD_RULE_TEXT}],
        version="R-2",
    )

    assert _run(_rules_update("S-ORCH-UPDATE", 2, replacement), store) == (200, ACK_BODY)

    session = store.get("S-ORCH-UPDATE")
    assert session is not None
    assert session.ruleset.version == "R-2"
    assert [rule.id for rule in session.ruleset.rules] == ["R-HOLD"]


def test_rules_update_compilation_failure_keeps_the_previous_ruleset() -> None:
    store = MemoryStore()
    _start(
        store,
        "S-ORCH-UPDATE-BAD",
        rules=_rules(
            [{"id": "R-HOLD", "priority": 10, "enabled": True, "text": HOLD_RULE_TEXT}],
            version="R-1",
        ),
    )
    broken = _rules(
        [{"id": "R-BAD", "priority": 1, "enabled": True, "text": "Nonsense."}], version="R-9"
    )

    assert _run(_rules_update("S-ORCH-UPDATE-BAD", 2, broken), store) == (
        422,
        {"error": "COMPILATION_FAILED"},
    )

    session = store.get("S-ORCH-UPDATE-BAD")
    assert session is not None
    assert session.ruleset.version == "R-1"
    assert [rule.id for rule in session.ruleset.rules] == ["R-HOLD"]
    assert session.next_seq == 3


def test_replayed_rules_update_does_not_revert_a_newer_ruleset() -> None:
    store = MemoryStore()
    _start(store, "S-ORCH-REPLAY")
    second = _rules(
        [{"id": "R-HOLD", "priority": 10, "enabled": True, "text": HOLD_RULE_TEXT}], version="R-2"
    )
    third = _rules(version="R-3")

    assert _run(_rules_update("S-ORCH-REPLAY", 2, second), store) == (200, ACK_BODY)
    assert _run(_rules_update("S-ORCH-REPLAY", 3, third), store) == (200, ACK_BODY)
    # §7: the duplicate of seq 2 answers from cache and the original state stands.
    assert _run(_rules_update("S-ORCH-REPLAY", 2, second), store) == (200, ACK_BODY)

    session = store.get("S-ORCH-REPLAY")
    assert session is not None
    assert session.ruleset.version == "R-3"
    assert session.ruleset.rules == ()


# --------------------------------------------------------------------------- #
# Idempotency and staleness (§1, §7)
# --------------------------------------------------------------------------- #


def test_duplicate_event_is_idempotent_and_a_changed_payload_mismatches() -> None:
    store = MemoryStore()
    _start(store, "S-ORCH-DUP")
    event = _login("S-ORCH-DUP", 2)

    assert _run(event, store) == (200, ACK_BODY)
    assert _run(event, store) == (200, ACK_BODY)

    altered = {**event, "geo": "Khulna"}
    assert _run(altered, store) == (409, {"error": "PAYLOAD_MISMATCH"})


def test_skip_mode_is_the_default_gap_strategy() -> None:
    store = MemoryStore()
    _start(store, "S-ORCH-SKIP", gap_timeout_ms=50)

    status, body = _run(_login("S-ORCH-SKIP", 3), store)

    assert (status, body) == (200, ACK_BODY)
    session = store.get("S-ORCH-SKIP")
    assert session is not None
    assert session.skipped == {2}
    assert _run(_login("S-ORCH-SKIP", 2), store) == (409, {"error": "STALE_SEQ"})


def test_closed_session_rejects_later_events() -> None:
    store = MemoryStore()
    _start(store, "S-ORCH-CLOSED")
    assert _run(_session_end("S-ORCH-CLOSED", 2), store) == (200, ACK_BODY)

    assert _run(_login("S-ORCH-CLOSED", 3), store) == (409, {"error": "STALE_SEQ"})


# --------------------------------------------------------------------------- #
# End-to-end rules (§3, §4)
# --------------------------------------------------------------------------- #


def test_rule_using_event_amount_declines_a_large_transfer() -> None:
    store = MemoryStore()
    _start(
        store,
        "S-ORCH-AMOUNT",
        rules=_rules(
            [{"id": "R-AMOUNT", "priority": 10, "enabled": True, "text": AMOUNT_RULE_TEXT}]
        ),
    )

    status, body = _run(_transfer("S-ORCH-AMOUNT", 2, amount=60000), store)

    assert status == 200
    assert body["decision"] == "DECLINE"
    assert body["reason_codes"] == ["MULE_ACTIVITY"]
    assert body["matched_rules"] == ["R-AMOUNT"]
    assert body["balance_after"] == 80000


def test_rule_using_event_amount_approves_a_small_transfer() -> None:
    store = MemoryStore()
    _start(
        store,
        "S-ORCH-AMOUNT-SMALL",
        rules=_rules(
            [{"id": "R-AMOUNT", "priority": 10, "enabled": True, "text": AMOUNT_RULE_TEXT}]
        ),
    )

    status, body = _run(_transfer("S-ORCH-AMOUNT-SMALL", 2, amount=1000), store)

    assert status == 200
    assert body["decision"] == "APPROVE"
    assert body["reason_codes"] == ["NONE"]
    assert body["matched_rules"] == []
    assert body["balance_after"] == 79000


def test_now_fn_is_injectable() -> None:
    store = MemoryStore()
    _start(store, "S-ORCH-NOW")

    status, body = asyncio.run(
        ingest(_encode(_login("S-ORCH-NOW", 2)), store=store, now_fn=lambda: BASE)
    )

    assert (status, body) == (200, ACK_BODY)
