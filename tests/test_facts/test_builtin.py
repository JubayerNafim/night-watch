"""Tests for the eight built-in facts (CONTRACT §5.1, §6)."""

from __future__ import annotations

from datetime import UTC, datetime

from app.clock import DHAKA
from app.facts.builtin import BUILTIN_FACTS
from app.facts.types import FactContext, FactValue
from app.models.envelope import BaseEvent
from app.models.events import (
    AccountConfig,
    BillPayEvent,
    CardTxnEvent,
    Counterparty,
    Customer,
    DefaultOutcome,
    LoginEvent,
    Merchant,
    MfsCashoutEvent,
    RulesConfig,
    SalaryCreditEvent,
    SessionConfig,
    TransferEvent,
)
from app.models.rules_ast import RuleSet, ThenClause
from app.models.state_types import Account, SessionState

TS = datetime(2026, 12, 10, 23, 20, tzinfo=DHAKA)


def make_customer(
    *,
    customer_id: str = "C-113",
    avg_monthly_out: int = 30000,
    home_geo: str = "Rajshahi",
) -> Customer:
    return Customer(
        id=customer_id,
        segment="SALARIED",
        age_band="26-35",
        avg_monthly_out=avg_monthly_out,
        home_geo=home_geo,
        account_age_days=1460,
        last_active_days=1,
    )


def make_counterparty(
    *,
    account_id: str = "X-771",
    first_seen: datetime | None = None,
) -> Counterparty:
    return Counterparty(
        account_id=account_id,
        bank="Eastern Bank",
        name="Rakib Traders",
        first_seen=first_seen,
    )


def make_session(
    *,
    accounts: dict[str, Account] | None = None,
    counterparty_fraud: set[str] | None = None,
    beneficiary_adds: dict[tuple[str, str], datetime] | None = None,
) -> SessionState:
    config = SessionConfig(
        night_start=datetime(2026, 12, 10, 22, 30, tzinfo=DHAKA),
        night_end=datetime(2026, 12, 11, 4, 0, tzinfo=DHAKA),
        hold_capacity_per_hour=5,
        gap_timeout_ms=1500,
        accounts=[AccountConfig(account_id="A-113", customer_id="C-113", balance=80000)],
        rules=RulesConfig(
            version="R-1",
            default=DefaultOutcome(decision="APPROVE", reason="NONE"),
            rules=[],
        ),
    )
    return SessionState(
        session_id="S-014",
        config=config,
        accounts={"A-113": Account(account_id="A-113", balance=80000)}
        if accounts is None
        else accounts,
        ruleset=RuleSet(version="R-1", default=ThenClause(decision="APPROVE", reason="NONE")),
        counterparty_fraud=set() if counterparty_fraud is None else counterparty_fraud,
        beneficiary_adds={} if beneficiary_adds is None else beneficiary_adds,
    )


def make_transfer(
    *,
    ts: datetime = TS,
    amount: int = 15000,
    geo: str = "Dhaka",
    customer: Customer | None = None,
    counterparty: Counterparty | None = None,
) -> TransferEvent:
    return TransferEvent(
        session_id="S-014",
        seq=6,
        type="TRANSFER",
        ts=ts,
        received_at=ts,
        customer=make_customer() if customer is None else customer,
        account_id="A-113",
        amount=amount,
        rail="NPSB",
        device_id="D-ff02",
        geo=geo,
        counterparty=make_counterparty() if counterparty is None else counterparty,
        memo="invest bonus",
    )


def make_cashout(
    *,
    ts: datetime = TS,
    amount: int = 5000,
    geo: str = "Rajshahi",
    customer: Customer | None = None,
) -> MfsCashoutEvent:
    return MfsCashoutEvent(
        session_id="S-014",
        seq=6,
        type="MFS_CASHOUT",
        ts=ts,
        received_at=ts,
        customer=make_customer() if customer is None else customer,
        account_id="A-113",
        amount=amount,
        agent_id="AG-1",
        geo=geo,
        memo=None,
    )


