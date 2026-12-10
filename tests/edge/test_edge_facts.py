"""Edge-case facts & features tests (CONTRACT §5).

End-to-end through the pipeline: built-in facts and time-windowed ``f.*``
features computed from real history, with exact boundary semantics.

Timestamps are built from a shared base so every window arithmetic is explicit
and verifiable by hand.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from tests.conftest import (
    cashout,
    login,
    replay,
    rules_config,
    session_start,
    sim_swap,
    transfer,
)

SID = "S-EDGE-FACTS"
DHAKA = timezone(timedelta(hours=6))
BASE = datetime(2026, 12, 10, 22, 30, tzinfo=DHAKA)


def _rule(text: str) -> dict[str, Any]:
    return rules_config(
        [{"id": "R-1", "priority": 10, "enabled": True, "text": text}],
    )


# --------------------------------------------------------------------------- #
# Built-in facts (§5.1)
# --------------------------------------------------------------------------- #


def test_account_balance_is_available_balance_before_event() -> None:
    rules = _rule(
        "If the account balance is at least 1000 taka, hold it for the analysts as card testing."
    )
    # Opening balance 80000; cashout 500 → 79500 available at the next event.
    events = [
        session_start(SID, rules=rules),
        cashout(SID, 2, amount=500),
        transfer(SID, 3, amount=500),
    ]
    (results, _) = replay(events)
    assert results[2][1]["facts"]["account.balance"] == 79_500


def test_txn_hour_is_dhaka_clock_hour() -> None:
    rules = _rule(
        "If the transaction hour is one of 22, 23, hold it for the analysts as card testing."
    )
    base = datetime(2026, 12, 10, 23, 0, tzinfo=DHAKA)  # all events in hour 23
    (results, _) = replay([session_start(SID, rules=rules, base=base), transfer(SID, 2, base=base)])
    assert results[1][1]["facts"]["txn.hour"] == 23


def test_txn_geo_is_home_true_and_false() -> None:
    rules = _rule("If the geo is not home, hold it for the analysts as an account takeover.")
    home = transfer(SID, 2, geo="Rajshahi")  # == customer.home_geo → rule false
    away = transfer(SID, 3, geo="Dhaka")  # → rule true
    (results, _) = replay([session_start(SID, rules=rules), home, away])
    # Home transfer does not match → default APPROVE, facts omitted (§4.6).
    assert results[1][1]["decision"] == "APPROVE"
    assert "facts" not in results[1][1]
    # Away transfer matches → HOLD with the fact echoed.
    assert results[2][1]["decision"] == "HOLD"
    assert results[2][1]["facts"]["txn.geo_is_home"] is False


def test_amount_pct_of_monthly_avg_floor_division() -> None:
    rules = _rule(
        "If the amount is 150% or more of the monthly average, decline it as mule activity."
    )
    exact = transfer(SID, 2, amount=45000)  # 45000*100/30000 = 150 → match
    below = transfer(SID, 3, amount=44999)  # 44999*100/30000 = 149 → no match
    (results, _) = replay([session_start(SID, rules=rules), exact, below])
    assert results[1][1]["decision"] == "DECLINE"
    assert results[1][1]["facts"]["txn.amount_pct_of_monthly_avg"] == 150
    assert results[2][1]["decision"] == "APPROVE"
    assert "facts" not in results[2][1]


def test_counterparty_is_new_true_and_false() -> None:
    rules = _rule(
        "If it's a transfer to a payee the customer has never paid before, hold it for the analysts as mule activity."  # noqa: E501
    )
    new = transfer(SID, 2, first_seen=None)  # match
    old = transfer(SID, 3, first_seen="2026-11-01")  # no match
    (results, _) = replay([session_start(SID, rules=rules), new, old])
    assert results[1][1]["decision"] == "HOLD"
    assert results[1][1]["facts"]["counterparty.is_new"] is True
    assert results[2][1]["decision"] == "APPROVE"
    assert "facts" not in results[2][1]


def test_counterparty_first_seen_days_uses_dhaka_calendar() -> None:
    rules = _rule(
        "If the payee was first seen 30 days ago or less, hold it for the analysts as card testing."
    )
    recent = transfer(SID, 2, first_seen="2026-12-01")  # 9 days before 2026-12-10
    old = transfer(SID, 3, first_seen="2026-01-01")  # ~343 days before
    (results, _) = replay([session_start(SID, rules=rules), recent, old])
    assert results[1][1]["decision"] == "HOLD"
    assert results[2][1]["decision"] == "APPROVE"


# --------------------------------------------------------------------------- #
# Windowed f.* features (§5.2)
# --------------------------------------------------------------------------- #


def test_out_count_10m_counts_prior_money_out_in_window() -> None:
    rules = _rule(
        "If the account has already sent 1 or more outgoing payments in the 10 minutes before this one, hold it for the analysts as mule activity."  # noqa: E501
    )
    # transfer at +2min, then transfer at +7min → within 10m window.
    t1 = transfer(SID, 2, amount=1000, base=BASE + timedelta(minutes=2))
    t2 = transfer(SID, 3, amount=1000, base=BASE + timedelta(minutes=7))
    (results, _) = replay([session_start(SID, rules=rules), t1, t2])
    assert results[2][1]["facts"]["f.out_count_10m"] == 1
    assert results[2][1]["decision"] == "HOLD"


def test_out_count_10m_excludes_events_outside_window() -> None:
    rules = _rule(
        "If the account has already sent 1 or more outgoing payments in the 10 minutes before this one, hold it for the analysts as mule activity."  # noqa: E501
    )
    # transfer at +0min, then transfer at +11min → outside 10m window.
    t1 = transfer(SID, 2, amount=1000, base=BASE)
    t2 = transfer(SID, 3, amount=1000, base=BASE + timedelta(minutes=11))
    (results, _) = replay([session_start(SID, rules=rules), t1, t2])
    assert results[2][1]["decision"] == "APPROVE"
    assert "facts" not in results[2][1]


def test_failed_logins_45m_counts_history() -> None:
    rules = _rule(
        "If the customer has failed to log in 2 or more times in the 45 minutes before this event, hold it for the analysts as an account takeover."  # noqa: E501
    )
    l1 = login(SID, 2, success=False)
    l2 = login(SID, 3, success=False)
    tr = transfer(SID, 4, amount=1000)
    (results, _) = replay([session_start(SID, rules=rules), l1, l2, tr])
    assert results[3][1]["facts"]["f.failed_logins_45m"] == 2
    assert results[3][1]["decision"] == "HOLD"


def test_mins_since_sim_swap_floor_minutes() -> None:
    rules = _rule(
        "If the customer's SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover."  # noqa: E501
    )
    swap = sim_swap(SID, 2)  # ts = BASE + 2min
    tr = transfer(
        SID, 3, amount=1000, base=BASE + timedelta(minutes=18)
    )  # ts = BASE + 18+3 = 21min
    (results, _) = replay([session_start(SID, rules=rules), swap, tr])
    # swap at BASE+2min, transfer at BASE+21min → 19 minutes elapsed.
    assert results[2][1]["facts"]["f.mins_since_sim_swap"] == 19
    assert results[2][1]["decision"] == "HOLD"


def test_count_fact_defaults_zero_when_no_prior_event() -> None:
    rules = _rule(
        "If the account has already sent 1 or more outgoing payments in the 10 minutes before this one, hold it for the analysts as mule activity."  # noqa: E501
    )
    (results, _) = replay([session_start(SID, rules=rules), transfer(SID, 2, amount=1000)])
    # f.out_count_10m = 0 → rule false → default APPROVE → facts omitted (§4.6).
    assert results[1][1]["decision"] == "APPROVE"
    assert "facts" not in results[1][1]


def test_mins_since_fact_is_missing_when_no_prior_event() -> None:
    rules = _rule(
        "If the customer's SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover."  # noqa: E501
    )
    (results, _) = replay([session_start(SID, rules=rules), transfer(SID, 2, amount=1000)])
    # No SIM swap → f.mins_since_sim_swap missing → leaf false → default APPROVE.
    assert results[1][1]["decision"] == "APPROVE"
    assert "facts" not in results[1][1]


# --------------------------------------------------------------------------- #
# facts object fidelity (§3 step 7)
# --------------------------------------------------------------------------- #


def test_facts_key_set_is_exactly_enabled_rules_leaves() -> None:
    rules = rules_config(
        [
            {
                "id": "R-MULTI",
                "priority": 10,
                "enabled": True,
                "text": "If the geo is not home and the customer's SIM was swapped 60 minutes ago or less, "  # noqa: E501
                "hold it for the analysts as an account takeover, and keep checking the rest.",
            }
        ]
    )
    swap = sim_swap(SID, 2)
    tr = transfer(SID, 3, amount=1000, geo="Dhaka")
    (results, _) = replay([session_start(SID, rules=rules), swap, tr])
    facts = results[2][1]["facts"]
    assert set(facts) == {"txn.geo_is_home", "f.mins_since_sim_swap"}


def test_event_field_is_evaluation_only_never_echoed() -> None:
    rules = _rule(
        "If the amount is at least 1 taka and the geo is not home, hold it for the analysts as an account takeover."  # noqa: E501
    )
    (results, _) = replay(
        [session_start(SID, rules=rules), transfer(SID, 2, amount=1000, geo="Dhaka")]
    )
    facts = results[1][1]["facts"]
    assert "event.amount" not in facts
    assert set(facts) == {"txn.geo_is_home"}


def test_default_decision_omits_facts_key() -> None:
    rules = _rule("If the amount is at least 50000 taka, decline it as mule activity.")
    (results, _) = replay([session_start(SID, rules=rules), transfer(SID, 2, amount=1000)])
    assert "facts" not in results[1][1]
