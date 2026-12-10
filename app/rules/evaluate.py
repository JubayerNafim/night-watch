"""Compiled-AST evaluation for the Night Watch rule engine (CONTRACT.md §4.1–§4.3).

The evaluator is deliberately pure: every fact value is pre-computed by the fact
engine (§5) and handed in through ``facts``.  ``evaluate`` never derives a fact
from the event itself, so a fact the caller did not supply is simply "missing"
and its leaf is ``false`` (fail closed, §4.3).
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from typing import Any, TypeGuard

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


@dataclass
class EvalResult:
    """Outcome of rule evaluation (CONTRACT.md §3 step 3, consumed by step 5).

    ``decision`` is the *strictest* decision among the matched rules
    (``DECLINE`` > ``HOLD`` > ``APPROVE``); when nothing matches it is the
    ruleset default. ``reason_codes`` holds the reasons of the matched rules
    whose decision equals the winning decision, in evaluation order and without
    duplicates. ``freeze`` is true iff at least one *matched* rule carried
    ``then.decision == "DECLINE"`` together with ``then.freeze == true`` — the
    engine only turns it into a FREEZE action when the final decision is
    ``DECLINE`` as well. ``winning_rule`` is the last matched rule id whose
    decision is the winning decision (``None`` on the default path).
    """

    matched_rules: list[str]
    decision: str
    reason_codes: list[str]
    freeze: bool
    winning_rule: str | None = None


#: Decision strength, highest wins (CONTRACT §3 step 3 clarification).
_DECISION_STRENGTH: dict[str, int] = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


def _strictest(left: str, right: str) -> str:
    """Return the stricter of two rule decisions (``DECLINE`` > ``HOLD`` > ``APPROVE``)."""
    return left if _DECISION_STRENGTH.get(left, 0) >= _DECISION_STRENGTH.get(right, 0) else right


def evaluate(
    ruleset: RuleSet,
    facts: dict[str, FactValue],
    event: BaseEvent,
    *,
    read_facts: list[str] | None = None,
) -> EvalResult:
    """Evaluate ``ruleset`` against ``facts`` (CONTRACT.md §3 step 3).

    Enabled rules are visited in ``(priority asc, id asc ASCII)`` order and each
    ``when`` condition is evaluated in order.  Every matching rule appends its id
    to ``matched_rules``; a matching rule with ``stop: true`` halts evaluation.

    The final decision is the strictest decision among the matched rules
    (``DECLINE`` > ``HOLD`` > ``APPROVE``), or ``ruleset.default`` when nothing
    matched. ``reason_codes`` are the reasons of the matched rules whose decision
    is the winning one, in evaluation order, deduplicated.

    ``event`` is part of the pinned entry point but is not consulted here: all
    fact computation, including ``event.*`` facts, belongs to the fact engine
    (§5).  ``read_facts`` is an optional out-parameter that receives each fact
    name the first time a leaf reads it, in evaluation order, which is the order
    §3 step 7 needs for the response ``facts`` object.
    """
    del event  # facts are pre-computed (§5); see docstring.

    ordered: list[CompiledRule] = sorted(
        (rule for rule in ruleset.rules if rule.enabled),
        key=lambda rule: (rule.priority, rule.id),
    )

    matched_rules: list[str] = []
    matched_thens: list[tuple[str, ThenClause]] = []
    freeze = False

    for rule in ordered:
        if not _matches(rule.when, facts, read_facts):
            continue
        matched_rules.append(rule.id)
        matched_thens.append((rule.id, rule.then))
        if rule.then.decision == "DECLINE" and rule.then.freeze:
            freeze = True
        if rule.stop:
            break

    if not matched_rules:
        default = ruleset.default
        return EvalResult(
            matched_rules=[],
            decision=default.decision,
            reason_codes=[default.reason],
            freeze=False,
            winning_rule=None,
        )

    winning_decision = matched_thens[0][1].decision
    for _, then in matched_thens[1:]:
        winning_decision = _strictest(winning_decision, then.decision)

    reason_codes: list[str] = []
    winning_rule: str | None = None
    for rule_id, then in matched_thens:
        if then.decision == winning_decision:
            if then.reason not in reason_codes:
                reason_codes.append(then.reason)
            winning_rule = rule_id

    return EvalResult(
        matched_rules=matched_rules,
        decision=winning_decision,
        reason_codes=reason_codes,
        freeze=freeze,
        winning_rule=winning_rule,
    )


def _matches(cond: Cond, facts: dict[str, FactValue], read_facts: list[str] | None) -> bool:
    """Evaluate one condition node with short-circuiting."""
    if isinstance(cond, Leaf):
        return _matches_leaf(cond, facts, read_facts)
    if isinstance(cond, AllCond):
        return all(_matches(child, facts, read_facts) for child in cond.children)
    if isinstance(cond, AnyCond):
        return any(_matches(child, facts, read_facts) for child in cond.children)
    if isinstance(cond, NotCond):
        return not _matches(cond.child, facts, read_facts)
    return False


def _matches_leaf(leaf: Leaf, facts: dict[str, FactValue], read_facts: list[str] | None) -> bool:
    """Evaluate one leaf; missing/null/type-mismatched facts are never a match."""
    name = leaf.fact
    if read_facts is not None and name not in read_facts:
        read_facts.append(name)

    op = leaf.op
    if name not in facts:
        return op == "is_missing"

    value = facts[name]
    if op == "is_missing":
        return value is None
    if value is None:
        return False

    if op in ("eq", "neq"):
        equal = _strict_equal(value, leaf.value)
        if equal is None:
            return False
        return equal if op == "eq" else not equal

    if op in ("gt", "gte", "lt", "lte"):
        return _matches_ordering(op, value, leaf.value)

    if op in ("in", "not_in"):
        return _matches_membership(op, value, leaf.value)

    if op == "contains_any":
        return _matches_contains_any(value, leaf.value)

    return False


def _is_number(value: object) -> TypeGuard[int | float]:
    """True for JSON numbers only — booleans are never numeric (§4.3)."""
    return type(value) is int or type(value) is float


def _strict_equal(left: object, right: object) -> bool | None:
    """Type-class-strict equality; ``None`` means the values are not comparable.

    ``bool`` is its own class (``True != 1``), ``int``/``float`` compare
    numerically, ``str`` only with ``str``, ``list`` only with ``list``.
    """
    if type(left) is bool and type(right) is bool:
        return left == right
    if _is_number(left) and _is_number(right):
        return left == right
    if type(left) is str and type(right) is str:
        return left == right
    if type(left) is list and type(right) is list:
        return _strict_list_equal(left, right)
    return None


def _strict_list_equal(left: list[Any], right: list[Any]) -> bool:
    if len(left) != len(right):
        return False
    return all(_strict_equal(a, b) is True for a, b in zip(left, right, strict=True))


def _matches_ordering(op: str, value: object, bound: FactValue) -> bool:
    """``gt``/``gte``/``lt``/``lte``: both sides must be numeric (§4.3)."""
    if not _is_number(value) or not _is_number(bound):
        return False
    if op == "gt":
        return value > bound
    if op == "gte":
        return value >= bound
    if op == "lt":
        return value < bound
    return value <= bound


def _matches_membership(op: str, value: FactValue, candidates: FactValue) -> bool:
    """``in``/``not_in``: type-strict membership in a JSON list (§4.2, §4.3).

    A list whose elements are all of a different type class than the fact is a
    type mismatch, so both ``in`` and ``not_in`` are ``false`` (§4.3).
    """
    if type(candidates) is not list:
        return False
    comparable = [item for item in candidates if _strict_equal(value, item) is not None]
    if not comparable:
        return False
    member = any(_strict_equal(value, item) is True for item in comparable)
    return member if op == "in" else not member


def _matches_contains_any(value: FactValue, needles: FactValue) -> bool:
    """``contains_any``: case-insensitive, NFC-normalized substring search (§4.2)."""
    if type(value) is not str or type(needles) is not list:
        return False
    haystack = unicodedata.normalize("NFC", value).lower()
    return any(
        unicodedata.normalize("NFC", needle).lower() in haystack
        for needle in needles
        if type(needle) is str
    )
