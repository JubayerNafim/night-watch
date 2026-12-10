"""Compiler tests for the English -> AST rule language (CONTRACT.md §4).

The golden fixture ``problem_set/Night_Watch_Night_0.json`` is the source of truth for
R-ATO-02 (both wordings) and R-ATO-03.  Every other test pins exactly one row of the
§4.4 condition table or the §4.5 outcome table, so a regression in a single phrase is
visible on its own instead of hiding behind the fixture.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, cast

import pytest

from app.models.rules_ast import (
    AllCond,
    AnyCond,
    CompiledRule,
    Cond,
    Leaf,
    RuleSet,
    ThenClause,
)
from app.rules import keywords as kw
from app.rules.parser import (
    RuleCompileError,
    compile_rule,
    compile_ruleset,
    parse_rule_text,
)

FIXTURE_PATH = Path(__file__).resolve().parents[2] / "problem_set" / "Night_Watch_Night_0.json"

#: Suffix that turns a bare condition phrase into a complete, compilable rule.
OUTCOME_SUFFIX = ", decline it as card testing."


# --------------------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------------------


def _fixture_rules(seq: int) -> dict[str, Any]:
    """Return the RulesConfig payload delivered by fixture event ``seq``."""
    document = cast(dict[str, Any], json.loads(FIXTURE_PATH.read_text(encoding="utf-8")))
    for delivery in cast(list[dict[str, Any]], document["deliveries"]):
        event = cast(dict[str, Any], delivery["event"])
        if event["seq"] != seq:
            continue
        if event["type"] == "SESSION_START":
            return cast(dict[str, Any], cast(dict[str, Any], event["config"])["rules"])
        return cast(dict[str, Any], event["rules"])
    raise AssertionError(f"fixture has no event with seq {seq}")


def _compile_phrase(phrase: str) -> Cond:
    """Compile a bare condition phrase inside an otherwise trivial rule."""
    when, _, _ = parse_rule_text(phrase + OUTCOME_SUFFIX)
    return when


def _build_rule(text: str, *, rule_id: str = "R-TEST", priority: int = 1) -> CompiledRule:
    return compile_rule({"id": rule_id, "priority": priority, "text": text})


def _ato_02_when() -> Cond:
    """The AST CONTRACT.md §4.1 pins for R-ATO-02 in either wording."""
    return AllCond(
        children=(
            Leaf(fact="f.mins_since_sim_swap", op="lte", value=60),
            Leaf(fact="counterparty.is_new", op="eq", value=True),
            AnyCond(
                children=(
                    Leaf(fact="event.amount", op="gte", value=50000),
                    Leaf(fact="f.out_count_10m", op="gte", value=1),
                )
            ),
        )
    )


def _ato_02_then() -> ThenClause:
    return ThenClause(decision="DECLINE", reason="ACCOUNT_TAKEOVER", freeze=True)


# --------------------------------------------------------------------------------------
# The golden fixture (CONTRACT.md §4.1)
# --------------------------------------------------------------------------------------


def test_r1_ruleset_header_compiles() -> None:
    ruleset = compile_ruleset(_fixture_rules(1))

    assert isinstance(ruleset, RuleSet)
    assert ruleset.version == "R-1"
    assert ruleset.default == ThenClause(decision="APPROVE", reason="NONE", freeze=False)
    assert isinstance(ruleset.rules, tuple)
    assert [rule.id for rule in ruleset.rules] == ["R-ATO-02"]


def test_r1_rule_at_o02_exact_ast() -> None:
    ruleset = compile_ruleset(_fixture_rules(1))

    assert ruleset.rules == (
        CompiledRule(
            id="R-ATO-02",
            priority=10,
            enabled=True,
            when=_ato_02_when(),
            then=_ato_02_then(),
            stop=True,
        ),
    )


def test_r2_rule_at_o02_exact_ast() -> None:
    ruleset = compile_ruleset(_fixture_rules(5))

    assert ruleset.version == "R-2"
    assert ruleset.default == ThenClause(decision="APPROVE", reason="NONE", freeze=False)
    assert ruleset.rules[0] == CompiledRule(
        id="R-ATO-02",
        priority=10,
        enabled=True,
        when=_ato_02_when(),
        then=_ato_02_then(),
        stop=True,
    )


def test_r2_rule_at_o03_exact_ast() -> None:
    ruleset = compile_ruleset(_fixture_rules(5))

    assert ruleset.rules[1] == CompiledRule(
        id="R-ATO-03",
        priority=20,
        enabled=True,
        when=AllCond(
            children=(
                Leaf(fact="f.failed_logins_45m", op="gte", value=2),
                Leaf(fact="f.mins_since_sim_swap", op="lte", value=60),
            )
        ),
        then=ThenClause(decision="HOLD", reason="ACCOUNT_TAKEOVER", freeze=False),
        stop=False,
    )


def test_both_ato_02_wordings_compile_to_the_same_ast() -> None:
    r1_rule = compile_ruleset(_fixture_rules(1)).rules[0]
    r2_rule = compile_ruleset(_fixture_rules(5)).rules[0]

    assert r1_rule.when == r2_rule.when
    assert r1_rule.then == r2_rule.then
    assert r1_rule.stop == r2_rule.stop


def test_fixture_leaf_values_keep_their_json_types() -> None:
    """``Leaf(True) == Leaf(1)`` under dataclass equality, so pin the real types too."""
    when = compile_ruleset(_fixture_rules(1)).rules[0].when
    assert isinstance(when, AllCond)
    sim_swap, new_payee, either = when.children
    assert isinstance(sim_swap, Leaf)
    assert type(sim_swap.value) is int
    assert isinstance(new_payee, Leaf)
    assert type(new_payee.value) is bool
    assert new_payee.value is True
    assert isinstance(either, AnyCond)
    amount, out_count = either.children
    assert isinstance(amount, Leaf)
    assert type(amount.value) is int
    assert isinstance(out_count, Leaf)
    assert type(out_count.value) is int


def test_r2_ruleset_compiles_two_rules_in_payload_order() -> None:
    ruleset = compile_ruleset(_fixture_rules(5))

    assert [(rule.id, rule.priority, rule.stop) for rule in ruleset.rules] == [
        ("R-ATO-02", 10, True),
        ("R-ATO-03", 20, False),
    ]


def test_compilation_is_deterministic() -> None:
    assert compile_ruleset(_fixture_rules(1)) == compile_ruleset(_fixture_rules(1))
    assert compile_ruleset(_fixture_rules(5)) == compile_ruleset(_fixture_rules(5))


# --------------------------------------------------------------------------------------
# CONTRACT.md §4.4 — one case per condition template
# --------------------------------------------------------------------------------------

TEMPLATE_CASES: tuple[tuple[str, str, Cond], ...] = (
    (
        "sim_swap_minutes",
        "the customer's SIM was swapped 60 minutes ago or less",
        Leaf(fact="f.mins_since_sim_swap", op="lte", value=60),
    ),
    (
        "sim_swap_minutes",
        "the customer's latest sim swap was 60 minutes ago or less",
        Leaf(fact="f.mins_since_sim_swap", op="lte", value=60),
    ),
    (
        "failed_logins_times",
        "the customer has failed to log in 2 or more times in the 45 minutes before this event",
        Leaf(fact="f.failed_logins_45m", op="gte", value=2),
    ),
    (
        "new_payee",
        "it's a transfer to a payee they have never paid before",
        Leaf(fact="counterparty.is_new", op="eq", value=True),
    ),
    (
        "new_payee",
        "it's a transfer to a payee this customer has never paid before",
        Leaf(fact="counterparty.is_new", op="eq", value=True),
    ),
    (
        "amount_boundary",
        "the amount is at least 50000 taka",
        Leaf(fact="event.amount", op="gte", value=50000),
    ),
    (
        "amount_boundary",
        "50000 taka or more",
        Leaf(fact="event.amount", op="gte", value=50000),
    ),
    (
        "amount_boundary",
        "the amount is more than 10000 taka",
        Leaf(fact="event.amount", op="gt", value=10000),
    ),
    (
        "amount_boundary",
        "the amount is less than 5000 taka",
        Leaf(fact="event.amount", op="lt", value=5000),
    ),
    (
        "account_balance_boundary",
        "the account balance is 5000 or less",
        Leaf(fact="account.balance", op="lte", value=5000),
    ),
    (
        "account_balance_boundary",
        "the account balance is at least 1000",
        Leaf(fact="account.balance", op="gte", value=1000),
    ),
    (
        "account_balance_boundary",
        "the account balance is more than 100",
        Leaf(fact="account.balance", op="gt", value=100),
    ),
    (
        "account_balance_boundary",
        "the account balance is less than 100",
        Leaf(fact="account.balance", op="lt", value=100),
    ),
    (
        "transaction_hour",
        "the transaction hour is one of 9, 10 or 11",
        Leaf(fact="txn.hour", op="in", value=[9, 10, 11]),
    ),
    (
        "transaction_hour",
        "the transaction hour is 3",
        Leaf(fact="txn.hour", op="eq", value=3),
    ),
    (
        "geo_home",
        "the geo is home",
        Leaf(fact="txn.geo_is_home", op="eq", value=True),
    ),
    (
        "geo_home",
        "the geo is not home",
        Leaf(fact="txn.geo_is_home", op="eq", value=False),
    ),
    (
        "amount_pct_of_monthly_avg",
        "the amount is 150% or more of the monthly average",
        Leaf(fact="txn.amount_pct_of_monthly_avg", op="gte", value=150),
    ),
    (
        "payee_first_seen_days",
        "the payee was first seen 3 days ago or less",
        Leaf(fact="counterparty.first_seen_days", op="lte", value=3),
    ),
    (
        "payee_confirmed_fraud",
        "the payee was confirmed as fraud",
        Leaf(fact="counterparty.confirmed_fraud", op="eq", value=True),
    ),
    (
        "beneficiary_added_minutes",
        "the beneficiary was added 20 minutes ago or less",
        Leaf(fact="counterparty.mins_since_beneficiary_add", op="lte", value=20),
    ),
    (
        "device_changed_minutes",
        "the device was changed 10 minutes ago or less",
        Leaf(fact="f.mins_since_device_change", op="lte", value=10),
    ),
    (
        "failed_login_minutes",
        "the customer failed to log in 5 minutes ago or less",
        Leaf(fact="f.mins_since_fail", op="lte", value=5),
    ),
    (
        "logged_in_minutes",
        "the customer last logged in 5 minutes ago or less",
        Leaf(fact="f.mins_since_login", op="lte", value=5),
    ),
    (
        "password_reset_minutes",
        "the password was reset 30 minutes ago or less",
        Leaf(fact="f.mins_since_reset", op="lte", value=30),
    ),
    (
        "last_outgoing_minutes",
        "the last outgoing payment was 15 minutes ago or less",
        Leaf(fact="f.mins_since_out", op="lte", value=15),
    ),
    (
        "last_memo",
        'the memo is "invest bonus"',
        Leaf(fact="f.last_memo", op="eq", value="invest bonus"),
    ),
    (
        "last_outgoing_memo",
        'the last outgoing memo equals "rent"',
        Leaf(fact="f.last_out_memo", op="eq", value="rent"),
    ),
    (
        "reset_method",
        "the reset method is otp",
        Leaf(fact="f.last_reset_method", op="eq", value="otp"),
    ),
    (
        "new_device",
        "the new device is D-123",
        Leaf(fact="f.new_device", op="eq", value="d-123"),
    ),
    (
        "count_phrase",
        "the account has already sent 1 or more outgoing payments "
        "(transfers, mfs cash-outs, card payments or bill payments) "
        "in the 10 minutes before this one",
        Leaf(fact="f.out_count_10m", op="gte", value=1),
    ),
    (
        "count_phrase",
        "1 or more outgoing payments in the last 15 minutes",
        Leaf(fact="f.out_count_15m", op="gte", value=1),
    ),
    (
        "count_phrase",
        "2 or more bill payments in the last 20 minutes",
        Leaf(fact="f.bills_20m", op="gte", value=2),
    ),
    (
        "count_phrase",
        "5 or more card transactions in the last 10 minutes",
        Leaf(fact="f.card_count_10m", op="gte", value=5),
    ),
    (
        "count_phrase",
        "3 or more card transactions in the last 15 minutes",
        Leaf(fact="f.card_txn_15m", op="gte", value=3),
    ),
    (
        "count_phrase",
        "2 or more card payments in the last 5 minutes",
        Leaf(fact="f.card_cnt_5m", op="gte", value=2),
    ),
    (
        "count_phrase",
        "4 or more cash-outs in the last 10 minutes",
        Leaf(fact="f.cashouts_10m", op="gte", value=4),
    ),
    (
        "count_phrase",
        "3 or more cash withdrawals in the last 60 minutes",
        Leaf(fact="f.cash_count_60m", op="gte", value=3),
    ),
    (
        "count_phrase",
        "2 or more large transactions in the last 60 minutes",
        Leaf(fact="f.dev_big_60m", op="gte", value=2),
    ),
    (
        "count_phrase",
        "3 or more failed logins on this device in the last 30 minutes",
        Leaf(fact="f.dev_fail_30m", op="gte", value=3),
    ),
    (
        "count_phrase",
        "2 or more failed logins in the last 20 minutes",
        Leaf(fact="f.failed_logins_20m", op="gte", value=2),
    ),
    (
        "count_phrase",
        "2 or more failed logins in the last 25 minutes",
        Leaf(fact="f.failed_25m", op="gte", value=2),
    ),
    (
        "count_phrase",
        "2 or more failed logins in the last 60 minutes",
        Leaf(fact="f.failed_logins_60m", op="gte", value=2),
    ),
    (
        "count_phrase",
        "2 or more small card payments in the last 10 minutes",
        Leaf(fact="f.small_card_10m", op="gte", value=2),
    ),
    (
        "count_phrase",
        "9 or more agents in the last 90 minutes",
        Leaf(fact="f.agents_90m", op="gte", value=9),
    ),
    (
        "count_phrase",
        "2 or more senders to this payee in the last 60 minutes",
        Leaf(fact="f.senders_to_cp_60m", op="gte", value=2),
    ),
    (
        "count_phrase",
        "2 or more senders to the same payee in the last 30 minutes",
        Leaf(fact="f.cp_senders_30m", op="gte", value=2),
    ),
    (
        "count_phrase",
        "3 or more devices in the last 60 minutes",
        Leaf(fact="f.devices_60m", op="gte", value=3),
    ),
    (
        "count_phrase",
        "7 or more people on this device in the last 60 minutes",
        Leaf(fact="f.dev_people_60m", op="gte", value=7),
    ),
    (
        "count_phrase",
        "4 or more payers in the last 60 minutes",
        Leaf(fact="f.payers_60m", op="gte", value=4),
    ),
    (
        "count_phrase",
        "5 or more senders in the last 15 minutes",
        Leaf(fact="f.senders_15m", op="gte", value=5),
    ),
)


@pytest.mark.parametrize(
    ("phrase", "expected"),
    [(case[1], case[2]) for case in TEMPLATE_CASES],
    ids=[f"{case[0]}-{index}" for index, case in enumerate(TEMPLATE_CASES)],
)
def test_condition_phrase_template(phrase: str, expected: Cond) -> None:
    assert _compile_phrase(phrase) == expected


def test_every_registered_condition_template_has_a_test() -> None:
    registered = {template.name for template in kw.CONDITION_TEMPLATES}
    covered = {case[0] for case in TEMPLATE_CASES}

    assert covered == registered


# --------------------------------------------------------------------------------------
# CONTRACT.md §4.2/§4.4 — comparator vocabulary
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("phrase", "operator"),
    [
        ("at least", "gte"),
        ("or more", "gte"),
        ("no more than", "lte"),
        ("or less", "lte"),
        ("more than", "gt"),
        ("less than", "lt"),
        ("is", "eq"),
        ("equals", "eq"),
        ("is not", "neq"),
        ("one of", "in"),
        ("not one of", "not_in"),
        ("contains", "contains_any"),
        ("is missing", "is_missing"),
    ],
)
def test_comparator_phrase_mapping(phrase: str, operator: str) -> None:
    assert kw.resolve_comparator(phrase) == operator
    assert operator in kw.OPERATORS


def test_unknown_comparator_phrase_returns_none() -> None:
    assert kw.resolve_comparator("looks suspicious") is None


# --------------------------------------------------------------------------------------
# CONTRACT.md §4.5 — outcome phrases
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("phrase", "decision"),
    [
        ("decline it", "DECLINE"),
        ("hold it", "HOLD"),
        ("hold it for the analysts", "HOLD"),
        ("approve it", "APPROVE"),
    ],
)
def test_decision_phrases(phrase: str, decision: str) -> None:
    rule = _build_rule(f"the amount is at least 1000 taka, {phrase}.")

    assert rule.then.decision == decision
    assert rule.then.reason == "NONE"
    assert rule.then.freeze is False
    assert rule.stop is False


@pytest.mark.parametrize(
    ("phrase", "reason"),
    [
        ("as an account takeover", "ACCOUNT_TAKEOVER"),
        ("as mule activity", "MULE_ACTIVITY"),
        ("as a social engineering scam", "SOCIAL_ENGINEERING_SCAM"),
        ("as card testing", "CARD_TESTING"),
        ("as a dormant reactivation", "DORMANT_REACTIVATION"),
        ("with no fraud reason", "NONE"),
    ],
)
def test_reason_phrases(phrase: str, reason: str) -> None:
    rule = _build_rule(f"the amount is at least 1000 taka, decline it {phrase}.")

    assert rule.then.reason == reason
    assert reason in kw.REASON_CODES


def test_missing_reason_phrase_defaults_to_none() -> None:
    rule = _build_rule("the amount is at least 1000 taka, decline it.")

    assert rule.then.reason == "NONE"


def test_freeze_phrase_sets_freeze() -> None:
    rule = _build_rule(
        "the amount is at least 1000 taka, decline it as an account takeover, freeze the account."
    )

    assert rule.then.freeze is True
    assert rule.then.decision == "DECLINE"
    assert rule.then.reason == "ACCOUNT_TAKEOVER"


@pytest.mark.parametrize(
    "phrase",
    [
        "and don't check any further rules",
        "and do not check any further rules",
        "Once that matches, don't check any further rules",
    ],
)
def test_stop_phrases_set_stop_true(phrase: str) -> None:
    rule = _build_rule(f"the amount is at least 1000 taka, decline it as card testing, {phrase}.")

    assert rule.stop is True


def test_keep_checking_phrase_sets_stop_false() -> None:
    rule = _build_rule(
        "the amount is at least 1000 taka, hold it for the analysts as card testing, "
        "and keep checking the rest."
    )

    assert rule.stop is False
    assert rule.then.decision == "HOLD"


def test_stop_defaults_to_false() -> None:
    rule = _build_rule("the amount is at least 1000 taka, decline it as card testing.")

    assert rule.stop is False


def test_conflicting_decisions_are_rejected() -> None:
    with pytest.raises(RuleCompileError, match="conflicting decision"):
        _build_rule(
            "the amount is at least 1000 taka, decline it as an account takeover and "
            "hold it as mule activity."
        )


# --------------------------------------------------------------------------------------
# CONTRACT.md §4.4 — composition of conditions
# --------------------------------------------------------------------------------------


def test_top_level_conjunction_is_all_cond() -> None:
    rule = _build_rule(
        "the geo is not home and the device was changed 10 minutes ago or less, "
        "decline it as an account takeover."
    )

    assert rule.when == AllCond(
        children=(
            Leaf(fact="txn.geo_is_home", op="eq", value=False),
            Leaf(fact="f.mins_since_device_change", op="lte", value=10),
        )
    )


def test_either_or_produces_a_top_level_any_cond() -> None:
    rule = _build_rule(
        "either the amount is at least 50000 taka or the account balance is 1000 or less, "
        "decline it as card testing."
    )

    assert rule.when == AnyCond(
        children=(
            Leaf(fact="event.amount", op="gte", value=50000),
            Leaf(fact="account.balance", op="lte", value=1000),
        )
    )


def test_single_condition_is_a_bare_leaf() -> None:
    rule = _build_rule("the transaction hour is 3, decline it as card testing.")

    assert rule.when == Leaf(fact="txn.hour", op="eq", value=3)


def test_connectives_carry_no_leaf() -> None:
    rule = _build_rule(
        "Decline it as an account takeover when three things come together: "
        "the amount is at least 50000 taka, and on top of both of those the geo is not home. "
        "Once that matches, don't check any further rules."
    )

    assert rule.when == AllCond(
        children=(
            Leaf(fact="event.amount", op="gte", value=50000),
            Leaf(fact="txn.geo_is_home", op="eq", value=False),
        )
    )
    assert rule.stop is True


def test_condition_after_the_outcome_is_still_compiled() -> None:
    rule = _build_rule("Decline it as card testing if the amount is more than 10000 taka")

    assert rule.when == Leaf(fact="event.amount", op="gt", value=10000)
    assert rule.then.decision == "DECLINE"


def test_thousands_separators_are_folded() -> None:
    rule = _build_rule("the amount is at least 50,000 Taka, decline it as card testing.")

    assert rule.when == Leaf(fact="event.amount", op="gte", value=50000)


# --------------------------------------------------------------------------------------
# Ruleset payload compilation and validation (CONTRACT.md §2, §4.1)
# --------------------------------------------------------------------------------------


def _payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "version": "R-TEST",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {
                "id": "R-1",
                "priority": 10,
                "text": "the geo is not home, decline it as card testing.",
            }
        ],
    }
    payload.update(overrides)
    return payload


def test_default_clause_is_compiled() -> None:
    ruleset = compile_ruleset(
        _payload(default={"decision": "HOLD", "reason": "SOCIAL_ENGINEERING_SCAM"})
    )

    assert ruleset.default == ThenClause(
        decision="HOLD", reason="SOCIAL_ENGINEERING_SCAM", freeze=False
    )


@pytest.mark.parametrize("decision", ["ACK", "approve", "", "MAYBE"])
def test_default_decision_must_be_a_rule_decision(decision: str) -> None:
    with pytest.raises(RuleCompileError):
        compile_ruleset(_payload(default={"decision": decision, "reason": "NONE"}))


def test_default_is_required() -> None:
    payload = _payload()
    del payload["default"]

    with pytest.raises(RuleCompileError, match="default"):
        compile_ruleset(payload)


def test_version_is_required_and_a_string() -> None:
    payload = _payload()
    del payload["version"]
    with pytest.raises(RuleCompileError, match="version"):
        compile_ruleset(payload)

    with pytest.raises(RuleCompileError, match="version"):
        compile_ruleset(_payload(version=2))


def test_rules_must_be_a_list() -> None:
    with pytest.raises(RuleCompileError, match="rules"):
        compile_ruleset(_payload(rules={"id": "R-1"}))


def test_empty_rules_list_compiles() -> None:
    ruleset = compile_ruleset(_payload(rules=[]))

    assert ruleset.rules == ()


def test_ruleset_must_be_a_dict() -> None:
    with pytest.raises(RuleCompileError):
        compile_ruleset(cast(dict[str, Any], ["not", "a", "dict"]))


class _Dumpable:
    """Stand-in for the pydantic ``RulesConfig`` model (CONTRACT §2)."""

    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def model_dump(self) -> dict[str, Any]:
        return self._payload


def test_pydantic_style_payload_is_accepted() -> None:
    """The engine may hand us ``RulesConfig`` objects instead of the raw dict."""
    payload = _payload()

    ruleset = compile_ruleset(cast(dict[str, Any], _Dumpable(payload)))

    assert ruleset.version == "R-TEST"
    assert [rule.id for rule in ruleset.rules] == ["R-1"]


def test_rule_ids_and_priorities_are_preserved_for_tie_breaking() -> None:
    payload = _payload(
        rules=[
            {"id": "R-Z", "priority": 20, "text": "the geo is not home, decline it."},
            {"id": "R-A", "priority": 10, "text": "the geo is home, hold it."},
            {"id": "R-B", "priority": 10, "text": "the geo is home, approve it."},
        ]
    )

    ruleset = compile_ruleset(payload)

    assert [(rule.id, rule.priority) for rule in ruleset.rules] == [
        ("R-Z", 20),
        ("R-A", 10),
        ("R-B", 10),
    ]


def test_enabled_defaults_to_true_and_is_preserved() -> None:
    payload = _payload(
        rules=[
            {"id": "R-0", "priority": 1, "text": "the geo is home, approve it."},
            {
                "id": "R-1",
                "priority": 2,
                "enabled": False,
                "text": "the geo is not home, decline it.",
            },
        ]
    )

    ruleset = compile_ruleset(payload)

    assert [rule.enabled for rule in ruleset.rules] == [True, False]


@pytest.mark.parametrize("priority", ["10", 10.0, True, None])
def test_priority_must_be_a_strict_integer(priority: Any) -> None:
    with pytest.raises(RuleCompileError, match="priority"):
        compile_rule({"id": "R-1", "priority": priority, "text": "the geo is home, decline it."})


@pytest.mark.parametrize("rule_id", [5, None, "", ["R-1"]])
def test_rule_id_must_be_a_non_empty_string(rule_id: Any) -> None:
    with pytest.raises(RuleCompileError, match="id"):
        compile_rule({"id": rule_id, "priority": 1, "text": "the geo is home, decline it."})


@pytest.mark.parametrize("enabled", ["true", 1, 0, None])
def test_enabled_must_be_a_strict_boolean(enabled: Any) -> None:
    with pytest.raises(RuleCompileError, match="enabled"):
        compile_rule(
            {"id": "R-1", "priority": 1, "enabled": enabled, "text": "the geo is home, decline it."}
        )


@pytest.mark.parametrize("text", [None, 5, "", "   "])
def test_rule_text_must_be_a_non_empty_string(text: Any) -> None:
    with pytest.raises(RuleCompileError):
        compile_rule({"id": "R-1", "priority": 1, "text": text})


# --------------------------------------------------------------------------------------
# Fail-closed behaviour (CONTRACT.md §4: never guess)
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "the moon is made of cheese, decline it as card testing.",
        "lorem ipsum dolor sit amet, hold it.",
        "the amount is at least 50000 taka.",  # no outcome at all
        "decline it as card testing.",  # no condition at all
        "the amount is 50000 taka, decline it as card testing.",  # no comparator
        "the customer's sim was swapped around 60ish minutes ago, decline it.",
        "the account balance is, decline it.",
    ],
)
def test_unparseable_text_raises(text: str) -> None:
    with pytest.raises(RuleCompileError):
        parse_rule_text(text)


def test_unknown_count_window_raises() -> None:
    # §4.4: a window that does not exist for the family must fail to compile.
    with pytest.raises(RuleCompileError):
        parse_rule_text("3 or more cash-outs in the last 45 minutes, decline it as card testing.")


def test_unknown_count_family_raises() -> None:
    with pytest.raises(RuleCompileError):
        parse_rule_text("3 or more unicorns in the last 10 minutes, decline it as card testing.")


def test_unknown_fact_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    def build(_: re.Match[str]) -> Leaf | None:
        return Leaf(fact="moon.phase", op="eq", value=True)

    bogus = kw.ConditionTemplate(
        name="bogus", pattern=re.compile(r"the moon is made of cheese"), build=build
    )
    monkeypatch.setattr(kw, "CONDITION_TEMPLATES", (bogus,))

    with pytest.raises(RuleCompileError, match="unknown fact"):
        parse_rule_text("the moon is made of cheese, decline it as card testing.")


def test_compile_rule_wraps_errors_with_the_rule_id() -> None:
    with pytest.raises(RuleCompileError, match="R-BAD"):
        compile_rule({"id": "R-BAD", "priority": 1, "text": "the moon is cheese, decline it."})


# --------------------------------------------------------------------------------------
# Vocabulary stays in sync with CONTRACT.md §5
# --------------------------------------------------------------------------------------

CONTRACT_5_1_FACTS = frozenset(
    {
        "account.balance",
        "txn.hour",
        "txn.geo_is_home",
        "txn.amount_pct_of_monthly_avg",
        "counterparty.is_new",
        "counterparty.first_seen_days",
        "counterparty.confirmed_fraud",
        "counterparty.mins_since_beneficiary_add",
    }
)

CONTRACT_5_2_FACTS = frozenset(
    {
        "f.mins_since_device_change",
        "f.mins_since_fail",
        "f.mins_since_login",
        "f.mins_since_out",
        "f.mins_since_reset",
        "f.mins_since_sim_swap",
        "f.last_memo",
        "f.last_out_memo",
        "f.last_reset_method",
        "f.new_device",
        "f.bills_20m",
        "f.card_30m",
        "f.card_cnt_5m",
        "f.card_count_10m",
        "f.card_txn_15m",
        "f.cash_count_60m",
        "f.cashouts_10m",
        "f.dev_big_60m",
        "f.dev_fail_30m",
        "f.failed_25m",
        "f.failed_logins_20m",
        "f.failed_logins_30m",
        "f.failed_logins_45m",
        "f.failed_logins_60m",
        "f.out_cnt_60m",
        "f.out_count_10m",
        "f.out_count_15m",
        "f.out_count_20m",
        "f.out_count_25m",
        "f.out_count_30m",
        "f.small_card_10m",
        "f.cust_amt_60m",
        "f.out_new_sum_90m",
        "f.out_sum_15m",
        "f.out_sum_30m",
        "f.out_sum_60m",
        "f.out_sum_90m",
        "f.out_sum_30m_inc",
        "f.card_max_30m",
        "f.card_max_120m",
        "f.cash_max_45m",
        "f.tr_max_60m",
        "f.agents_90m",
        "f.cp_senders_30m",
        "f.dev_people_60m",
        "f.devices_60m",
        "f.payers_60m",
        "f.senders_15m",
        "f.senders_to_cp_60m",
    }
)


def test_known_facts_matches_the_contract_registry() -> None:
    expected = CONTRACT_5_1_FACTS | CONTRACT_5_2_FACTS | {"event.amount"}

    assert expected == kw.KNOWN_FACTS


def test_every_count_family_fact_is_a_known_fact() -> None:
    facts = {fact for family in kw.COUNT_PHRASE_FAMILIES for fact in family.windows.values()}

    assert facts <= kw.KNOWN_FACTS


def test_operator_and_reason_vocabulary_matches_the_contract() -> None:
    expected_operators = {
        "eq",
        "neq",
        "gt",
        "gte",
        "lt",
        "lte",
        "in",
        "not_in",
        "contains_any",
        "is_missing",
    }
    expected_reasons = {
        "NONE",
        "ACCOUNT_TAKEOVER",
        "MULE_ACTIVITY",
        "SOCIAL_ENGINEERING_SCAM",
        "CARD_TESTING",
        "DORMANT_REACTIVATION",
    }
    expected_decisions = {"APPROVE", "HOLD", "DECLINE"}

    assert expected_operators == kw.OPERATORS
    assert expected_reasons == kw.REASON_CODES
    assert expected_decisions == kw.DECISIONS


def test_normalize_folds_case_punctuation_and_whitespace() -> None:
    assert kw.normalize("The  Customer\u2019s SIM   was swapped \u2013 60 minutes") == (
        "the customer's sim was swapped - 60 minutes"
    )
    assert kw.normalize("\u201cinvest bonus\u201d") == '"invest bonus"'
    assert kw.normalize("50,000 Taka") == "50000 taka"
