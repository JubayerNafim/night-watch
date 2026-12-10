"""Tests for the fact registry, name collection order and value computation (CONTRACT §5)."""

from __future__ import annotations

from datetime import datetime

import pytest

from app.clock import DHAKA
from app.facts.builtin import BUILTIN_FACTS
from app.facts.registry import FACT, collect_fact_names, compute_facts
from app.facts.types import FactContext, FactValue
from app.facts.windows import WINDOW_FACTS
from app.models.events import (
    AccountConfig,
    Counterparty,
    Customer,
    DefaultOutcome,
    MfsCashoutEvent,
    RulesConfig,
    SessionConfig,
    TransferEvent,
)
from app.models.rules_ast import (
    AllCond,
    AnyCond,
    CompiledRule,
    Cond,
    Leaf,
    NotCond,
    RuleSet,
    ThenClause,
)
from app.models.state_types import Account, SessionState

TS = datetime(2026, 12, 10, 23, 20, tzinfo=DHAKA)


def leaf(fact: str) -> Leaf:
    """A single-fact condition; operator and value do not affect name collection."""
    return Leaf(fact=fact, op="eq", value=None)


def make_rule(
    rule_id: str,
    when: Cond,
    *,
    priority: int = 10,
    enabled: bool = True,
    stop: bool = False,
) -> CompiledRule:
    return CompiledRule(
        id=rule_id,
        priority=priority,
        enabled=enabled,
        when=when,
        then=ThenClause(decision="HOLD", reason="ACCOUNT_TAKEOVER"),
        stop=stop,
    )


def make_ruleset(*rules: CompiledRule) -> RuleSet:
    return RuleSet(
        version="R-1",
        default=ThenClause(decision="APPROVE", reason="NONE"),
        rules=rules,
    )


def make_session(
    ruleset: RuleSet | None = None,
    *,
    balance: int = 80000,
    reserved: int = 15000,
) -> SessionState:
    config = SessionConfig(
        night_start=datetime(2026, 12, 10, 22, 30, tzinfo=DHAKA),
        night_end=datetime(2026, 12, 11, 4, 0, tzinfo=DHAKA),
        hold_capacity_per_hour=5,
        gap_timeout_ms=1500,
        accounts=[AccountConfig(account_id="A-113", customer_id="C-113", balance=balance)],
        rules=RulesConfig(
            version="R-1",
            default=DefaultOutcome(decision="APPROVE", reason="NONE"),
            rules=[],
        ),
    )
    return SessionState(
        session_id="S-014",
        config=config,
        accounts={
            "A-113": Account(account_id="A-113", balance=balance, reserved=reserved),
        },
        ruleset=make_ruleset() if ruleset is None else ruleset,
    )


def make_customer() -> Customer:
    return Customer(
        id="C-113",
        segment="SALARIED",
        age_band="26-35",
        avg_monthly_out=30000,
        home_geo="Rajshahi",
        account_age_days=1460,
        last_active_days=1,
    )


def make_transfer(*, ts: datetime = TS, amount: int = 15000) -> TransferEvent:
    return TransferEvent(
        session_id="S-014",
        seq=6,
        type="TRANSFER",
        ts=ts,
        received_at=ts,
        customer=make_customer(),
        account_id="A-113",
        amount=amount,
        rail="NPSB",
        device_id="D-ff02",
        geo="Dhaka",
        counterparty=Counterparty(
            account_id="X-771",
            bank="Eastern Bank",
            name="Rakib Traders",
            first_seen=None,
        ),
        memo="invest bonus",
    )


def make_cashout(*, ts: datetime = TS) -> MfsCashoutEvent:
    return MfsCashoutEvent(
        session_id="S-014",
        seq=6,
        type="MFS_CASHOUT",
        ts=ts,
        received_at=ts,
        customer=make_customer(),
        account_id="A-113",
        amount=5000,
        agent_id="AG-1",
        geo="Rajshahi",
        memo=None,
    )


def test_collect_fact_names_walks_rules_in_priority_order() -> None:
    ruleset = make_ruleset(
        make_rule("R-20", leaf("second.fact"), priority=20),
        make_rule("R-10", leaf("first.fact"), priority=10),
    )

    assert collect_fact_names(ruleset) == ["first.fact", "second.fact"]


