"""Canonical vocabulary of the Night Watch English rule language (CONTRACT.md §4).

The module is deliberately data-first: every phrase a risk officer can speak is *one*
entry in one of the tables below, so extending the language never touches the parser's
control flow.  All patterns are written against **normalised** text (see
:func:`normalize`): lower case, collapsed whitespace, straight quotes, ASCII dashes.

Nothing here evaluates anything — the tables only map English to the frozen AST pieces
(``app/models/rules_ast.py``) that ``app.rules.parser`` assembles.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from app.models.rules_ast import Leaf

# --------------------------------------------------------------------------------------
# Facts (CONTRACT.md §5.1, §5.2) — the compile-time validation set
# --------------------------------------------------------------------------------------

#: CONTRACT.md §5.1 built-in facts.  ``event.amount`` is not listed in §5 as a *computed*
#: fact because it is a raw event field, but §4.1/§4.4 reference it in the AST, so it
#: must be compilable (no amount rule can be built without it).
BUILTIN_FACTS: frozenset[str] = frozenset(
    {
        "event.amount",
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

#: CONTRACT.md §5.2 time-windowed ``f.*`` features.
WINDOWED_FACTS: frozenset[str] = frozenset(
    {
        # "minutes since" / "latest value" features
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
        # windowed counts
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
        # windowed sums and maxes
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
        # distinct counts
        "f.agents_90m",
        "f.cp_senders_30m",
        "f.dev_people_60m",
        "f.devices_60m",
        "f.payers_60m",
        "f.senders_15m",
        "f.senders_to_cp_60m",
    }
)

#: Every fact name a rule text may reference.  Unknown names are a compile error.
KNOWN_FACTS: frozenset[str] = BUILTIN_FACTS | WINDOWED_FACTS

#: Outcomes and operators of CONTRACT.md §4.2/§4.5.
DECISIONS: frozenset[str] = frozenset({"APPROVE", "HOLD", "DECLINE"})
REASON_CODES: frozenset[str] = frozenset(
    {
        "NONE",
        "ACCOUNT_TAKEOVER",
        "MULE_ACTIVITY",
        "SOCIAL_ENGINEERING_SCAM",
        "CARD_TESTING",
        "DORMANT_REACTIVATION",
    }
)
OPERATORS: frozenset[str] = frozenset(
    {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}
)


# --------------------------------------------------------------------------------------
# Normalisation (CONTRACT.md §4.4: "lowercase, collapse whitespace, normalize punctuation")
# --------------------------------------------------------------------------------------

_QUOTES = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u201a": "'",
        "\u201b": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u201e": '"',
        "\u201f": '"',
        "\u00ab": '"',
        "\u00bb": '"',
    }
)
_DASHES = re.compile("[\u2010\u2011\u2012\u2013\u2014\u2015\u2212]")
_SPACES = re.compile(r"\s+")
_THOUSANDS = re.compile(r"(?<=\d),(?=\d{3}(?!\d))")


def normalize(text: str) -> str:
    """Return the canonical form used by every pattern in this module.

    Lower case, straight quotes, ASCII dashes, ``>=``/``<=``/``%`` spelled in ASCII,
    digit-group commas folded (``50,000`` -> ``50000``), single spaces, no leading or
    trailing whitespace.
    """
    folded = unicodedata.normalize("NFC", text)
    folded = folded.translate(_QUOTES)
    folded = _DASHES.sub("-", folded)
    folded = folded.replace("\u00a0", " ").replace("\u2009", " ").replace("\ufeff", " ")
    folded = folded.replace("\u2265", ">=").replace("\u2264", "<=").replace("\uff05", "%")
    folded = folded.lower()
    folded = _SPACES.sub(" ", folded).strip()
    return _THOUSANDS.sub("", folded)


# --------------------------------------------------------------------------------------
# Comparators (CONTRACT.md §4.4 desk conventions, §4.2 operators)
# --------------------------------------------------------------------------------------

#: English comparator phrase -> AST operator.  Ordered: the most specific phrase first
#: (``is not`` before ``is``).
COMPARATOR_PHRASES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"or more|at least|not less than|no less than|minimum of"), "gte"),
    (re.compile(r"or less|at most|no more than|not more than|maximum of"), "lte"),
    (re.compile(r"more than|greater than|over|above|exceeds"), "gt"),
    (re.compile(r"less than|under|below"), "lt"),
    (re.compile(r"is not|isn'?t|not equals?|does not equal"), "neq"),
    (re.compile(r"is missing|is absent|is not present"), "is_missing"),
    (re.compile(r"is|equals|equal to|is equal to"), "eq"),
    (re.compile(r"not one of|none of"), "not_in"),
    (re.compile(r"one of"), "in"),
    (re.compile(r"contains any of|contains|includes"), "contains_any"),
)


def resolve_comparator(phrase: str) -> str | None:
    """Map a normalised comparator phrase to an operator, or ``None`` when unknown."""
    text = normalize(phrase)
    for pattern, operator in COMPARATOR_PHRASES:
        if pattern.fullmatch(text):
            return operator
    return None


# --------------------------------------------------------------------------------------
# Outcomes (CONTRACT.md §4.5)
# --------------------------------------------------------------------------------------

#: Decision phrases -> ``then.decision``.
DECISION_PHRASES: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"(?:decline|reject|block|stop) (?:it|this|the (?:transfer|payment|transaction))"
            r"(?: right away| immediately| outright)?"
        ),
        "DECLINE",
    ),
    (
        re.compile(
            r"(?:hold|flag|park|escalate) (?:it|this|the (?:transfer|payment|transaction))"
            r"(?: for (?:the )?(?:analysts?|review|manual review|investigation|a human))?"
        ),
        "HOLD",
    ),
    (
        re.compile(
            r"(?:approve|allow|accept) (?:it|this|the (?:transfer|payment|transaction))"
            r"|let (?:it|this) (?:through|pass)"
            r"|(?:approve|allow) the (?:transfer|payment|transaction)"
        ),
        "APPROVE",
    ),
)

#: Reason phrases -> ``then.reason``.
REASON_PHRASES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?:as |for )?an? account takeover"), "ACCOUNT_TAKEOVER"),
    (re.compile(r"(?:as |for )?(?:a )?mule activity"), "MULE_ACTIVITY"),
    (
        re.compile(r"(?:as |for )?(?:a )?social engineering(?: scam| fraud)?"),
        "SOCIAL_ENGINEERING_SCAM",
    ),
    (re.compile(r"(?:as |for )?(?:a )?card testing"), "CARD_TESTING"),
    (re.compile(r"(?:as |for )?(?:a )?dormant reactivation"), "DORMANT_REACTIVATION"),
    (
        re.compile(
            r"with no fraud reason|with no reason|for no particular reason|without a reason"
        ),
        "NONE",
    ),
)

#: Freeze phrases -> ``then.freeze = True``.
FREEZE_PHRASES: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?:and |then )?freeze (?:the|this|their) account(?: permanently)?"),
    re.compile(r"(?:and |then )?freeze (?:it|the funds)"),
    re.compile(r"(?:and |then )?(?:also )?block (?:the|this) account"),
)

#: Stop phrases -> ``stop`` flag.
STOP_PHRASES: tuple[tuple[re.Pattern[str], bool], ...] = (
    (
        re.compile(
            r"(?:and )?(?:don'?t|do not|never) (?:check|checking|evaluate|evaluating|bother)"
            r"(?: any)?(?: further| more| other| additional)? rules?"
        ),
        True,
    ),
    (
        re.compile(
            r"(?:and )?(?:stop|skip) (?:checking|evaluating)?"
            r"(?: the)?(?: any)?(?: further| more| other| remaining| rest of the)? rules?"
        ),
        True,
    ),
    (
        re.compile(
            r"(?:and )?(?:keep|continue) (?:checking|evaluating)"
            r"(?: the)?(?: rest| remaining rules?| others?| other rules?)"
        ),
        False,
    ),
    (re.compile(r"(?:and )?(?:keep|continue) (?:checking|evaluating|going)"), False),
)

#: Connectives carry no leaf: they are stripped before a clause is matched.  Longest
#: phrases first so that "when three things come together" wins over "when".
CONNECTIVE_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern)
    for pattern in (
        r"(?:when(?:ever)? )?all three of (?:these|those|them)\b",
        r"(?:when(?:ever)? )?three things come together\b",
        r"(?:when(?:ever)? )?(?:all|both) of (?:these|those|them)\b",
        r"(?:when(?:ever)? )?the following(?: conditions?| criteria)?\b",
        r"on top of both of (?:those|these)\b",
        r"on top of that\b",
        r"(?:both|all) of (?:those|these|them)\b",
        r"once (?:that|this) matches\b",
        r"once matched\b",
        r"in that case\b",
        r"either\b",
        r"(?:and )?also\b",
        r"additionally\b",
        r"then\b",
        r"and\b",
        r"plus\b",
        r"if\b",
        r"whenever\b",
        r"when\b",
        r"that\b",
    )
)


def strip_leading_connectives(text: str) -> str:
    """Drop leading punctuation and connective phrases ("if", "and", "when three things
    come together:", …) from a clause, repeating until the clause stops shrinking."""
    current = text.strip()
    for _ in range(12):
        before = current
        current = current.lstrip(" ,;:.-")
        for pattern in CONNECTIVE_PATTERNS:
            match = pattern.match(current)
            if match is not None and match.end() > 0:
                current = current[match.end() :].lstrip(" ,;:.-")
                break
        if current == before:
            break
    return current.strip()


_TRAILING_FILLERS = re.compile(r"(?:[\s,;:.]+|\b(?:and|then|also|plus|so|that)|\bwith)+$")


def strip_trailing_fillers(text: str) -> str:
    """Drop dangling separators / conjunctions left over from clause splitting."""
    return _TRAILING_FILLERS.sub("", text).strip()


def is_connective_only(text: str) -> bool:
    """True when the clause consists only of connectives and punctuation."""
    return strip_leading_connectives(text).strip(" ,;:.-") == ""


# --------------------------------------------------------------------------------------
# Count phrases (CONTRACT.md §4.4 count table)
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class CountFamily:
    """A spoken count phrase and the exact ``f.*`` fact for each supported window."""

    name: str
    pattern: re.Pattern[str]
    windows: Mapping[int, str]


_COUNT_FAMILIES: tuple[CountFamily, ...] = (
    CountFamily(
        "failed_logins_on_device",
        re.compile(
            r"(?:failed (?:log ?ins?|login attempts?)|failed (?:to )?log in) on this device"
        ),
        {30: "f.dev_fail_30m"},
    ),
    CountFamily(
        "failed_logins",
        re.compile(r"failed (?:log ?ins?|login attempts?)|failed (?:to )?log in"),
        {
            20: "f.failed_logins_20m",
            25: "f.failed_25m",
            30: "f.failed_logins_30m",
            45: "f.failed_logins_45m",
            60: "f.failed_logins_60m",
        },
    ),
    CountFamily(
        "small_card_payments",
        re.compile(r"small card (?:payments?|transactions?)"),
        {10: "f.small_card_10m"},
    ),
    CountFamily(
        "card_transactions",
        re.compile(r"card (?:transactions?|payments?|txns?)"),
        {5: "f.card_cnt_5m", 10: "f.card_count_10m", 15: "f.card_txn_15m", 30: "f.card_30m"},
    ),
    CountFamily("bill_payments", re.compile(r"bill payments?|bills?"), {20: "f.bills_20m"}),
    CountFamily(
        "cash_outs",
        re.compile(r"cash[- ]?(?:outs?|withdrawals?)"),
        {10: "f.cashouts_10m", 60: "f.cash_count_60m"},
    ),
    CountFamily(
        "large_transactions",
        re.compile(r"large (?:transactions?|txns?|payments?)(?: \(.*\))?"),
        {60: "f.dev_big_60m"},
    ),
    CountFamily(
        "outgoing_payments",
        re.compile(r"outgoing (?:payments?|transactions?|txns?)(?: \(.*\))?"),
        {
            10: "f.out_count_10m",
            15: "f.out_count_15m",
            20: "f.out_count_20m",
            25: "f.out_count_25m",
            30: "f.out_count_30m",
            60: "f.out_cnt_60m",
        },
    ),
    CountFamily(
        "senders_to_payee",
        re.compile(
            r"(?:different |distinct |unique |separate )?senders? to (?:this|the|the same) "
            r"(?:payee|counterparty|beneficiary)"
        ),
        {30: "f.cp_senders_30m", 60: "f.senders_to_cp_60m"},
    ),
    CountFamily(
        "people_on_device",
        re.compile(
            r"(?:different |distinct |unique |separate )?people "
            r"(?:on|from) (?:this|the|the same) device"
        ),
        {60: "f.dev_people_60m"},
    ),
    CountFamily(
        "agents",
        re.compile(r"(?:different |distinct |unique |separate )?(?:agents?|cash-out agents?)"),
        {90: "f.agents_90m"},
    ),
    CountFamily(
        "devices",
        re.compile(r"(?:different |distinct |unique |separate )?devices?"),
        {60: "f.devices_60m"},
    ),
    CountFamily(
        "payers",
        re.compile(r"(?:different |distinct |unique |separate )?payers?"),
        {60: "f.payers_60m"},
    ),
    CountFamily(
        "senders",
        re.compile(r"(?:different |distinct |unique |separate )?senders?"),
        {15: "f.senders_15m"},
    ),
)

#: Ordered table (most specific first); the parser only ever reads it through
#: :func:`resolve_count_fact`.
COUNT_PHRASE_FAMILIES: tuple[CountFamily, ...] = _COUNT_FAMILIES


def resolve_count_fact(phrase: str, minutes: int) -> str | None:
    """Resolve ``<count phrase>`` + window ``M`` to an ``f.*`` fact, or ``None``.

    ``None`` means "this family has no fact for that window" (CONTRACT.md §4.4: such a
    rule fails to compile) or "the phrase is not a known family".
    """
    text = normalize(phrase).strip(" .,")
    for family in COUNT_PHRASE_FAMILIES:
        if family.pattern.fullmatch(text):
            return family.windows.get(minutes)
    return None


# --------------------------------------------------------------------------------------
# Condition phrase templates (CONTRACT.md §4.4) — every required template, one entry each
# --------------------------------------------------------------------------------------

#: Builder signature: a regex match in, an AST leaf (or ``None`` = "this phrase cannot
#: be resolved, try the next template") out.
type ConditionBuilder = Callable[[re.Match[str]], Leaf | None]


@dataclass(frozen=True)
class ConditionTemplate:
    """One English phrase template and the leaf it compiles to."""

    name: str
    pattern: re.Pattern[str]
    build: ConditionBuilder


_MINUTES = r"(?:minutes?|mins?)"
_DAYS = r"(?:days?)"
_CURRENCY = r"(?:taka|tk|bdt|\u09f3)"

_BOUNDARY = (
    r"\s*(?:"
    r"(?P<prefix>at least|not less than|no less than|no more than|not more than|at most|"
    r"more than|greater than|less than|under|below|over|above)\s+"
    r")?"
    r"(?:\u09f3\s*)?"
    r"(?P<number>\d{1,12})"
    rf"\s*{_CURRENCY}?"
    r"(?:\s+(?P<post>or more|or less))?"
)

_QUOTED_OR_WORD = r"""(?P<value>"[^"]*"|'[^']*'|[a-z0-9_.\-/%]+)"""


def _group_int(match: re.Match[str], name: str) -> int | None:
    raw = match.groupdict().get(name)
    if raw is None or raw == "":
        return None
    return int(raw)


def _boundary_operator(match: re.Match[str]) -> str | None:
    """Resolve the operator of a ``_BOUNDARY`` match (prefix or postfix comparator)."""
    for name in ("prefix", "post"):
        phrase = match.groupdict().get(name)
        if phrase:
            operator = resolve_comparator(phrase)
            if operator is not None:
                return operator
    return None


def _unquote(raw: str) -> str:
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        return raw[1:-1]
    return raw


def _build_sim_swap(match: re.Match[str]) -> Leaf | None:
    value = _group_int(match, "number")
    if value is None:
        return None
    return Leaf(fact="f.mins_since_sim_swap", op="lte", value=value)


def _build_failed_logins_times(match: re.Match[str]) -> Leaf | None:
    count = _group_int(match, "number")
    window = _group_int(match, "window")
    if count is None or window is None:
        return None
    fact = resolve_count_fact("failed logins", window)
    if fact is None:
        return None
    return Leaf(fact=fact, op="gte", value=count)


def _build_new_payee(_: re.Match[str]) -> Leaf | None:
    return Leaf(fact="counterparty.is_new", op="eq", value=True)


def _build_amount(match: re.Match[str]) -> Leaf | None:
    operator = _boundary_operator(match)
    value = _group_int(match, "number")
    if operator is None or value is None:
        return None
    return Leaf(fact="event.amount", op=operator, value=value)


def _build_balance(match: re.Match[str]) -> Leaf | None:
    operator = _boundary_operator(match)
    value = _group_int(match, "number")
    if operator is None or value is None:
        return None
    return Leaf(fact="account.balance", op=operator, value=value)


def _build_hour(match: re.Match[str]) -> Leaf | None:
    listed = match.groupdict().get("list")
    if listed:
        hours: list[int] = []
        for token in re.findall(r"\d{1,2}", listed):
            hour = int(token)
            if hour not in hours:
                hours.append(hour)
        if not hours:
            return None
        return Leaf(fact="txn.hour", op="in", value=hours)
    single = _group_int(match, "single")
    if single is None:
        return None
    return Leaf(fact="txn.hour", op="eq", value=single)


def _build_geo(match: re.Match[str]) -> Leaf | None:
    negated = match.groupdict().get("negation") is not None
    return Leaf(fact="txn.geo_is_home", op="eq", value=not negated)


def _build_pct(match: re.Match[str]) -> Leaf | None:
    value = _group_int(match, "number")
    if value is None:
        return None
    post = match.groupdict().get("post")
    operator = resolve_comparator(post) if post else "gte"
    if operator is None:
        return None
    return Leaf(fact="txn.amount_pct_of_monthly_avg", op=operator, value=value)


def _build_minutes_leaf(fact: str) -> ConditionBuilder:
    def build(match: re.Match[str]) -> Leaf | None:
        value = _group_int(match, "number")
        if value is None:
            return None
        return Leaf(fact=fact, op="lte", value=value)

    return build


def _build_equality(fact: str) -> ConditionBuilder:
    def build(match: re.Match[str]) -> Leaf | None:
        raw = match.groupdict().get("value")
        if raw is None:
            return None
        return Leaf(fact=fact, op="eq", value=_unquote(raw))

    return build


def _build_constant(fact: str, value: bool) -> ConditionBuilder:
    def build(_: re.Match[str]) -> Leaf | None:
        return Leaf(fact=fact, op="eq", value=value)

    return build


#: Groups of the count template -> operator (CONTRACT.md §4.4 boundaries).
_COUNT_BOUNDARIES: tuple[tuple[str, str], ...] = (
    ("n_gte_post", "gte"),
    ("n_gte_pre", "gte"),
    ("n_lte_post", "lte"),
    ("n_lte_pre", "lte"),
    ("n_gt", "gt"),
    ("n_lt", "lt"),
)


def _build_count(match: re.Match[str]) -> Leaf | None:
    for group, operator in _COUNT_BOUNDARIES:
        count = _group_int(match, group)
        if count is None:
            continue
        window = _group_int(match, "window")
        phrase = match.groupdict().get("phrase") or ""
        if window is None:
            return None
        fact = resolve_count_fact(phrase, window)
        if fact is None:
            return None
        return Leaf(fact=fact, op=operator, value=count)
    return None


CONDITION_TEMPLATES: tuple[ConditionTemplate, ...] = (
    ConditionTemplate(
        "sim_swap_minutes",
        re.compile(
            r"(?:(?:the|this|that|their|his|her) )?(?:customer'?s? )?(?:latest )?sim "
            r"(?:was )?swap(?:ped)?(?: was)? (?P<number>\d{1,4}) " + _MINUTES + r" ago"
            r"(?: or less| or fewer)?"
        ),
        _build_sim_swap,
    ),
    ConditionTemplate(
        "failed_logins_times",
        re.compile(
            r"(?:(?:the|this) )?(?:customer )?(?:has |have )?failed "
            r"(?:to log in |to login |login )?(?P<number>\d{1,4}) or more times? in the "
            r"(?:(?:last|past|previous) )?(?P<window>\d{1,4}) " + _MINUTES +
            r"(?: before this (?:one|event|transfer))?"
        ),
        _build_failed_logins_times,
    ),
    ConditionTemplate(
        "new_payee",
        re.compile(
            r"(?:it'?s |this is )?a transfer to (?:a |the )?payee (?:that |which )?"
            r"(?:they|(?:the|this) customer) (?:have|has) never paid before"
        ),
        _build_new_payee,
    ),
    ConditionTemplate(
        "amount_pct_of_monthly_avg",
        re.compile(
            r"(?:the )?amount is (?P<number>\d{1,5}) ?%"
            r"(?:\s+(?P<post>or more|or less|at least|at most))?"
            r" of (?:the )?(?:monthly average|average monthly (?:out|outgoing|outflow)"
            r"|monthly average out(?:going)?)"
        ),
        _build_pct,
    ),
    ConditionTemplate(
        "amount_boundary",
        re.compile(r"(?:the amount is |the amount |an amount of )?" + _BOUNDARY),
        _build_amount,
    ),
    ConditionTemplate(
        "account_balance_boundary",
        re.compile(r"(?:the )?account balance (?:is )?" + _BOUNDARY),
        _build_balance,
    ),
    ConditionTemplate(
        "transaction_hour",
        re.compile(
            r"(?:the )?(?:transaction |txn )?hour is (?:one of "
            r"(?P<list>\d{1,2}(?:\s*(?:,|and|or)?\s*\d{1,2})*)|(?P<single>\d{1,2}))"
        ),
        _build_hour,
    ),
    ConditionTemplate(
        "geo_home",
        re.compile(r"(?:the )?geo(?:graphy| location)? is (?P<negation>not )?home"),
        _build_geo,
    ),
    ConditionTemplate(
        "payee_first_seen_days",
        re.compile(
            r"(?:the )?(?:payee|counterparty) (?:was )?first seen (?P<number>\d{1,5}) "
            + _DAYS
            + r" ago(?: or less| or fewer)?"
        ),
        _build_minutes_leaf("counterparty.first_seen_days"),
    ),
    ConditionTemplate(
        "payee_confirmed_fraud",
        re.compile(
            r"(?:the )?(?:payee|counterparty) (?:was )?confirmed (?:as )?(?:a )?fraud(?:ster)?"
            r"(?: before)?"
        ),
        _build_constant("counterparty.confirmed_fraud", True),
    ),
    ConditionTemplate(
        "beneficiary_added_minutes",
        re.compile(
            r"(?:the |this |their )?beneficiary (?:was )?added (?P<number>\d{1,5}) "
            + _MINUTES
            + r" ago(?: or less| or fewer)?"
        ),
        _build_minutes_leaf("counterparty.mins_since_beneficiary_add"),
    ),
    ConditionTemplate(
        "device_changed_minutes",
        re.compile(
            r"(?:the |this |their )?device (?:was )?changed (?P<number>\d{1,5}) "
            + _MINUTES
            + r" ago(?: or less| or fewer)?"
        ),
        _build_minutes_leaf("f.mins_since_device_change"),
    ),
    ConditionTemplate(
        "failed_login_minutes",
        re.compile(
            r"(?:(?:the|this) )?(?:customer )?failed(?: to log in| to login| login)? "
            r"(?P<number>\d{1,5}) " + _MINUTES + r" ago(?: or less| or fewer)?"
        ),
        _build_minutes_leaf("f.mins_since_fail"),
    ),
    ConditionTemplate(
        "logged_in_minutes",
        re.compile(
            r"(?:(?:the|this) )?(?:customer )?(?:last )?logged in (?P<number>\d{1,5}) "
            + _MINUTES
            + r" ago(?: or less| or fewer)?"
        ),
        _build_minutes_leaf("f.mins_since_login"),
    ),
    ConditionTemplate(
        "password_reset_minutes",
        re.compile(
            r"(?:the |their )?password (?:was )?reset (?P<number>\d{1,5}) "
            + _MINUTES
            + r" ago(?: or less| or fewer)?"
        ),
        _build_minutes_leaf("f.mins_since_reset"),
    ),
    ConditionTemplate(
        "last_outgoing_minutes",
        re.compile(
            r"(?:the )?(?:last )?outgoing (?:payment|transaction|transfer) (?:was )?"
            r"(?P<number>\d{1,5}) " + _MINUTES + r" ago(?: or less| or fewer)?"
        ),
        _build_minutes_leaf("f.mins_since_out"),
    ),
    ConditionTemplate(
        "last_outgoing_memo",
        re.compile(
            r"(?:the )?(?:last )?outgoing memo (?:is|equals|was) " + _QUOTED_OR_WORD
        ),
        _build_equality("f.last_out_memo"),
    ),
    ConditionTemplate(
        "last_memo",
        re.compile(r"(?:the )?(?:last )?memo (?:is|equals|was) " + _QUOTED_OR_WORD),
        _build_equality("f.last_memo"),
    ),
    ConditionTemplate(
        "reset_method",
        re.compile(r"(?:the )?reset method (?:is|equals|was) " + _QUOTED_OR_WORD),
        _build_equality("f.last_reset_method"),
    ),
    ConditionTemplate(
        "new_device",
        re.compile(r"(?:the |this |their )?new device (?:is|equals|was) " + _QUOTED_OR_WORD),
        _build_equality("f.new_device"),
    ),
    # CONTRACT.md §4.4 last row (+ the "outgoing payments" spelling of row 7): one
    # template, the family table above picks the fact and the window.
    ConditionTemplate(
        "count_phrase",
        re.compile(
            r"(?:(?:the|this|that|their) )?(?:customer |account |device )?"
            r"(?:has |have |had )?(?:already )?(?:sent |made |done )?"
            r"(?:(?P<n_gte_post>\d{1,6}) or more"
            r"|at least (?P<n_gte_pre>\d{1,6})"
            r"|(?P<n_lte_post>\d{1,6}) or less"
            r"|(?:no more than|at most) (?P<n_lte_pre>\d{1,6})"
            r"|more than (?P<n_gt>\d{1,6})"
            r"|less than (?P<n_lt>\d{1,6})) "
            r"(?P<phrase>.+?) (?:in|within|over|during) the "
            r"(?:(?:last|past|previous|preceding) )?(?P<window>\d{1,4}) " + _MINUTES +
            r"(?: before this (?:one|event|transfer))?"
        ),
        _build_count,
    ),
)