def make_card_txn(
    *,
    ts: datetime = TS,
    amount: int = 1200,
    customer: Customer | None = None,
) -> CardTxnEvent:
    return CardTxnEvent(
        session_id="S-014",
        seq=6,
        type="CARD_TXN",
        ts=ts,
        received_at=ts,
        customer=make_customer() if customer is None else customer,
        account_id="A-113",
        amount=amount,
        card_id="CARD-1",
        merchant=Merchant(id="M-1", category="GROCERY", country="BD"),
        entry_mode="ONLINE",
    )


def make_bill_pay(
    *,
    ts: datetime = TS,
    amount: int = 900,
    customer: Customer | None = None,
) -> BillPayEvent:
    return BillPayEvent(
        session_id="S-014",
        seq=6,
        type="BILL_PAY",
        ts=ts,
        received_at=ts,
        customer=make_customer() if customer is None else customer,
        account_id="A-113",
        amount=amount,
        biller_category="UTILITY",
    )


def make_salary(*, ts: datetime = TS, amount: int = 60000) -> SalaryCreditEvent:
    return SalaryCreditEvent(
        session_id="S-014",
        seq=6,
        type="SALARY_CREDIT",
        ts=ts,
        received_at=ts,
        customer=make_customer(),
        account_id="A-113",
        amount=amount,
        source="EMPLOYER",
    )


def make_login(*, ts: datetime = TS, geo: str = "Dhaka") -> LoginEvent:
    return LoginEvent(
        session_id="S-014",
        seq=6,
        type="LOGIN",
        ts=ts,
        received_at=ts,
        customer=make_customer(),
        device_id="D-ff02",
        geo=geo,
        success=True,
    )


def evaluate(name: str, event: BaseEvent, session: SessionState | None = None) -> FactValue:
    context = FactContext(
        event=event,
        session=make_session() if session is None else session,
        now=TS,
    )
    return BUILTIN_FACTS[name](context)


def test_builtin_registry_holds_exactly_the_eight_contract_facts() -> None:
    assert set(BUILTIN_FACTS) == {
        "account.balance",
        "txn.hour",
        "txn.geo_is_home",
        "txn.amount_pct_of_monthly_avg",
        "counterparty.is_new",
        "counterparty.first_seen_days",
        "counterparty.confirmed_fraud",
        "counterparty.mins_since_beneficiary_add",
    }


def test_account_balance_is_available_balance_of_event_account() -> None:
    session = make_session(accounts={"A-113": Account(account_id="A-113", balance=80000)})

    assert evaluate("account.balance", make_transfer(), session) == 80000


def test_account_balance_subtracts_reserved_holds() -> None:
    account = Account(account_id="A-113", balance=80000, reserved=15000)

    session = make_session(accounts={"A-113": account})

    assert evaluate("account.balance", make_transfer(), session) == 65000


def test_account_balance_unknown_account_is_missing() -> None:
    assert evaluate("account.balance", make_transfer(), make_session(accounts={})) is None


def test_account_balance_missing_for_non_money_event() -> None:
    assert evaluate("account.balance", make_login()) is None


def test_account_balance_uses_money_in_account() -> None:
    account = Account(account_id="A-113", balance=20000)

    session = make_session(accounts={"A-113": account})

    assert evaluate("account.balance", make_salary(), session) == 20000


def test_txn_hour_is_dhaka_clock_hour() -> None:
    evening = make_transfer(ts=datetime(2026, 12, 10, 23, 20, tzinfo=DHAKA))
    midnight = make_transfer(ts=datetime(2026, 12, 11, 0, 10, tzinfo=DHAKA))

    assert evaluate("txn.hour", evening) == 23
    assert evaluate("txn.hour", midnight) == 0


def test_txn_hour_converts_from_utc() -> None:
    utc_ts = datetime(2026, 12, 10, 17, 20, tzinfo=UTC)

    assert evaluate("txn.hour", make_transfer(ts=utc_ts)) == 23


def test_txn_hour_defined_for_non_money_event() -> None:
    login = make_login(ts=datetime(2026, 12, 10, 8, 15, tzinfo=DHAKA))

    assert evaluate("txn.hour", login) == 8


