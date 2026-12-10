"""Edge-case rule-engine tests (CONTRACT §3, §4).

End-to-end: English rule text through the compiler, evaluator, and pipeline.
Focuses on operator boundaries, stop semantics, multiple matches, and freeze.
"""

from __future__ import annotations

from typing import Any

from tests.conftest import (
    get_session,
    replay,
    rules_config,
    session_start,
    sim_swap,
    transfer,
)

SID = "S-EDGE-RULES"

DECLINE_AMOUNT = "If the amount is at least 50000 taka, decline it as mule activity."


def _rules(
    *texts: str,
    default_decision: str = "APPROVE",
    default_reason: str = "NONE",
    version: str = "R-1",
) -> dict[str, Any]:
    return rules_config(
        [
            {"id": f"R-{i}", "priority": 10 * i, "enabled": True, "text": text}
            for i, text in enumerate(texts, start=1)
        ],
        decision=default_decision,
        reason=default_reason,
        version=version,
    )


# --------------------------------------------------------------------------- #
# Operator boundaries (§4.2, §4.4)
# --------------------------------------------------------------------------- #


def test_amount_gte_boundary_exact_and_below() -> None:
    rules = _rules(DECLINE_AMOUNT)
    exact = transfer(SID, 2, amount=50000)
    below = transfer(SID, 3, amount=49999)
    (results, _) = replay([session_start(SID, rules=rules), exact, below])
    assert results[1][1]["decision"] == "DECLINE"
    assert results[2][1]["decision"] == "APPROVE"


def test_amount_gt_is_strict() -> None:
    rules = _rules("If the amount is more than 50000 taka, decline it as mule activity.")
    exact = transfer(SID, 2, amount=50000)
    above = transfer(SID, 3, amount=50001)
    (results, _) = replay([session_start(SID, rules=rules), exact, above])
    assert results[1][1]["decision"] == "APPROVE"
    assert results[2][1]["decision"] == "DECLINE"


def test_amount_lt_is_strict() -> None:
    rules = _rules("If the amount is less than 100 taka, decline it as card testing.")
    exact = transfer(SID, 2, amount=100)
    below = transfer(SID, 3, amount=99)
    (results, _) = replay([session_start(SID, rules=rules), exact, below])
    assert results[1][1]["decision"] == "APPROVE"
    assert results[2][1]["decision"] == "DECLINE"


def test_balance_lte_boundary() -> None:
    rules = _rules(
        "If the account balance is 5000 or less, hold it for the analysts as card testing."
    )
    # Opening balance 80000; withdraw to 5000 then try again.
    t1 = transfer(SID, 2, amount=75000)
    t2 = transfer(SID, 3, amount=5000)
    (results, _) = replay([session_start(SID, rules=rules), t1, t2])
    assert results[1][1]["decision"] == "APPROVE"  # balance 80000 > 5000
    # After APPROVE of 75000, balance is 5000 → HOLD.
    assert results[2][1]["decision"] == "HOLD"


# --------------------------------------------------------------------------- #
# Compound conditions (§4.1)
# --------------------------------------------------------------------------- #


def test_all_requires_every_child() -> None:
    rules = _rules(
        "If the customer has failed to log in 2 or more times in the 45 minutes before this event, "
        "and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, "  # noqa: E501
        "and keep checking the rest."
    )
    # Only SIM swap, no failed logins → no match.
    events = [session_start(SID, rules=rules), sim_swap(SID, 2)]
    (results, _) = replay(events)
    # sim_swap is ACK (non-money), so add a transfer to trigger rule evaluation.
    tr = transfer(SID, 3, amount=1000)
    (results, _) = replay([session_start(SID, rules=rules), sim_swap(SID, 2), tr])
    assert results[2][1]["decision"] == "APPROVE"  # no failed logins


def test_any_requires_one_child() -> None:
    rules = _rules(
        "If either the amount is at least 50000 taka or the account has already sent 1 or more "
        "outgoing payments in the 10 minutes before this one, decline it as mule activity."
    )
    first = transfer(SID, 2, amount=1000)  # triggers f.out_count_10m path? no prior
    second = transfer(SID, 3, amount=60000)  # amount path
    (results, _) = replay([session_start(SID, rules=rules), first, second])
    assert results[1][1]["decision"] == "APPROVE"
    assert results[2][1]["decision"] == "DECLINE"