def test_collect_fact_names_breaks_priority_ties_by_rule_id_ascii() -> None:
    ruleset = make_ruleset(
        make_rule("R-2", leaf("two.fact"), priority=10),
        make_rule("R-10", leaf("ten.fact"), priority=10),
    )

    assert collect_fact_names(ruleset) == ["ten.fact", "two.fact"]


def test_collect_fact_names_skips_disabled_rules() -> None:
    ruleset = make_ruleset(
        make_rule("R-OFF", leaf("disabled.fact"), priority=1, enabled=False),
        make_rule("R-ON", leaf("enabled.fact"), priority=2),
    )

    assert collect_fact_names(ruleset) == ["enabled.fact"]


def test_collect_fact_names_dedupes_in_first_read_order() -> None:
    ruleset = make_ruleset(
        make_rule("R-1", AllCond((leaf("shared.fact"), leaf("first.fact")))),
        make_rule("R-2", leaf("shared.fact"), priority=20),
        make_rule("R-3", leaf("second.fact"), priority=30),
    )

    assert collect_fact_names(ruleset) == ["shared.fact", "first.fact", "second.fact"]


def test_collect_fact_names_recurses_through_all_any_not() -> None:
    when = AllCond(
        (
            leaf("a.fact"),
            AnyCond(
                (
                    NotCond(leaf("b.fact")),
                    leaf("c.fact"),
                )
            ),
            AllCond(
                (
                    leaf("b.fact"),
                    leaf("d.fact"),
                )
            ),
        )
    )
    ruleset = make_ruleset(make_rule("R-NESTED", when))

    assert collect_fact_names(ruleset) == ["a.fact", "b.fact", "c.fact", "d.fact"]


def test_collect_fact_names_includes_rules_after_a_stop_rule() -> None:
    # §3 step 7: the response `facts` are the names referenced by enabled rules, collected
    # statically in evaluation order (a `stop` rule does not truncate the set).
    ruleset = make_ruleset(
        make_rule("R-STOP", leaf("stop.fact"), priority=10, stop=True),
        make_rule("R-NEXT", leaf("next.fact"), priority=20),
    )

    assert collect_fact_names(ruleset) == ["stop.fact", "next.fact"]


def test_compute_facts_reports_event_pseudo_facts_as_missing() -> None:
    # `event.amount` is a leaf in the Night 0 rules but is not a registered fact: the engine
    # reads it from the event itself, and the response `facts` of the golden body never
    # carries it. `compute_facts` therefore reports it as missing rather than failing.
    ruleset = make_ruleset(
        make_rule("R-1", AllCond((leaf("event.amount"), leaf("txn.hour")))),
    )
    session = make_session(ruleset)

    facts = compute_facts(session, make_transfer(), ruleset, TS)

    assert facts == {"event.amount": None, "txn.hour": 23}


def test_collect_fact_names_empty_ruleset() -> None:
    assert collect_fact_names(make_ruleset()) == []


def test_collect_fact_names_includes_unregistered_names() -> None:
    ruleset = make_ruleset(make_rule("R-UNKNOWN", leaf("totally.unknown.fact")))

    assert collect_fact_names(ruleset) == ["totally.unknown.fact"]


def test_collect_fact_names_ignores_empty_condition_groups() -> None:
    ruleset = make_ruleset(make_rule("R-EMPTY", AllCond(())))

    assert collect_fact_names(ruleset) == []


def test_compute_facts_returns_exactly_the_collected_names_in_order() -> None:
    ruleset = make_ruleset(
        make_rule("R-1", AllCond((leaf("counterparty.is_new"), leaf("txn.hour")))),
        make_rule("R-2", leaf("account.balance"), priority=20),
    )
    session = make_session(ruleset)

    facts = compute_facts(session, make_transfer(), ruleset, TS)

    assert list(facts) == ["counterparty.is_new", "txn.hour", "account.balance"]
    assert list(facts) == collect_fact_names(ruleset)