def test_txn_geo_is_home_true_when_geo_matches_customer() -> None:
    assert evaluate("txn.geo_is_home", make_transfer(geo="Rajshahi")) is True


def test_txn_geo_is_home_false_when_geo_differs() -> None:
    assert evaluate("txn.geo_is_home", make_transfer(geo="Dhaka")) is False


def test_txn_geo_is_home_defined_for_cashout() -> None:
    assert evaluate("txn.geo_is_home", make_cashout(geo="Rajshahi")) is True
    assert evaluate("txn.geo_is_home", make_cashout(geo="Barishal")) is False


def test_txn_geo_is_home_missing_for_card_txn_and_bill_pay() -> None:
    assert evaluate("txn.geo_is_home", make_card_txn()) is None
    assert evaluate("txn.geo_is_home", make_bill_pay()) is None


def test_txn_geo_is_home_missing_for_non_money_event_with_geo() -> None:
    assert evaluate("txn.geo_is_home", make_login(geo="Dhaka")) is None


def test_amount_pct_exact_floor_division() -> None:
    transfer = make_transfer(amount=15000)

    assert evaluate("txn.amount_pct_of_monthly_avg", transfer) == 50


def test_amount_pct_truncates_towards_zero() -> None:
    assert evaluate("txn.amount_pct_of_monthly_avg", make_transfer(amount=19999)) == 66
    assert evaluate("txn.amount_pct_of_monthly_avg", make_transfer(amount=29999)) == 99


def test_amount_pct_guards_zero_average_with_max_one() -> None:
    customer = make_customer(avg_monthly_out=0)

    transfer = make_transfer(amount=500, customer=customer)

    assert evaluate("txn.amount_pct_of_monthly_avg", transfer) == 50000


def test_amount_pct_uses_customer_average() -> None:
    customer = make_customer(avg_monthly_out=10000)
    transfer = make_transfer(amount=12345, customer=customer)

    assert evaluate("txn.amount_pct_of_monthly_avg", transfer) == 123


def test_amount_pct_missing_for_non_money_event() -> None:
    assert evaluate("txn.amount_pct_of_monthly_avg", make_login()) is None


def test_counterparty_is_new_true_when_first_seen_is_null() -> None:
    transfer = make_transfer(counterparty=make_counterparty(first_seen=None))

    assert evaluate("counterparty.is_new", transfer) is True


def test_counterparty_is_new_false_when_first_seen_present() -> None:
    seen = datetime(2026, 11, 1, 10, 0, tzinfo=DHAKA)

    transfer = make_transfer(counterparty=make_counterparty(first_seen=seen))

    assert evaluate("counterparty.is_new", transfer) is False


def test_counterparty_is_new_missing_for_non_transfer() -> None:
    assert evaluate("counterparty.is_new", make_cashout()) is None


def test_first_seen_days_same_dhaka_day_is_zero() -> None:
    first_seen = datetime(2026, 12, 10, 0, 1, tzinfo=DHAKA)
    transfer = make_transfer(
        ts=datetime(2026, 12, 10, 23, 59, tzinfo=DHAKA),
        counterparty=make_counterparty(first_seen=first_seen),
    )

    assert evaluate("counterparty.first_seen_days", transfer) == 0


def test_first_seen_days_crosses_dhaka_midnight() -> None:
    first_seen = datetime(2026, 12, 10, 23, 50, tzinfo=DHAKA)
    transfer = make_transfer(
        ts=datetime(2026, 12, 11, 0, 10, tzinfo=DHAKA),
        counterparty=make_counterparty(first_seen=first_seen),
    )

    assert evaluate("counterparty.first_seen_days", transfer) == 1


def test_first_seen_days_uses_dhaka_calendar_not_utc() -> None:
    # Both instants fall on 2026-12-11 in Dhaka, but on different UTC dates.
    first_seen = datetime(2026, 12, 10, 18, 30, tzinfo=UTC)
    transfer = make_transfer(
        ts=datetime(2026, 12, 11, 0, 30, tzinfo=UTC),
        counterparty=make_counterparty(first_seen=first_seen),
    )

    assert evaluate("counterparty.first_seen_days", transfer) == 0