# --------------------------------------------------------------------------- #
# Multiple matches + stop (§3.3)
# --------------------------------------------------------------------------- #


def test_stop_rule_halt_evaluation_and_shortens_matched_rules() -> None:
    rules = _rules(
        "If the amount is at least 1 taka, decline it as card testing, and don't check any further rules.",  # noqa: E501
        "If the amount is at least 1 taka, decline it as mule activity.",
    )
    (results, _) = replay([session_start(SID, rules=rules), transfer(SID, 2, amount=1000)])
    assert results[1][1]["matched_rules"] == ["R-1"]  # stop after first


def test_non_stop_rules_accumulate_and_last_match_wins() -> None:
    rules = _rules(
        "If the amount is at least 1 taka, hold it for the analysts as card testing, and keep checking the rest.",  # noqa: E501
        "If the amount is at least 1 taka, decline it as mule activity, and keep checking the rest.",  # noqa: E501
    )
    (results, _) = replay([session_start(SID, rules=rules), transfer(SID, 2, amount=1000)])
    assert results[1][1]["matched_rules"] == ["R-1", "R-2"]
    assert results[1][1]["decision"] == "DECLINE"
    assert results[1][1]["reason_codes"] == ["MULE_ACTIVITY"]


def test_priority_beats_declaration_order() -> None:
    rules = rules_config(
        [
            {
                "id": "R-LOW",
                "priority": 50,
                "enabled": True,
                "text": "If the amount is at least 1 taka, approve it with no fraud reason.",
            },
            {
                "id": "R-HIGH",
                "priority": 1,
                "enabled": True,
                "text": "If the amount is at least 1 taka, decline it as mule activity.",
            },
        ]
    )
    (results, _) = replay([session_start(SID, rules=rules), transfer(SID, 2, amount=1000)])
    # Both match; strictest decision wins (DECLINE > APPROVE).
    assert results[1][1]["matched_rules"] == ["R-HIGH", "R-LOW"]
    assert results[1][1]["decision"] == "DECLINE"
    assert results[1][1]["reason_codes"] == ["MULE_ACTIVITY"]


def test_disabled_rule_is_skipped() -> None:
    rules = rules_config(
        [
            {
                "id": "R-OFF",
                "priority": 1,
                "enabled": False,
                "text": "If the amount is at least 1 taka, decline it as mule activity.",
            },
            {
                "id": "R-ON",
                "priority": 2,
                "enabled": True,
                "text": "If the amount is at least 1 taka, approve it with no fraud reason.",
            },
        ]
    )
    (results, _) = replay([session_start(SID, rules=rules), transfer(SID, 2, amount=1000)])
    assert results[1][1]["matched_rules"] == ["R-ON"]
    assert results[1][1]["decision"] == "APPROVE"


def test_default_applies_when_no_rule_matches() -> None:
    rules = _rules(DECLINE_AMOUNT, default_decision="HOLD", default_reason="DORMANT_REACTIVATION")
    (results, _) = replay([session_start(SID, rules=rules), transfer(SID, 2, amount=1000)])
    assert results[1][1]["decision"] == "HOLD"
    assert results[1][1]["reason_codes"] == ["DORMANT_REACTIVATION"]
    assert results[1][1]["matched_rules"] == []


# --------------------------------------------------------------------------- #
# Freeze (§3 step 5)
# --------------------------------------------------------------------------- #


def test_freeze_rule_sets_freeze_action_and_freezes_account() -> None:
    rules = _rules(
        "If the amount is at least 50000 taka, decline it as an account takeover, freeze the account, "  # noqa: E501
        "and don't check any further rules."
    )
    big = transfer(SID, 2, amount=60000)
    later = transfer(SID, 3, amount=1000)
    (results, store) = replay([session_start(SID, rules=rules), big, later])
    assert results[1][1]["decision"] == "DECLINE"
    assert results[1][1]["actions"] == [{"type": "FREEZE", "account_id": "A-1"}]
    # Later transfer on frozen account declines at step 1.
    assert results[2][1]["decision"] == "DECLINE"
    assert results[2][1]["reason_codes"] == ["ACCOUNT_FROZEN"]
    assert get_session(store, SID).accounts["A-1"].frozen is True