def test_compute_facts_computes_builtin_values() -> None:
    ruleset = make_ruleset(
        make_rule(
            "R-1",
            AllCond(
                (
                    leaf("account.balance"),
                    leaf("txn.hour"),
                    leaf("counterparty.is_new"),
                    leaf("txn.amount_pct_of_monthly_avg"),
                    leaf("txn.geo_is_home"),
                )
            ),
        )
    )
    session = make_session(ruleset, balance=80000, reserved=15000)

    facts = compute_facts(session, make_transfer(), ruleset, TS)

    assert facts == {
        "account.balance": 65000,
        "txn.hour": 23,
        "counterparty.is_new": True,
        "txn.amount_pct_of_monthly_avg": 50,
        "txn.geo_is_home": False,
    }


def test_compute_facts_keeps_out_of_scope_facts_as_none() -> None:
    ruleset = make_ruleset(make_rule("R-1", leaf("counterparty.is_new")))
    session = make_session(ruleset)

    facts = compute_facts(session, make_cashout(), ruleset, TS)

    assert facts == {"counterparty.is_new": None}


def test_compute_facts_unknown_name_is_none() -> None:
    ruleset = make_ruleset(make_rule("R-1", leaf("totally.unknown.fact")))
    session = make_session(ruleset)

    assert compute_facts(session, make_transfer(), ruleset, TS) == {"totally.unknown.fact": None}


def test_compute_facts_excludes_disabled_rules() -> None:
    ruleset = make_ruleset(
        make_rule("R-OFF", leaf("txn.hour"), enabled=False),
        make_rule("R-ON", leaf("account.balance"), priority=20),
    )
    session = make_session(ruleset)

    assert compute_facts(session, make_transfer(), ruleset, TS) == {"account.balance": 65000}


def test_compute_facts_is_empty_without_enabled_rules() -> None:
    ruleset = make_ruleset(make_rule("R-OFF", leaf("txn.hour"), enabled=False))
    session = make_session(ruleset)

    assert compute_facts(session, make_transfer(), ruleset, TS) == {}


def test_compute_facts_recomputes_per_event() -> None:
    ruleset = make_ruleset(make_rule("R-1", leaf("txn.hour")))
    session = make_session(ruleset)
    late = make_transfer(ts=datetime(2026, 12, 11, 0, 5, tzinfo=DHAKA))

    assert compute_facts(session, make_transfer(), ruleset, TS) == {"txn.hour": 23}
    assert compute_facts(session, late, ruleset, TS) == {"txn.hour": 0}


def test_compute_facts_dispatches_through_the_registry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def custom_fact(context: FactContext) -> FactValue:
        return context.event.seq

    monkeypatch.setitem(FACT, "test.custom", custom_fact)
    ruleset = make_ruleset(make_rule("R-1", leaf("test.custom")))
    session = make_session(ruleset)

    assert compute_facts(session, make_transfer(), ruleset, TS) == {"test.custom": 6}


def test_compute_facts_evaluates_each_name_once(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def counted_fact(context: FactContext) -> FactValue:
        calls.append(str(context.event.seq))
        return 1

    monkeypatch.setitem(FACT, "test.counted", counted_fact)
    ruleset = make_ruleset(
        make_rule("R-1", leaf("test.counted")),
        make_rule("R-2", leaf("test.counted"), priority=20),
    )
    session = make_session(ruleset)

    assert compute_facts(session, make_transfer(), ruleset, TS) == {"test.counted": 1}
    assert calls == ["6"]


def test_compute_facts_fails_closed_when_a_fact_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken_fact(context: FactContext) -> FactValue:
        raise RuntimeError(context.event.seq)

    monkeypatch.setitem(FACT, "test.broken", broken_fact)
    ruleset = make_ruleset(make_rule("R-1", leaf("test.broken")))
    session = make_session(ruleset)

    assert compute_facts(session, make_transfer(), ruleset, TS) == {"test.broken": None}


def test_fact_registry_contains_all_builtin_facts() -> None:
    assert set(BUILTIN_FACTS) <= set(FACT)
    for name, fact_fn in BUILTIN_FACTS.items():
        assert FACT[name] is fact_fn


def test_fact_registry_contains_all_window_facts() -> None:
    for name, fact_fn in WINDOW_FACTS.items():
        assert FACT[name] is fact_fn
