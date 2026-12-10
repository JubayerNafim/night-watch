"""Fact registry and per-event fact collection (CONTRACT §5, §3 step 7).

``FACT`` merges the eight built-in facts (§5.1) with the time-windowed ``f.*`` features
(§5.2). ``collect_fact_names`` reproduces the response ``facts`` key set: every leaf fact
referenced by an *enabled* rule, in rule-evaluation order (priority ascending, then rule id
ASCII), deduplicated in first-read order. ``compute_facts`` evaluates exactly those names
and reports names with no registered function as ``None`` (missing), so an unknown fact in
a rule can never crash the request.

Note: rule leaves may also name synthetic event pseudo-facts (``event.amount``,
``event.geo``, ...). Those are collected like any other leaf name and come back as ``None``
from ``compute_facts`` -- they are resolved from the event itself, not from ``FACT`` -- and
the response ``facts``/``explanation`` carry only registered built-in and ``f.*`` facts
(the Night 0 golden body drops ``event.amount`` from its recorded ``facts``).
"""

from __future__ import annotations

from datetime import datetime

from app.facts.builtin import BUILTIN_FACTS
from app.facts.types import FactContext, FactFn, FactValue
from app.facts.windows import WINDOW_FACTS
from app.models.envelope import BaseEvent
from app.models.rules_ast import AllCond, AnyCond, CompiledRule, Cond, Leaf, RuleSet
from app.models.state_types import SessionState

__all__ = ["FACT", "collect_fact_names", "compute_facts"]

FACT: dict[str, FactFn] = {**BUILTIN_FACTS, **WINDOW_FACTS}


def _rules_in_evaluation_order(ruleset: RuleSet) -> list[CompiledRule]:
    """Enabled rules in engine order: priority ascending, then id ascending (CONTRACT §3.3)."""
    return sorted(
        (rule for rule in ruleset.rules if rule.enabled),
        key=lambda rule: (rule.priority, rule.id),
    )


def _collect(condition: Cond, names: list[str], seen: set[str]) -> None:
    """Depth-first, left-to-right walk over the condition tree (``all``/``any``/``not``)."""
    if isinstance(condition, Leaf):
        if condition.fact not in seen:
            seen.add(condition.fact)
            names.append(condition.fact)
    elif isinstance(condition, (AllCond, AnyCond)):
        for child in condition.children:
            _collect(child, names, seen)
    else:
        _collect(condition.child, names, seen)


def collect_fact_names(ruleset: RuleSet) -> list[str]:
    """Fact names referenced by enabled rules, in first-read evaluation order."""
    names: list[str] = []
    seen: set[str] = set()
    for rule in _rules_in_evaluation_order(ruleset):
        _collect(rule.when, names, seen)
    return names


def _evaluate(name: str, context: FactContext) -> FactValue:
    """Compute one fact; unregistered names and failing functions read as missing."""
    fact_fn = FACT.get(name)
    if fact_fn is None:
        return None
    try:
        return fact_fn(context)
    except Exception:
        # Fail closed: an unexpected error yields a missing fact (never matches), not a 500.
        return None


def compute_facts(
    session: SessionState,
    event: BaseEvent,
    ruleset: RuleSet,
    now: datetime,
) -> dict[str, FactValue]:
    """Values for exactly the facts ``collect_fact_names`` reports, in the same order."""
    context = FactContext(event=event, session=session, now=now)
    return {name: _evaluate(name, context) for name in collect_fact_names(ruleset)}
