"""English fraud-rule compiler: rule text -> frozen AST (CONTRACT.md §4).

The compiler is intentionally conservative: **anything it cannot map exactly onto a
CONTRACT.md §4.4 template raises** :class:`RuleCompileError` instead of guessing.  The
caller turns that into ``422 COMPILATION_FAILED``.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from typing import Any, cast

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


class RuleCompileError(Exception):
    """Raised when rule text or a ruleset payload cannot be compiled."""


# --------------------------------------------------------------------------------------
# Clause splitting helpers
# --------------------------------------------------------------------------------------

_SENTENCE_SEP = re.compile(r"[.!?](?=\s|$)")
_CLAUSE_SEP = re.compile(r"[,;]|\band\b|\bplus\b")
_DISJUNCTION_SEP = re.compile(r"\bor\b")
#: "one of 9, 10 or 11" is a single list, never a conjunction/disjunction.
_ONE_OF_LIST = re.compile(r"\bone of\b(?P<items>(?:\s*(?:,|and|or)?\s*\d{1,2})+)")
_COMPARATOR_TAILS = (" more", " less", " fewer", " equal", " greater", " above", " below")


def _opens_quote(text: str, index: int) -> bool:
    """Quotes start a literal; apostrophes inside words ("customer's") do not."""
    char = text[index]
    if char == '"':
        return True
    if char != "'":
        return False
    previous = text[index - 1] if index else " "
    following = text[index + 1] if index + 1 < len(text) else " "
    return not previous.isalnum() and not following.isspace()


def _masked(text: str) -> list[bool]:
    """Mark characters that no splitter may cut through: quotes, parentheses, "one of" lists."""
    masked = [False] * len(text)
    depth = 0
    quote = ""
    for index, char in enumerate(text):
        if quote:
            masked[index] = True
            if char == quote and not (index + 1 < len(text) and text[index + 1].isalnum()):
                quote = ""
            continue
        if _opens_quote(text, index):
            quote = char
            masked[index] = True
            continue
        if char == "(":
            depth += 1
            masked[index] = True
            continue
        if char == ")":
            depth = max(0, depth - 1)
            masked[index] = True
            continue
        if depth > 0:
            masked[index] = True
    for match in _ONE_OF_LIST.finditer(text):
        for index in range(match.start("items"), match.end("items")):
            masked[index] = True
    return masked


def _split_top_level(
    text: str,
    separator: re.Pattern[str],
    skip: Callable[[str, re.Match[str]], bool] | None = None,
) -> list[str]:
    """Split on ``separator`` outside quotes/parentheses/"one of" lists."""
    masked = _masked(text)
    parts: list[str] = []
    cursor = 0
    for match in separator.finditer(text):
        if any(masked[index] for index in range(match.start(), match.end())):
            continue
        if skip is not None and skip(text, match):
            continue
        parts.append(text[cursor : match.start()])
        cursor = match.end()
    parts.append(text[cursor:])
    return parts


def _skip_comparator_or(text: str, match: re.Match[str]) -> bool:
    """``or more``/``or less`` are comparators, not disjunctions."""
    return text[match.end() : match.end() + 9].startswith(_COMPARATOR_TAILS)


def _remove_spans(text: str, spans: Iterable[tuple[int, int]]) -> str:
    """Blank out outcome phrases, leaving commas in their place so clauses stay split."""
    chars = list(text)
    for start, end in spans:
        for index in range(start, end):
            chars[index] = ","
    return "".join(chars)


# --------------------------------------------------------------------------------------
# Outcome parsing (CONTRACT.md §4.5)
# --------------------------------------------------------------------------------------

_Match = tuple[int, int, str, Any]


def _outcome_matches(text: str) -> list[_Match]:
    found: list[_Match] = []
    for pattern, decision in kw.DECISION_PHRASES:
        found.extend((m.start(), m.end(), "decision", decision) for m in pattern.finditer(text))
    for pattern, reason in kw.REASON_PHRASES:
        found.extend((m.start(), m.end(), "reason", reason) for m in pattern.finditer(text))
    for pattern in kw.FREEZE_PHRASES:
        found.extend((m.start(), m.end(), "freeze", True) for m in pattern.finditer(text))
    for pattern, stop in kw.STOP_PHRASES:
        found.extend((m.start(), m.end(), "stop", stop) for m in pattern.finditer(text))
    found.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    return found


def _select_non_overlapping(matches: Iterable[_Match]) -> list[_Match]:
    selected: list[_Match] = []
    for match in matches:
        start, end = match[0], match[1]
        if any(not (end <= kept[0] or start >= kept[1]) for kept in selected):
            continue
        selected.append(match)
    return selected


def _extract_outcome(text: str) -> tuple[str, ThenClause, bool]:
    """Split the rule text into (remaining condition text, then-clause, stop flag)."""
    selected = _select_non_overlapping(_outcome_matches(text))

    decisions = {value for _, _, kind, value in selected if kind == "decision"}
    if len(decisions) > 1:
        raise RuleCompileError(f"conflicting decision phrases: {sorted(decisions)}")
    if not decisions:
        raise RuleCompileError(
            "no decision phrase (expected one of: 'decline it', 'hold it', 'approve it')"
        )
    decision = decisions.pop()

    reasons = {value for _, _, kind, value in selected if kind == "reason"}
    if len(reasons) > 1:
        raise RuleCompileError(f"conflicting reason phrases: {sorted(reasons)}")
    reason = reasons.pop() if reasons else "NONE"

    stops = {value for _, _, kind, value in selected if kind == "stop"}
    if len(stops) > 1:
        raise RuleCompileError(
            "conflicting stop phrases ('do not check further' vs 'keep checking')"
        )
    stop = bool(stops.pop()) if stops else False

    freeze = any(kind == "freeze" for _, _, kind, _ in selected)
    remaining = _remove_spans(text, [(start, end) for start, end, _, _ in selected])
    return remaining, ThenClause(decision=decision, reason=reason, freeze=freeze), stop


# --------------------------------------------------------------------------------------
# Condition parsing (CONTRACT.md §4.4)
# --------------------------------------------------------------------------------------


def _simple_condition(segment: str) -> Leaf:
    for template in kw.CONDITION_TEMPLATES:
        match = template.pattern.fullmatch(segment)
        if match is None:
            continue
        leaf = template.build(match)
        if leaf is None:
            continue
        if leaf.fact not in kw.KNOWN_FACTS:
            raise RuleCompileError(
                f"unknown fact {leaf.fact!r} (template {template.name!r}, clause {segment!r})"
            )
        if leaf.op not in kw.OPERATORS:
            raise RuleCompileError(f"unknown operator {leaf.op!r} (template {template.name!r})")
        return leaf
    raise RuleCompileError(f"unrecognised condition: {segment!r}")


def _parse_clause(clause: str) -> Cond | None:
    segment = kw.strip_trailing_fillers(kw.strip_leading_connectives(clause))
    if not segment or kw.is_connective_only(segment):
        return None
    alternatives = _split_top_level(segment, _DISJUNCTION_SEP, _skip_comparator_or)
    if len(alternatives) > 1:
        children: list[Cond] = []
        for alternative in alternatives:
            branch = kw.strip_trailing_fillers(kw.strip_leading_connectives(alternative))
            if not branch:
                raise RuleCompileError(f"empty alternative in disjunction: {segment!r}")
            children.append(_simple_condition(branch))
        return AnyCond(tuple(children))
    return _simple_condition(segment)


def _parse_conditions(text: str) -> Cond:
    conditions: list[Cond] = []
    for sentence in _split_top_level(text, _SENTENCE_SEP):
        for clause in _split_top_level(sentence, _CLAUSE_SEP):
            condition = _parse_clause(clause)
            if condition is not None:
                conditions.append(condition)
    if not conditions:
        raise RuleCompileError("rule text contains no recognisable condition")
    if len(conditions) == 1:
        return conditions[0]
    return AllCond(tuple(conditions))


# --------------------------------------------------------------------------------------
# Public API
# --------------------------------------------------------------------------------------


def parse_rule_text(text: str) -> tuple[Cond, ThenClause, bool]:
    """Compile one English rule sentence into ``(when, then, stop)``."""
    if not isinstance(text, str):
        raise RuleCompileError("rule.text must be a string")
    normalized = kw.normalize(text)
    if not normalized:
        raise RuleCompileError("rule.text is empty")
    remaining, then, stop = _extract_outcome(normalized)
    return _parse_conditions(remaining), then, stop


def _as_dict(value: Any, what: str) -> dict[str, Any]:
    """Accept the CONTRACT §2 dict shape or a pydantic model that serialises to it."""
    if isinstance(value, dict):
        return value
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        dumped = dump()
        if isinstance(dumped, dict):
            return cast(dict[str, Any], dumped)
    raise RuleCompileError(f"{what} must be an object, got {type(value).__name__}")


def compile_rule(spec: dict[str, Any]) -> CompiledRule:
    """Compile one ``{id, priority, enabled?, text}`` rule object."""
    rule = _as_dict(spec, "rule")

    rule_id = rule.get("id")
    if not isinstance(rule_id, str) or not rule_id:
        raise RuleCompileError("rule.id must be a non-empty string")

    priority = rule.get("priority")
    if type(priority) is not int:
        raise RuleCompileError(f"rule {rule_id}: priority must be an integer")

    enabled = rule.get("enabled", True)
    if type(enabled) is not bool:
        raise RuleCompileError(f"rule {rule_id}: enabled must be a boolean")

    text = rule.get("text")
    if not isinstance(text, str):
        raise RuleCompileError(f"rule {rule_id}: text must be a string")

    try:
        when, then, stop = parse_rule_text(text)
    except RuleCompileError as exc:
        raise RuleCompileError(f"rule {rule_id}: {exc}") from exc

    return CompiledRule(
        id=rule_id, priority=priority, enabled=enabled, when=when, then=then, stop=stop
    )


def _compile_default(raw: Any) -> ThenClause:
    data = _as_dict(raw, "ruleset.default")
    decision = data.get("decision")
    reason = data.get("reason")
    if not isinstance(decision, str):
        raise RuleCompileError("ruleset.default.decision must be a string")
    if decision not in kw.DECISIONS:
        raise RuleCompileError(
            f"ruleset.default.decision {decision!r} is not one of {sorted(kw.DECISIONS)}"
        )
    if not isinstance(reason, str) or not reason:
        raise RuleCompileError("ruleset.default.reason must be a non-empty string")
    return ThenClause(decision=decision, reason=reason, freeze=False)


def compile_ruleset(raw: dict[str, Any]) -> RuleSet:
    """Compile a RulesConfig-shaped dict (``version``, ``default``, ``rules[]``).

    Rule order is preserved exactly as given: CONTRACT.md §3 step 3 sorts enabled rules
    by ``(priority, id)`` at evaluation time, so the compiler must not reorder (nor drop
    disabled rules) — the AST has to stay a faithful image of the payload.
    """
    payload = _as_dict(raw, "ruleset")

    version = payload.get("version")
    if not isinstance(version, str) or not version:
        raise RuleCompileError("ruleset.version must be a non-empty string")

    default = _compile_default(payload.get("default"))

    rules_raw = payload.get("rules")
    if not isinstance(rules_raw, list):
        raise RuleCompileError("ruleset.rules must be a list")

    rules = tuple(compile_rule(spec) for spec in rules_raw)
    return RuleSet(version=version, default=default, rules=rules)
