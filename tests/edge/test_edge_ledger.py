"""Edge-case ledger & pipeline tests (CONTRACT §3, §8).

Money-in always credits, money-out early stops, holds, verdicts, INTERNAL
transfers, hold capacity, and the freeze lifecycle.
"""

from __future__ import annotations

from typing import Any

from tests.conftest import (
    card,
    cashout,
    get_session,
    replay,
    rules_config,
    salary,
    session_end,
    session_start,
    transfer,
    verdict,
)

SID = "S-EDGE-LEDGER"


def _rule(text: str) -> dict[str, Any]:
    return rules_config([{"id": "R-1", "priority": 10, "enabled": True, "text": text}])


# --------------------------------------------------------------------------- #
# Money-in (§3 step 1)
# --------------------------------------------------------------------------- #


def test_salary_credit_always_credits_even_frozen() -> None:
    rules = _rule(
        "If the amount is at least 50000 taka, decline it as an account takeover, freeze the account."  # noqa: E501
    )
    big = transfer(SID, 2, amount=60000)  # freezes account
    cred = salary(SID, 3, amount=5000)
    (results, store) = replay([session_start(SID, rules=rules), big, cred])
    assert results[1][1]["decision"] == "DECLINE"
    assert get_session(store, SID).accounts["A-1"].frozen is True
    # Salary credit still credits the frozen account.
    assert results[2][1]["decision"] == "APPROVE"
    assert results[2][1]["reason_codes"] == ["NONE"]
    assert results[2][1]["balance_after"] == 85_000


def test_remittance_credit_is_unconditional() -> None:
    (results, _) = replay([session_start(SID), transfer(SID, 2, amount=1000)])
    from tests.conftest import remittance

    (results, _) = replay([session_start(SID), remittance(SID, 2, amount=7000)])
    assert results[1][1]["balance_after"] == 87_000


# --------------------------------------------------------------------------- #
# Money-out early stops (§3 steps 1-2)
# --------------------------------------------------------------------------- #


def test_frozen_account_declines_before_rule_engine() -> None:
    big = transfer(SID, 2, amount=60000)
    # second rule freezes
    rules_freeze = rules_config(
        [
            {
                "id": "R-F",
                "priority": 10,
                "enabled": True,
                "text": "If the amount is at least 50000 taka, decline it as an account takeover, freeze the account.",  # noqa: E501
            }
        ]
    )
    later = transfer(SID, 3, amount=1000)
    (results, _) = replay([session_start(SID, rules=rules_freeze), big, later])
    assert results[1][1]["decision"] == "DECLINE"
    assert results[2][1]["decision"] == "DECLINE"
    assert results[2][1]["reason_codes"] == ["ACCOUNT_FROZEN"]
    assert results[2][1]["matched_rules"] == []
    assert results[2][1]["actions"] == []


def test_insufficient_funds_declines_before_rule_engine() -> None:
    # Opening 80000; reserve 75000 via hold, then attempt 10000 → available 5000.
    hold_rule = _rule(
        "If the amount is at least 70000 taka, hold it for the analysts as card testing."
    )
    big = transfer(SID, 2, amount=75000)
    small = transfer(SID, 3, amount=10000)
    (results, _) = replay([session_start(SID, rules=hold_rule), big, small])
    assert results[1][1]["decision"] == "HOLD"  # reserves 75000 → available 5000
    assert results[2][1]["decision"] == "DECLINE"
    assert results[2][1]["reason_codes"] == ["INSUFFICIENT_FUNDS"]
    assert results[2][1]["matched_rules"] == []


# --------------------------------------------------------------------------- #
# Holds & verdicts (§8)
# --------------------------------------------------------------------------- #