def test_first_seen_days_counts_dhaka_calendar_days() -> None:
    first_seen = datetime(2026, 11, 10, 23, 0, tzinfo=DHAKA)
    transfer = make_transfer(
        ts=datetime(2026, 12, 10, 12, 0, tzinfo=DHAKA),
        counterparty=make_counterparty(first_seen=first_seen),
    )

    assert evaluate("counterparty.first_seen_days", transfer) == 30


def test_first_seen_days_missing_when_first_seen_null() -> None:
    transfer = make_transfer(counterparty=make_counterparty(first_seen=None))

    assert evaluate("counterparty.first_seen_days", transfer) is None


def test_first_seen_days_missing_for_non_transfer() -> None:
    assert evaluate("counterparty.first_seen_days", make_cashout()) is None


def test_confirmed_fraud_false_before_verdict() -> None:
    session = make_session(counterparty_fraud=set())

    assert evaluate("counterparty.confirmed_fraud", make_transfer(), session) is False


def test_confirmed_fraud_true_after_fraud_verdict() -> None:
    session = make_session(counterparty_fraud={"X-771"})

    assert evaluate("counterparty.confirmed_fraud", make_transfer(), session) is True


def test_confirmed_fraud_only_matches_the_transfer_payee() -> None:
    session = make_session(counterparty_fraud={"X-771"})
    other_payee = make_counterparty(account_id="X-999")
    transfer = make_transfer(counterparty=other_payee)

    assert evaluate("counterparty.confirmed_fraud", transfer, session) is False


def test_confirmed_fraud_missing_for_non_transfer() -> None:
    session = make_session(counterparty_fraud={"X-771"})

    assert evaluate("counterparty.confirmed_fraud", make_cashout(), session) is None


def test_beneficiary_minutes_zero_when_added_now() -> None:
    session = make_session(beneficiary_adds={("C-113", "X-771"): TS})

    assert evaluate("counterparty.mins_since_beneficiary_add", make_transfer(), session) == 0


def test_beneficiary_minutes_exact_minute_boundary() -> None:
    session = make_session(
        beneficiary_adds={("C-113", "X-771"): datetime(2026, 12, 10, 23, 19, tzinfo=DHAKA)}
    )

    assert evaluate("counterparty.mins_since_beneficiary_add", make_transfer(), session) == 1


def test_beneficiary_minutes_floors_partial_minutes() -> None:
    session = make_session(
        beneficiary_adds={("C-113", "X-771"): datetime(2026, 12, 10, 22, 40, 30, tzinfo=DHAKA)}
    )

    assert (
        evaluate(
            "counterparty.mins_since_beneficiary_add",
            make_transfer(ts=datetime(2026, 12, 10, 23, 20, 59, tzinfo=DHAKA)),
            session,
        )
        == 40
    )


def test_beneficiary_minutes_floors_just_under_the_minute() -> None:
    session = make_session(
        beneficiary_adds={("C-113", "X-771"): datetime(2026, 12, 10, 22, 40, 59, tzinfo=DHAKA)}
    )

    assert evaluate("counterparty.mins_since_beneficiary_add", make_transfer(), session) == 39


def test_beneficiary_minutes_pick_the_latest_add_for_the_pair() -> None:
    session = make_session(
        beneficiary_adds={
            ("C-113", "X-771"): datetime(2026, 12, 10, 22, 0, tzinfo=DHAKA),
            ("C-113", "X-999"): datetime(2026, 12, 10, 23, 0, tzinfo=DHAKA),
            ("C-999", "X-771"): datetime(2026, 12, 10, 23, 19, tzinfo=DHAKA),
        }
    )

    assert evaluate("counterparty.mins_since_beneficiary_add", make_transfer(), session) == 80


def test_beneficiary_minutes_missing_when_never_added() -> None:
    assert evaluate("counterparty.mins_since_beneficiary_add", make_transfer()) is None


def test_beneficiary_minutes_missing_for_non_transfer() -> None:
    session = make_session(beneficiary_adds={("C-113", "X-771"): TS})

    assert evaluate("counterparty.mins_since_beneficiary_add", make_cashout(), session) is None