def test_decline_without_freeze_has_no_actions() -> None:
    rules = _rules("If the amount is at least 50000 taka, decline it as mule activity.")
    (results, store) = replay([session_start(SID, rules=rules), transfer(SID, 2, amount=60000)])
    assert results[1][1]["actions"] == []
    assert get_session(store, SID).accounts["A-1"].frozen is False


# --------------------------------------------------------------------------- #
# facts echo (§3 step 7, §4.6)
# --------------------------------------------------------------------------- #


def test_facts_echo_only_enabled_rules_facts() -> None:
    rules = rules_config(
        [
            {
                "id": "R-ENABLED",
                "priority": 10,
                "enabled": True,
                "text": "If the amount is at least 1 taka and the geo is not home, hold it for the analysts as an account takeover, and keep checking the rest.",  # noqa: E501
            },
            {
                "id": "R-DISABLED",
                "priority": 20,
                "enabled": False,
                "text": "If the account balance is at least 1 taka, decline it as mule activity.",
            },
        ]
    )
    (results, _) = replay(
        [session_start(SID, rules=rules), transfer(SID, 2, amount=1000, geo="Dhaka")]
    )
    body = results[1][1]
    # Only the enabled rule's facts appear; account.balance (disabled) does not.
    assert "txn.geo_is_home" in body["facts"]
    assert "account.balance" not in body["facts"]
    # event.amount is evaluation-only, never echoed.
    assert "event.amount" not in body["facts"]


def test_default_decision_omits_facts_key() -> None:
    rules = _rules(DECLINE_AMOUNT)  # no match for small amount
    (results, _) = replay([session_start(SID, rules=rules), transfer(SID, 2, amount=1000)])
    assert "facts" not in results[1][1]
    assert results[1][1]["explanation"] == "APPROVE by default (NONE)"


# --------------------------------------------------------------------------- #
# RULES_UPDATE mid-night (§7)
# --------------------------------------------------------------------------- #


def test_rules_update_replaces_ruleset_mid_night() -> None:
    r1 = _rules(DECLINE_AMOUNT, version="R-1")
    r2 = _rules("If the amount is at least 1 taka, decline it as mule activity.", version="R-2")
    from tests.conftest import rules_update

    events = [
        session_start(SID, rules=r1),
        rules_update(SID, 2, r2),
        transfer(SID, 3, amount=1000),
    ]
    (results, store) = replay(events)
    assert results[2][1]["decision"] == "DECLINE"  # new rule catches small amount
    assert get_session(store, SID).ruleset.version == "R-2"


def test_duplicate_rules_update_does_not_revert_a_newer_ruleset() -> None:
    from tests.conftest import rules_update

    r1 = _rules(DECLINE_AMOUNT, version="R-1")
    r2 = _rules("If the amount is at least 1 taka, decline it as mule activity.", version="R-2")
    r3 = rules_config(version="R-3")
    events = [
        session_start(SID, rules=r1),
        rules_update(SID, 2, r2),
        rules_update(SID, 3, r3),
        rules_update(SID, 2, r2),  # duplicate of seq 2
    ]
    (results, store) = replay(events)
    assert results[3][0] == 200  # replayed from cache
    assert get_session(store, SID).ruleset.version == "R-3"


def test_compilation_failure_keeps_previous_ruleset() -> None:
    from tests.conftest import rules_update

    r1 = _rules(DECLINE_AMOUNT, version="R-1")
    broken = rules_config(
        [{"id": "R-BAD", "priority": 1, "enabled": True, "text": "Nonsense."}],
        version="R-BROKEN",
    )
    events = [
        session_start(SID, rules=r1),
        rules_update(SID, 2, broken),
        transfer(SID, 3, amount=1000),
    ]
    (results, store) = replay(events)
    assert results[1] == (422, {"error": "COMPILATION_FAILED"})
    assert get_session(store, SID).ruleset.version == "R-1"  # previous stays
    assert results[2][1]["decision"] == "APPROVE"  # still governed by R-1