def test_hold_reserves_and_verdict_legit_captures() -> None:
    rules = _rule("If the amount is at least 50000 taka, hold it for the analysts as card testing.")
    big = transfer(SID, 2, amount=50000)
    v = verdict(SID, 3, 2, "LEGIT")
    (results, store) = replay([session_start(SID, rules=rules), big, v])
    acct = get_session(store, SID).accounts["A-1"]
    assert results[1][1]["decision"] == "HOLD"
    assert results[1][1]["balance_after"] == 30_000  # reserved 50000
    # After LEGIT captures: reservation released and balance debited.
    assert results[2][1]["decision"] == "ACK"
    assert acct.reserved == 0
    assert acct.balance == 30_000
    assert acct.holds == {}


def test_hold_verdict_fraud_releases_reservation() -> None:
    rules = _rule("If the amount is at least 50000 taka, hold it for the analysts as card testing.")
    big = transfer(SID, 2, amount=50000)
    v = verdict(SID, 3, 2, "FRAUD")
    (results, store) = replay([session_start(SID, rules=rules), big, v])
    acct = get_session(store, SID).accounts["A-1"]
    assert results[1][1]["decision"] == "HOLD"
    assert results[1][1]["balance_after"] == 30_000
    assert results[2][1]["decision"] == "ACK"
    # FRAUD releases: reservation returned, balance untouched.
    assert acct.reserved == 0
    assert acct.balance == 80_000
    assert acct.holds == {}


def test_verdict_on_non_hold_event_is_noop() -> None:
    rules = _rule("If the amount is at least 50000 taka, decline it as mule activity.")
    declined = transfer(SID, 2, amount=60000)
    v = verdict(SID, 3, 2, "LEGIT")
    (results, store) = replay([session_start(SID, rules=rules), declined, v])
    assert results[1][1]["decision"] == "DECLINE"
    # No hold existed → verdict has no money effect.
    assert get_session(store, SID).accounts["A-1"].balance == 80_000
    assert results[2][1]["decision"] == "ACK"


def test_fraud_verdict_on_transfer_flags_counterparty() -> None:
    rules = _rule("If the amount is at least 1 taka, approve it with no fraud reason.")
    tr = transfer(SID, 2, amount=1000, counterparty_id="X-FRAUD")
    v = verdict(SID, 3, 2, "FRAUD")
    (results, store) = replay([session_start(SID, rules=rules), tr, v])
    assert get_session(store, SID).counterparty_fraud == {"X-FRAUD"}


# --------------------------------------------------------------------------- #
# INTERNAL transfers (§8)
# --------------------------------------------------------------------------- #


def test_internal_approve_credits_receiver_immediately() -> None:
    accounts = [
        {"account_id": "A-1", "customer_id": "C-1", "balance": 80000},
        {"account_id": "A-2", "customer_id": "C-2", "balance": 5000},
    ]
    tr = transfer(SID, 2, amount=1000, rail="INTERNAL", counterparty_id="A-2")
    (results, store) = replay([session_start(SID, accounts=accounts), tr])
    assert results[1][1]["decision"] == "APPROVE"
    assert get_session(store, SID).accounts["A-1"].balance == 79_000
    assert get_session(store, SID).accounts["A-2"].balance == 6_000


def test_internal_hold_does_not_credit_receiver_until_legit() -> None:
    accounts = [
        {"account_id": "A-1", "customer_id": "C-1", "balance": 80000},
        {"account_id": "A-2", "customer_id": "C-2", "balance": 5000},
    ]
    rules = _rule("If the amount is at least 1 taka, hold it for the analysts as card testing.")
    tr = transfer(SID, 2, amount=1000, rail="INTERNAL", counterparty_id="A-2")
    (results, store) = replay([session_start(SID, accounts=accounts, rules=rules), tr])
    assert results[1][1]["decision"] == "HOLD"
    assert get_session(store, SID).accounts["A-2"].balance == 5000  # not credited yet

    v = verdict(SID, 3, 2, "LEGIT")
    (results2, _) = replay([], store=store)
    import asyncio

    from app.engine.decide import ingest
    from tests.conftest import encode

    asyncio.run(ingest(encode(v), store=store))
    assert get_session(store, SID).accounts["A-2"].balance == 6_000  # credited on LEGIT
    assert get_session(store, SID).accounts["A-1"].balance == 79_000


