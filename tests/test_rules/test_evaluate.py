"""Tests for the compiled-AST evaluator (CONTRACT.md §4.1–§4.3)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.models.envelope import BaseEvent
from app.models.rules_ast import (
    AllCond,
    AnyCond,
    CompiledRule,
    Cond,
    FactValue,
    Leaf,
    NotCond,
    RuleSet,
    ThenClause,
)
from app.rules.evaluate import EvalResult, evaluate

DHAKA = timezone(timedelta(hours=6))


# --- fixtures / helpers -----------------------------------------------------


def _event() -> BaseEvent:
    return BaseEvent(
        session_id="S-TEST",
        seq=6,
        type="TRANSFER",
        ts=datetime(2026, 12, 10, 23, 20, tzinfo=DHAKA),
        received_at=datetime(2026, 12, 10, 23, 20, tzinfo=DHAKA),
    )


def _then(
    decision: str = "DECLINE",
    reason: str = "ACCOUNT_TAKEOVER",
    freeze: bool = False,
) -> ThenClause:
    return ThenClause(decision=decision, reason=reason, freeze=freeze)


def _rule(
    rule_id: str = "R-1",
    when: Cond | None = None,
    *,
    priority: int = 10,
    decision: str = "DECLINE",
    reason: str = "ACCOUNT_TAKEOVER",
    freeze: bool = False,
    stop: bool = False,
    enabled: bool = True,
) -> CompiledRule:
    if when is None:
        when = Leaf("f.never", "eq", 1)
    return CompiledRule(
        id=rule_id,
        priority=priority,
        enabled=enabled,
        when=when,
        then=_then(decision, reason, freeze),
        stop=stop,
    )


def _ruleset(rules: list[CompiledRule], default: ThenClause | None = None) -> RuleSet:
    if default is None:
        default = _then("APPROVE", "NONE")
    return RuleSet(version="R-TEST", default=default, rules=tuple(rules))


def _run(rules: list[CompiledRule], facts: dict[str, FactValue]) -> EvalResult:
    return evaluate(_ruleset(rules), facts, _event())


def _matched(rules: list[CompiledRule], facts: dict[str, FactValue]) -> list[str]:
    return _run(rules, facts).matched_rules


def _leaf_matches(op: str, value: FactValue, facts: dict[str, FactValue]) -> bool:
    return _matched([_rule(when=Leaf("f.x", op, value))], facts) == ["R-1"]


def _fact(value: FactValue) -> dict[str, FactValue]:
    return {"f.x": value}


# --- eq / neq ---------------------------------------------------------------


def test_eq_matches_same_class_value() -> None:
    assert _leaf_matches("eq", "NPSB", _fact("NPSB")) is True
    assert _leaf_matches("eq", 42, _fact(42)) is True
    assert _leaf_matches("eq", 4.5, _fact(4.5)) is True
    assert _leaf_matches("eq", True, _fact(True)) is True
    assert _leaf_matches("eq", False, _fact(False)) is True


def test_eq_rejects_different_value() -> None:
    assert _leaf_matches("eq", "NPSB", _fact("BEFTN")) is False
    assert _leaf_matches("eq", 42, _fact(41)) is False


def test_eq_compares_int_and_float_numerically() -> None:
    assert _leaf_matches("eq", 1, _fact(1.0)) is True
    assert _leaf_matches("eq", 1.0, _fact(1)) is True
    assert _leaf_matches("neq", 1, _fact(1.0)) is False


def test_bool_is_never_equal_to_int() -> None:
    # CONTRACT §4.3: bool is its own type class, for every operator.
    assert _leaf_matches("eq", 1, _fact(True)) is False
    assert _leaf_matches("eq", True, _fact(1)) is False
    assert _leaf_matches("eq", 0, _fact(False)) is False
    assert _leaf_matches("neq", 1, _fact(True)) is False
    assert _leaf_matches("neq", True, _fact(1)) is False
    assert _leaf_matches("in", [1], _fact(True)) is False
    assert _leaf_matches("not_in", [1], _fact(True)) is False


def test_eq_is_false_for_missing_and_null_facts() -> None:
    assert _leaf_matches("eq", 1, {}) is False
    assert _leaf_matches("eq", 1, _fact(None)) is False


def test_eq_is_false_for_mismatched_types() -> None:
    assert _leaf_matches("eq", 1, _fact("1")) is False
    assert _leaf_matches("eq", "1", _fact(1)) is False
    assert _leaf_matches("eq", None, _fact(1)) is False


def test_neq_matches_only_comparable_unequal_values() -> None:
    assert _leaf_matches("neq", 5, _fact(5)) is False
    assert _leaf_matches("neq", 5, _fact(6)) is True
    assert _leaf_matches("neq", "a", _fact("b")) is True


def test_neq_is_false_for_missing_null_and_mismatched_types() -> None:
    assert _leaf_matches("neq", 5, {}) is False
    assert _leaf_matches("neq", 5, _fact(None)) is False
    assert _leaf_matches("neq", 5, _fact("6")) is False
    assert _leaf_matches("neq", 5, _fact(True)) is False


def test_not_flips_missing_neq_and_not_in_to_true() -> None:
    assert _matched([_rule(when=NotCond(Leaf("f.x", "neq", 5)))], {}) == ["R-1"]
    assert _matched([_rule(when=NotCond(Leaf("f.x", "not_in", [5])))], {}) == ["R-1"]
    assert _matched([_rule(when=NotCond(Leaf("f.x", "eq", 5)))], {}) == ["R-1"]
    # ...but a present, comparable, matching leaf stays false under not.
    assert _matched([_rule(when=NotCond(Leaf("f.x", "eq", 5)))], _fact(5)) == []


# --- gt / gte / lt / lte ----------------------------------------------------


def test_ordering_operators_use_numeric_bounds_inclusive_and_exclusive() -> None:
    assert _leaf_matches("gt", 10, _fact(11)) is True
    assert _leaf_matches("gt", 10, _fact(10)) is False
    assert _leaf_matches("gte", 10, _fact(10)) is True
    assert _leaf_matches("gte", 10, _fact(9)) is False
    assert _leaf_matches("lt", 10, _fact(9)) is True
    assert _leaf_matches("lt", 10, _fact(10)) is False
    assert _leaf_matches("lte", 10, _fact(10)) is True
    assert _leaf_matches("lte", 10, _fact(11)) is False
    assert _leaf_matches("gte", 0, _fact(0)) is True


def test_ordering_compares_int_and_float_numerically() -> None:
    assert _leaf_matches("gte", 60, _fact(60.0)) is True
    assert _leaf_matches("lte", 60.5, _fact(60)) is True
    assert _leaf_matches("gt", 1.5, _fact(2)) is True


def test_ordering_never_treats_bool_or_str_as_numeric() -> None:
    assert _leaf_matches("gte", 0, _fact(True)) is False
    assert _leaf_matches("lte", 5, _fact(False)) is False
    assert _leaf_matches("gt", True, _fact(1)) is False
    assert _leaf_matches("gte", 5, _fact("5")) is False
    assert _leaf_matches("lt", "5", _fact(1)) is False


def test_ordering_is_false_for_missing_and_null_facts() -> None:
    assert _leaf_matches("gte", 0, {}) is False
    assert _leaf_matches("lte", 100, _fact(None)) is False


# --- in / not_in ------------------------------------------------------------


def test_in_and_not_in_are_type_strict_membership_tests() -> None:
    assert _leaf_matches("in", ["NPSB", "BEFTN"], _fact("NPSB")) is True
    assert _leaf_matches("in", ["NPSB", "BEFTN"], _fact("RTGS")) is False
    assert _leaf_matches("not_in", ["NPSB", "BEFTN"], _fact("RTGS")) is True
    assert _leaf_matches("not_in", ["NPSB", "BEFTN"], _fact("NPSB")) is False
    assert _leaf_matches("in", [22, 23, 0, 1], _fact(23)) is True
    assert _leaf_matches("not_in", [22, 23], _fact(1)) is True
    assert _leaf_matches("in", [5.0], _fact(5)) is True


def test_in_requires_a_list_value() -> None:
    # A bare string is not a JSON array: fail closed, for both operators.
    assert _leaf_matches("in", "NPSB", _fact("NPSB")) is False
    assert _leaf_matches("not_in", "NPSB", _fact("NPSB")) is False
    assert _leaf_matches("in", 5, _fact(5)) is False


def test_in_and_not_in_are_false_for_missing_null_and_mismatched_types() -> None:
    assert _leaf_matches("in", [5], {}) is False
    assert _leaf_matches("not_in", [5], {}) is False
    assert _leaf_matches("in", [5], _fact(None)) is False
    assert _leaf_matches("not_in", [5], _fact(None)) is False
    assert _leaf_matches("in", [5], _fact("5")) is False
    assert _leaf_matches("not_in", [5], _fact("5")) is False
    assert _leaf_matches("in", ["a"], _fact(1)) is False
    assert _leaf_matches("not_in", ["a"], _fact(1)) is False


# --- contains_any -----------------------------------------------------------


def test_contains_any_is_case_insensitive_substring_search() -> None:
    assert _leaf_matches("contains_any", ["fraud"], _fact("Confirmed FRAUD")) is True
    assert _leaf_matches("contains_any", ["CASH", "agent"], _fact("mfs cashout")) is True
    assert _leaf_matches("contains_any", ["zzz"], _fact("mfs cashout")) is False


def test_contains_any_normalizes_unicode_to_nfc() -> None:
    composed = "Caf\u00e9 de Dhaka"
    decomposed = "cafe\u0301"
    assert _leaf_matches("contains_any", [decomposed], _fact(composed)) is True
    assert _leaf_matches("contains_any", ["CAF\u00c9"], _fact("cafe\u0301 royale")) is True


def test_contains_any_requires_a_string_fact_and_a_list_value() -> None:
    assert _leaf_matches("contains_any", ["1"], _fact(1)) is False
    assert _leaf_matches("contains_any", ["true"], _fact(True)) is False
    assert _leaf_matches("contains_any", ["a"], {}) is False
    assert _leaf_matches("contains_any", ["a"], _fact(None)) is False
    assert _leaf_matches("contains_any", "abc", _fact("abc")) is False


# --- is_missing -------------------------------------------------------------


def test_is_missing_is_true_only_for_absent_or_null_facts() -> None:
    assert _leaf_matches("is_missing", None, {}) is True
    assert _leaf_matches("is_missing", None, _fact(None)) is True
    assert _leaf_matches("is_missing", None, _fact(0)) is False
    assert _leaf_matches("is_missing", None, _fact(False)) is False
    assert _leaf_matches("is_missing", None, _fact("")) is False
    assert _leaf_matches("is_missing", None, _fact([])) is False


def test_is_missing_ignores_its_operand_and_flips_under_not() -> None:
    assert _leaf_matches("is_missing", "anything", {}) is True
    assert _matched([_rule(when=NotCond(Leaf("f.x", "is_missing")))], _fact(0)) == ["R-1"]
    assert _matched([_rule(when=NotCond(Leaf("f.x", "is_missing")))], {}) == []


# --- composite conditions ---------------------------------------------------


def test_all_requires_every_child() -> None:
    cond = AllCond((Leaf("f.a", "gte", 1), Leaf("f.b", "eq", True)))
    assert _matched([_rule(when=cond)], {"f.a": 1, "f.b": True}) == ["R-1"]
    assert _matched([_rule(when=cond)], {"f.a": 1, "f.b": False}) == []


def test_any_requires_one_child_and_nests_inside_all() -> None:
    cond = AllCond(
        (
            Leaf("f.mins_since_sim_swap", "lte", 60),
            Leaf("counterparty.is_new", "eq", True),
            AnyCond(
                (
                    Leaf("event.amount", "gte", 50_000),
                    Leaf("f.out_count_10m", "gte", 1),
                )
            ),
        )
    )
    rules = [_rule(when=cond)]
    base: dict[str, FactValue] = {
        "f.mins_since_sim_swap": 15,
        "counterparty.is_new": True,
        "event.amount": 15_000,
        "f.out_count_10m": 0,
    }
    assert _matched(rules, base) == []

    base["f.out_count_10m"] = 1
    assert _matched(rules, base) == ["R-1"]


def test_not_nests_around_composites() -> None:
    cond = NotCond(AllCond((Leaf("f.a", "eq", 1), Leaf("f.b", "eq", 2))))
    assert _matched([_rule(when=cond)], {"f.a": 1, "f.b": 3}) == ["R-1"]
    assert _matched([_rule(when=cond)], {"f.a": 1, "f.b": 2}) == []


def test_any_short_circuits_after_first_true_child() -> None:
    reads: list[str] = []
    cond = AnyCond((Leaf("f.a", "eq", 1), Leaf("f.b", "eq", 1)))
    facts: dict[str, FactValue] = {"f.a": 1, "f.b": 1}
    result = evaluate(_ruleset([_rule(when=cond)]), facts, _event(), read_facts=reads)
    assert result.matched_rules == ["R-1"]
    assert reads == ["f.a"]


def test_all_short_circuits_after_first_false_child() -> None:
    reads: list[str] = []
    cond = AllCond((Leaf("f.a", "eq", 1), Leaf("f.b", "eq", 1)))
    facts: dict[str, FactValue] = {"f.a": 0, "f.b": 1}
    result = evaluate(_ruleset([_rule(when=cond)]), facts, _event(), read_facts=reads)
    assert result.matched_rules == []
    assert reads == ["f.a"]


def test_read_facts_records_first_read_order_without_duplicates() -> None:
    reads: list[str] = []
    cond = AllCond(
        (
            Leaf("f.a", "gte", 1),
            Leaf("f.b", "gte", 1),
            Leaf("f.a", "lte", 10),
            NotCond(Leaf("f.c", "is_missing")),
        )
    )
    facts: dict[str, FactValue] = {"f.a": 5, "f.b": 5, "f.c": 1}
    result = evaluate(_ruleset([_rule(when=cond)]), facts, _event(), read_facts=reads)
    assert result.matched_rules == ["R-1"]
    assert reads == ["f.a", "f.b", "f.c"]


# --- rule ordering, stop, default ------------------------------------------


def test_rules_are_evaluated_by_priority_then_id_and_accumulate() -> None:
    always = Leaf("f.x", "gte", 1)
    rules = [
        _rule("R-Z", priority=30, when=always, decision="APPROVE", reason="NONE"),
        _rule("R-B", priority=10, when=always, decision="HOLD", reason="MULE_ACTIVITY"),
        _rule("R-A", priority=10, when=always, decision="HOLD", reason="CARD_TESTING"),
        _rule("R-C", priority=20, when=always, decision="DECLINE", reason="ACCOUNT_TAKEOVER"),
    ]
    result = _run(rules, {"f.x": 1})
    assert result.matched_rules == ["R-A", "R-B", "R-C", "R-Z"]
    # Strictest decision wins: DECLINE > HOLD > APPROVE.
    assert result.decision == "DECLINE"
    # reason_codes hold reasons of matched rules whose decision is the winning one.
    assert result.reason_codes == ["ACCOUNT_TAKEOVER"]
    assert result.winning_rule == "R-C"


def test_priority_beats_declaration_order() -> None:
    matching = Leaf("f.x", "gte", 1)
    rules = [
        _rule("R-LOW", priority=50, when=matching, decision="APPROVE", reason="NONE"),
        _rule("R-HIGH", priority=1, when=matching, decision="DECLINE", reason="MULE_ACTIVITY"),
    ]
    result = _run(rules, {"f.x": 1})
    assert result.matched_rules == ["R-HIGH", "R-LOW"]
    assert result.decision == "DECLINE"
    assert result.reason_codes == ["MULE_ACTIVITY"]


def test_disabled_rules_are_ignored_even_when_they_would_match() -> None:
    matching = Leaf("f.x", "gte", 1)
    rules = [
        _rule("R-OFF", priority=1, when=Leaf("f.x", "gte", 0), enabled=False),
        _rule("R-ON", priority=2, when=matching, decision="HOLD", reason="CARD_TESTING"),
    ]
    result = _run(rules, {"f.x": 1})
    assert result.matched_rules == ["R-ON"]
    assert result.decision == "HOLD"
    assert result.reason_codes == ["CARD_TESTING"]


def test_stop_halts_further_evaluation() -> None:
    rules = [
        _rule("R-1", priority=10, when=Leaf("f.x", "gte", 1), stop=True),
        _rule("R-2", priority=20, when=Leaf("f.x", "gte", 1), decision="APPROVE", reason="NONE"),
    ]
    result = _run(rules, {"f.x": 1})
    assert result.matched_rules == ["R-1"]
    assert result.decision == "DECLINE"
    assert result.reason_codes == ["ACCOUNT_TAKEOVER"]


def test_stop_false_keeps_checking_and_strictest_match_wins() -> None:
    matching = Leaf("f.x", "gte", 1)
    matching_two = Leaf("f.x", "gte", 2)
    rules = [
        _rule("R-1", priority=10, when=matching, decision="HOLD", reason="MULE_ACTIVITY"),
        _rule("R-2", priority=20, when=matching_two, decision="DECLINE", reason="CARD_TESTING"),
    ]
    result = _run(rules, {"f.x": 2})
    assert result.matched_rules == ["R-1", "R-2"]
    assert result.decision == "DECLINE"
    assert result.reason_codes == ["CARD_TESTING"]


def test_default_is_used_when_no_rule_matches() -> None:
    rules = [_rule("R-1", when=Leaf("f.x", "gte", 100), decision="DECLINE")]
    result = evaluate(
        _ruleset(rules, _then("HOLD", "DORMANT_REACTIVATION")),
        {"f.x": 1},
        _event(),
    )
    assert result.matched_rules == []
    assert result.decision == "HOLD"
    assert result.reason_codes == ["DORMANT_REACTIVATION"]
    assert result.freeze is False
    assert result.winning_rule is None


def test_default_freeze_is_never_reported_as_a_freeze_action() -> None:
    rules = [_rule("R-1", when=Leaf("f.x", "gte", 100), freeze=True)]
    result = evaluate(
        _ruleset(rules, _then("DECLINE", "ACCOUNT_TAKEOVER", freeze=True)),
        {"f.x": 1},
        _event(),
    )
    assert result.matched_rules == []
    assert result.decision == "DECLINE"
    assert result.freeze is False


def test_unknown_operator_never_matches() -> None:
    assert _leaf_matches("matches_regex", "a", _fact("a")) is False


# --- freeze detection -------------------------------------------------------


def test_freeze_true_for_matched_decline_with_freeze() -> None:
    rules = [_rule("R-1", when=Leaf("f.x", "gte", 1), freeze=True)]
    result = _run(rules, {"f.x": 1})
    assert result.decision == "DECLINE"
    assert result.freeze is True


def test_freeze_false_for_decline_without_freeze() -> None:
    rules = [_rule("R-1", when=Leaf("f.x", "gte", 1), freeze=False)]
    result = _run(rules, {"f.x": 1})
    assert result.decision == "DECLINE"
    assert result.freeze is False


def test_freeze_false_for_non_decline_decision_even_with_freeze_flag() -> None:
    rules = [_rule("R-1", when=Leaf("f.x", "gte", 1), decision="HOLD", freeze=True)]
    result = _run(rules, {"f.x": 1})
    assert result.decision == "HOLD"
    assert result.freeze is False

    approve = [_rule("R-1", when=Leaf("f.x", "gte", 1), decision="APPROVE", freeze=True)]
    assert _run(approve, {"f.x": 1}).freeze is False


def test_freeze_stays_true_when_strictest_decision_is_decline() -> None:
    # CONTRACT §3 step 5: the flag tracks matched DECLINE+freeze rules; the
    # engine only turns it into a FREEZE action when the *final* decision is
    # DECLINE. Strictest wins, so a matched DECLINE rule beats a matched APPROVE.
    rules = [
        _rule("R-1", priority=10, when=Leaf("f.x", "gte", 1), freeze=True),
        _rule("R-2", priority=20, when=Leaf("f.x", "gte", 2), decision="APPROVE", reason="NONE"),
    ]
    result = _run(rules, {"f.x": 2})
    assert result.matched_rules == ["R-1", "R-2"]
    assert result.decision == "DECLINE"
    assert result.reason_codes == ["ACCOUNT_TAKEOVER"]
    assert result.freeze is True


def test_freeze_ignores_unmatched_decline_rules() -> None:
    no_match = Leaf("f.x", "gte", 100)
    matching = Leaf("f.x", "gte", 1)
    rules = [
        _rule("R-1", priority=10, when=no_match, freeze=True),
        _rule("R-2", priority=20, when=matching, decision="HOLD", reason="MULE_ACTIVITY"),
    ]
    result = _run(rules, {"f.x": 1})
    assert result.matched_rules == ["R-2"]
    assert result.freeze is False