def test_internal_fraud_release_does_not_credit_receiver() -> None:
    accounts = [
        {"account_id": "A-1", "customer_id": "C-1", "balance": 80000},
        {"account_id": "A-2", "customer_id": "C-2", "balance": 5000},
    ]
    rules = _rule("If the amount is at least 1 taka, hold it for the analysts as card testing.")
    tr = transfer(SID, 2, amount=1000, rail="INTERNAL", counterparty_id="A-2")
    v = verdict(SID, 3, 2, "FRAUD")
    (results, store) = replay([session_start(SID, accounts=accounts, rules=rules), tr, v])
    assert results[1][1]["decision"] == "HOLD"
    assert get_session(store, SID).accounts["A-2"].balance == 5000  # never credited
    assert get_session(store, SID).accounts["A-1"].balance == 80_000  # released


# --------------------------------------------------------------------------- #
# Hold capacity (§3 step 4)
# --------------------------------------------------------------------------- #


def test_hold_capacity_downgrades_to_approve() -> None:
    rules = _rule("If the amount is at least 1 taka, hold it for the analysts as card testing.")
    # hold_capacity_per_hour = 1
    t1 = transfer(SID, 2, amount=1000)
    t2 = transfer(SID, 3, amount=2000)
    (results, store) = replay([session_start(SID, hold_capacity_per_hour=1, rules=rules), t1, t2])
    assert results[1][1]["decision"] == "HOLD"
    assert results[2][1]["decision"] == "APPROVE"  # downgraded
    assert results[2][1]["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]
    assert results[2][1]["matched_rules"] == ["R-1"]  # unchanged
    # First HOLD reserved 1000 (balance stays 80000, reserved 1000). Second was
    # downgraded to APPROVE → debits 2000 → balance 78000, reserved still 1000.
    acct = get_session(store, SID).accounts["A-1"]
    assert acct.balance == 78_000
    assert acct.reserved == 1_000


def test_zero_hold_capacity_approves_every_hold() -> None:
    rules = _rule("If the amount is at least 1 taka, hold it for the analysts as card testing.")
    t1 = transfer(SID, 2, amount=1000)
    (results, store) = replay([session_start(SID, hold_capacity_per_hour=0, rules=rules), t1])
    assert results[1][1]["decision"] == "APPROVE"
    assert results[1][1]["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"]


# --------------------------------------------------------------------------- #
# Freeze lifecycle (§3 step 5, §8)
# --------------------------------------------------------------------------- #


def test_freeze_is_permanent_and_blocks_all_later_money_out() -> None:
    rules = _rule(
        "If the amount is at least 50000 taka, decline it as an account takeover, freeze the account."  # noqa: E501
    )
    big = transfer(SID, 2, amount=60000)
    card_t = card(SID, 3, amount=10)
    cash_t = cashout(SID, 4, amount=10)
    (results, store) = replay([session_start(SID, rules=rules), big, card_t, cash_t])
    assert results[1][1]["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
    assert get_session(store, SID).accounts["A-1"].frozen is True
    assert results[2][1]["reason_codes"] == ["ACCOUNT_FROZEN"]
    assert results[3][1]["reason_codes"] == ["ACCOUNT_FROZEN"]


def test_money_in_still_credits_after_freeze() -> None:
    rules = _rule(
        "If the amount is at least 50000 taka, decline it as an account takeover, freeze the account."  # noqa: E501
    )
    big = transfer(SID, 2, amount=60000)
    cred = salary(SID, 3, amount=5000)
    (results, _) = replay([session_start(SID, rules=rules), big, cred])
    assert results[1][1]["decision"] == "DECLINE"
    assert results[2][1]["decision"] == "APPROVE"
    assert results[2][1]["balance_after"] == 85_000


# --------------------------------------------------------------------------- #
# SESSION_END (§7)
# --------------------------------------------------------------------------- #


def test_session_end_closes_night() -> None:
    (results, store) = replay([session_start(SID), session_end(SID, 2)])
    assert results[1][1]["decision"] == "ACK"
    assert get_session(store, SID).closed is True
