"""Tests for the CONTRACT §5.2 time-windowed ``f.*`` facts (``app/facts/windows.py``).

Histories are built synthetically from the frozen pydantic event models; ``T0`` is the
arrival time of the event under test and every historical event is placed relative to it.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.facts.types import FactContext, FactValue
from app.facts.windows import WINDOW_FACTS, _in_window
from app.models.events import (
    AccountConfig,
    BillPayEvent,
    CardTxnEvent,
    Counterparty,
    Customer,
    DefaultOutcome,
    DeviceChangeEvent,
    Event,
    LoginEvent,
    Merchant,
    MfsCashoutEvent,
    PasswordResetEvent,
    RulesConfig,
    SalaryCreditEvent,
    SessionConfig,
    SessionStartEvent,
    SimSwapEvent,
    TransferEvent,
)
from app.models.rules_ast import RuleSet, ThenClause
from app.models.state_types import Account, ProcessedEvent, SessionState

DHAKA = timezone(timedelta(hours=6), "UTC+06")
SESSION_ID = "S-TEST"
T0 = datetime(2026, 12, 10, 23, 20, tzinfo=DHAKA)

# Every fact name pinned by CONTRACT §5.2.
CONTRACT_FACT_NAMES = frozenset(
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

# Fact names reached through ``_fact`` — asserted complete by the last test in this module.
_EXERCISED: set[str] = set()


# --------------------------------------------------------------------------------------
# Fixtures: synthetic events, sessions and fact evaluation
# --------------------------------------------------------------------------------------


def _ts(minutes: float) -> datetime:
    """Timestamp ``minutes`` relative to the current event time ``T0``."""
    return T0 + timedelta(minutes=minutes)


def _customer(customer_id: str = "C-1") -> Customer:
    return Customer(
        id=customer_id,
        segment="SALARIED",
        age_band="26-35",
        avg_monthly_out=30000,
        home_geo="Rajshahi",
        account_age_days=1460,
        last_active_days=1,
    )


def _counterparty(account_id: str = "X-1", first_seen: datetime | None = None) -> Counterparty:
    return Counterparty(
        account_id=account_id, bank="Eastern Bank", name="Rakib Traders", first_seen=first_seen
    )


def _config() -> SessionConfig:
    return SessionConfig(
        night_start=_ts(-50),
        night_end=_ts(240),
        hold_capacity_per_hour=5,
        gap_timeout_ms=1500,
        accounts=[AccountConfig(account_id="A-1", customer_id="C-1", balance=80000)],
        rules=RulesConfig(
            version="R-1",
            default=DefaultOutcome(decision="APPROVE", reason="NONE"),
            rules=[],
        ),
    )


def _session_start(seq: int, at: datetime) -> SessionStartEvent:
    return SessionStartEvent(
        session_id=SESSION_ID, seq=seq, type="SESSION_START", ts=at, config=_config()
    )


def _transfer(
    seq: int,
    at: datetime,
    *,
    customer_id: str = "C-1",
    account_id: str = "A-1",
    amount: int = 15000,
    device_id: str = "D-1",
    counterparty_id: str = "X-1",
    first_seen: datetime | None = None,
    memo: str | None = None,
) -> TransferEvent:
    return TransferEvent(
        session_id=SESSION_ID,
        seq=seq,
        type="TRANSFER",
        ts=at,
        customer=_customer(customer_id),
        account_id=account_id,
        amount=amount,
        rail="NPSB",
        device_id=device_id,
        geo="Dhaka",
        counterparty=_counterparty(counterparty_id, first_seen),
        memo=memo,
    )


def _cashout(
    seq: int,
    at: datetime,
    *,
    customer_id: str = "C-1",
    account_id: str = "A-1",
    amount: int = 5000,
    agent_id: str = "AG-1",
    memo: str | None = None,
) -> MfsCashoutEvent:
    return MfsCashoutEvent(
        session_id=SESSION_ID,
        seq=seq,
        type="MFS_CASHOUT",
        ts=at,
        customer=_customer(customer_id),
        account_id=account_id,
        amount=amount,
        agent_id=agent_id,
        geo="Dhaka",
        memo=memo,
    )


def _card(
    seq: int,
    at: datetime,
    *,
    customer_id: str = "C-1",
    account_id: str = "A-1",
    amount: int = 500,
) -> CardTxnEvent:
    return CardTxnEvent(
        session_id=SESSION_ID,
        seq=seq,
        type="CARD_TXN",
        ts=at,
        customer=_customer(customer_id),
        account_id=account_id,
        amount=amount,
        card_id="CARD-1",
        merchant=Merchant(id="M-1", category="GROCERY", country="BD"),
        entry_mode="ONLINE",
    )


def _bill(
    seq: int,
    at: datetime,
    *,
    customer_id: str = "C-1",
    account_id: str = "A-1",
    amount: int = 1200,
    biller_category: str = "UTILITY",
) -> BillPayEvent:
    return BillPayEvent(
        session_id=SESSION_ID,
        seq=seq,
        type="BILL_PAY",
        ts=at,
        customer=_customer(customer_id),
        account_id=account_id,
        amount=amount,
        biller_category=biller_category,
    )


def _login(
    seq: int,
    at: datetime,
    *,
    customer_id: str = "C-1",
    device_id: str = "D-1",
    success: bool = False,
) -> LoginEvent:
    return LoginEvent(
        session_id=SESSION_ID,
        seq=seq,
        type="LOGIN",
        ts=at,
        customer=_customer(customer_id),
        device_id=device_id,
        geo="Dhaka",
        success=success,
    )


def _sim_swap(seq: int, at: datetime, *, customer_id: str = "C-1") -> SimSwapEvent:
    return SimSwapEvent(
        session_id=SESSION_ID, seq=seq, type="SIM_SWAP", ts=at, customer=_customer(customer_id)
    )


def _device_change(
    seq: int, at: datetime, *, customer_id: str = "C-1", new_device_id: str = "D-2"
) -> DeviceChangeEvent:
    return DeviceChangeEvent(
        session_id=SESSION_ID,
        seq=seq,
        type="DEVICE_CHANGE",
        ts=at,
        customer=_customer(customer_id),
        old_device_id="D-0",
        new_device_id=new_device_id,
    )


def _password_reset(
    seq: int, at: datetime, *, customer_id: str = "C-1", method: str = "OTP"
) -> PasswordResetEvent:
    return PasswordResetEvent(
        session_id=SESSION_ID,
        seq=seq,
        type="PASSWORD_RESET",
        ts=at,
        customer=_customer(customer_id),
        device_id="D-1",
        method=method,
    )


def _salary_credit(
    seq: int,
    at: datetime,
    *,
    customer_id: str = "C-1",
    account_id: str = "A-1",
    amount: int = 20000,
) -> SalaryCreditEvent:
    return SalaryCreditEvent(
        session_id=SESSION_ID,
        seq=seq,
        type="SALARY_CREDIT",
        ts=at,
        customer=_customer(customer_id),
        account_id=account_id,
        amount=amount,
        source="EMPLOYER",
    )


def _session(*history: Event) -> SessionState:
    return SessionState(
        session_id=SESSION_ID,
        config=_config(),
        accounts={"A-1": Account(account_id="A-1", balance=80000)},
        ruleset=RuleSet(version="R-1", default=ThenClause(decision="APPROVE", reason="NONE")),
        history=[ProcessedEvent(seq=event.seq, ts=event.ts, event=event) for event in history],
    )


def _fact(name: str, event: Event, *history: Event) -> FactValue:
    _EXERCISED.add(name)
    context = FactContext(event=event, session=_session(*history), now=event.ts)
    return WINDOW_FACTS[name](context)


# --------------------------------------------------------------------------------------
# Registry completeness
# --------------------------------------------------------------------------------------


def test_registry_matches_contract_section_5_2() -> None:
    assert set(WINDOW_FACTS) == CONTRACT_FACT_NAMES
    assert all(callable(fact) for fact in WINDOW_FACTS.values())


# --------------------------------------------------------------------------------------
# Window math (CONTRACT §5.2/§6)
# --------------------------------------------------------------------------------------


def test_in_window_bounds_are_inclusive() -> None:
    t = _ts(0)
    assert _in_window(t, t, 10) is True
    assert _in_window(t, t - timedelta(minutes=10), 10) is True
    assert _in_window(t, t - timedelta(minutes=9, seconds=59), 10) is True
    assert _in_window(t, t - timedelta(minutes=10, microseconds=1), 10) is False
    assert _in_window(t, t + timedelta(microseconds=1), 10) is False


def test_count_window_boundaries_and_future_events() -> None:
    current = _transfer(9, _ts(0))
    at_boundary = _transfer(1, _ts(-10))
    just_outside = _transfer(2, _ts(-10) - timedelta(seconds=1))
    future = _transfer(3, _ts(1))
    assert _fact("f.out_count_10m", current, at_boundary) == 1
    assert _fact("f.out_count_10m", current, just_outside) == 0
    assert _fact("f.out_count_10m", current, future) == 0
    assert _fact("f.out_count_10m", current, at_boundary, just_outside, future) == 1


def test_sum_window_boundaries() -> None:
    current = _transfer(9, _ts(0), amount=100)
    at_boundary = _transfer(1, _ts(-90), amount=1000)
    just_outside = _transfer(2, _ts(-90) - timedelta(seconds=1), amount=5000)
    future = _transfer(3, _ts(1), amount=9000)
    assert _fact("f.out_sum_90m", current, at_boundary, just_outside, future) == 1000


# --------------------------------------------------------------------------------------
# Exclude current / include current
# --------------------------------------------------------------------------------------


def test_exclude_current_sums_and_counts() -> None:
    current = _transfer(5, _ts(0), amount=7000)
    prior = _transfer(1, _ts(-5), amount=3000)
    assert _fact("f.out_sum_30m", current, prior) == 3000
    assert _fact("f.out_count_10m", current, prior) == 1
    assert _fact("f.out_sum_30m", current) == 0
    assert _fact("f.out_count_10m", current) == 0


def test_out_sum_30m_inc_includes_current() -> None:
    current = _transfer(5, _ts(0), amount=7000)
    prior = _transfer(1, _ts(-5), amount=3000)
    assert _fact("f.out_sum_30m_inc", current, prior) == 10000
    assert _fact("f.out_sum_30m_inc", current) == 7000
    outside = _transfer(2, _ts(-31), amount=500)
    assert _fact("f.out_sum_30m_inc", current, outside) == 7000


def test_current_event_in_history_is_never_double_counted() -> None:
    current = _transfer(5, _ts(0), amount=7000)
    assert _fact("f.out_sum_30m_inc", current, current) == 7000
    assert _fact("f.out_count_10m", current, current) == 0
    assert _fact("f.out_sum_30m", current, current) == 0


def test_card_max_inclusion_flags() -> None:
    current = _card(9, _ts(0), amount=900)
    previous = _card(1, _ts(-5), amount=400)
    assert _fact("f.card_max_120m", current, previous) == 900
    assert _fact("f.card_max_30m", current, previous) == 400
    assert _fact("f.card_max_120m", current) == 900
    assert _fact("f.card_max_30m", current) is None
    # The arriving TRANSFER is not a CARD_TXN: include-current adds nothing.
    assert _fact("f.card_max_120m", _transfer(8, _ts(0)), previous) == 400


def test_agents_90m_includes_current_cashout_agent() -> None:
    current = _cashout(3, _ts(0), agent_id="AG-3")
    history = (_cashout(1, _ts(-10), agent_id="AG-1"), _cashout(2, _ts(-20), agent_id="AG-1"))
    assert _fact("f.agents_90m", current, *history) == 2
    # An arriving TRANSFER adds no agent, so only the two history agents remain (distinct: 1).
    assert _fact("f.agents_90m", _transfer(4, _ts(0)), *history) == 1
    # Outside the 90 minute window.
    assert _fact("f.agents_90m", current, _cashout(5, _ts(-91), agent_id="AG-9")) == 1


def test_senders_family_includes_current_sender() -> None:
    current = _transfer(9, _ts(0), customer_id="C-3")
    history = (_transfer(1, _ts(-5), customer_id="C-1"), _transfer(2, _ts(-10), customer_id="C-2"))
    assert _fact("f.senders_15m", current, *history) == 3
    assert _fact("f.cp_senders_30m", current, *history) == 3
    assert _fact("f.senders_to_cp_60m", current, *history) == 3
    # Sender windows differ: 15m versus 30m/60m.
    old_sender = _transfer(3, _ts(-20), customer_id="C-7")
    assert _fact("f.senders_15m", current, old_sender) == 1
    assert _fact("f.cp_senders_30m", current, old_sender) == 2
    assert _fact("f.senders_to_cp_60m", current, old_sender) == 2


def test_sender_scope_is_counterparty_account() -> None:
    current = _transfer(9, _ts(0), counterparty_id="X-9", customer_id="C-3")
    other_payee = _transfer(1, _ts(-5), counterparty_id="X-1", customer_id="C-1")
    assert _fact("f.senders_15m", current, other_payee) == 1
    # Only TRANSFERs are senders: a cash-out by another customer adds nobody.
    cashout = _cashout(2, _ts(-1), customer_id="C-5")
    assert _fact("f.senders_15m", current, other_payee, cashout) == 1


def test_dev_people_60m_counts_distinct_customers_on_device() -> None:
    current = _login(9, _ts(0), device_id="D-1", customer_id="C-9", success=True)
    history = (
        _login(1, _ts(-5), device_id="D-1", customer_id="C-1", success=True),
        _transfer(2, _ts(-10), device_id="D-1", customer_id="C-2"),
        _login(3, _ts(-15), device_id="D-1", customer_id="C-1", success=True),
        _login(4, _ts(-15), device_id="D-2", customer_id="C-3", success=True),
        _login(5, _ts(-70), device_id="D-1", customer_id="C-4", success=True),
    )
    # Current event excluded (C-9 is not counted); C-4 is outside the 60 minute window.
    assert _fact("f.dev_people_60m", current, *history) == 2


def test_devices_60m_counts_distinct_devices_for_customer() -> None:
    current = _login(9, _ts(0), customer_id="C-1", device_id="D-9")
    history = (
        _login(1, _ts(-5), customer_id="C-1", device_id="D-1"),
        _transfer(2, _ts(-10), customer_id="C-1", device_id="D-2"),
        _login(3, _ts(-15), customer_id="C-1", device_id="D-1"),
        _login(4, _ts(-20), customer_id="C-2", device_id="D-3"),
        _password_reset(5, _ts(-25), customer_id="C-1"),
        _login(6, _ts(-61), customer_id="C-1", device_id="D-4"),
    )
    # Only ``device_id`` carriers count (a PASSWORD_RESET carries one); current excluded, so
    # D-9 does not count and D-4 is outside the window.
    assert _fact("f.devices_60m", current, *history) == 2


def test_payers_60m_counts_distinct_customers_per_biller_category() -> None:
    current = _bill(9, _ts(0), customer_id="C-9", biller_category="UTILITY")
    history = (
        _bill(1, _ts(-5), customer_id="C-1", biller_category="UTILITY"),
        _bill(2, _ts(-10), customer_id="C-2", biller_category="UTILITY"),
        _bill(3, _ts(-15), customer_id="C-1", biller_category="UTILITY"),
        _bill(4, _ts(-20), customer_id="C-3", biller_category="MOBILE"),
        _bill(5, _ts(-70), customer_id="C-4", biller_category="UTILITY"),
    )
    assert _fact("f.payers_60m", current, *history) == 2


# --------------------------------------------------------------------------------------
# Minutes since (unbounded lookback, floor rounded, missing when none)
# --------------------------------------------------------------------------------------


def test_mins_since_sim_swap_uses_latest_and_floors() -> None:
    current = _transfer(9, _ts(0))
    assert _fact("f.mins_since_sim_swap", current) is None
    recent = _sim_swap(1, _ts(0) - timedelta(minutes=15, seconds=59))
    assert _fact("f.mins_since_sim_swap", current, recent) == 15
    older = _sim_swap(2, _ts(-40))
    assert _fact("f.mins_since_sim_swap", current, older, recent) == 15
    other_customer = _sim_swap(3, _ts(-1), customer_id="C-2")
    assert _fact("f.mins_since_sim_swap", current, older, recent, other_customer) == 15


def test_mins_since_floor_rounds_down() -> None:
    current = _transfer(9, _ts(0))
    swap = _sim_swap(1, _ts(0) - timedelta(seconds=119))
    assert _fact("f.mins_since_sim_swap", current, swap) == 1
    fresh = _sim_swap(2, _ts(0) - timedelta(seconds=59))
    assert _fact("f.mins_since_sim_swap", current, fresh) == 0
    exact = _sim_swap(3, _ts(0) - timedelta(minutes=60))
    assert _fact("f.mins_since_sim_swap", current, exact) == 60


def test_mins_since_sim_swap_ignores_future_events() -> None:
    current = _transfer(9, _ts(0))
    previous = _sim_swap(1, _ts(-5))
    future = _sim_swap(2, _ts(3))
    assert _fact("f.mins_since_sim_swap", current, previous, future) == 5


def test_mins_since_fail_only_counts_failed_logins() -> None:
    current = _transfer(9, _ts(0))
    successful = _login(1, _ts(-2), success=True)
    assert _fact("f.mins_since_fail", current, successful) is None
    failed = _login(2, _ts(-30), success=False)
    assert _fact("f.mins_since_fail", current, successful, failed) == 30
    other_customer = _login(3, _ts(-1), customer_id="C-2", success=False)
    assert _fact("f.mins_since_fail", current, successful, failed, other_customer) == 30


def test_mins_since_login_only_counts_successful_logins() -> None:
    current = _transfer(9, _ts(0))
    failed = _login(1, _ts(-2), success=False)
    assert _fact("f.mins_since_login", current, failed) is None
    successful = _login(2, _ts(-12), success=True)
    assert _fact("f.mins_since_login", current, failed, successful) == 12


def test_mins_since_out_scope_and_source_types() -> None:
    current = _transfer(9, _ts(0), account_id="A-1")
    assert _fact("f.mins_since_out", current) is None
    other_account = _cashout(1, _ts(-3), account_id="A-2")
    assert _fact("f.mins_since_out", current, other_account) is None
    bill = _bill(2, _ts(-7), account_id="A-1")
    assert _fact("f.mins_since_out", current, other_account, bill) == 7
    cashout = _cashout(3, _ts(-4), account_id="A-1")
    assert _fact("f.mins_since_out", current, other_account, bill, cashout) == 4
    # Money-in is not an outgoing payment.
    credit = _salary_credit(4, _ts(-1), account_id="A-1")
    assert _fact("f.mins_since_out", current, other_account, bill, cashout, credit) == 4


def test_mins_since_reset_uses_latest_reset() -> None:
    current = _transfer(9, _ts(0))
    assert _fact("f.mins_since_reset", current) is None
    old = _password_reset(1, _ts(-100))
    recent = _password_reset(2, _ts(-2))
    other_customer = _password_reset(3, _ts(-1), customer_id="C-2")
    assert _fact("f.mins_since_reset", current, old, recent, other_customer) == 2


def test_mins_since_device_change_uses_latest_change() -> None:
    current = _transfer(9, _ts(0))
    assert _fact("f.mins_since_device_change", current) is None
    old = _device_change(1, _ts(-90))
    recent = _device_change(2, _ts(-3))
    assert _fact("f.mins_since_device_change", current, old, recent) == 3


# --------------------------------------------------------------------------------------
# Latest value (unbounded lookback, missing when none)
# --------------------------------------------------------------------------------------


def test_last_memo_uses_latest_transfer() -> None:
    current = _transfer(9, _ts(0), memo="current")
    assert _fact("f.last_memo", current) is None
    older = _transfer(1, _ts(-10), memo="older")
    latest = _transfer(2, _ts(-5), memo="latest")
    assert _fact("f.last_memo", current, older, latest) == "latest"


def test_last_memo_scope_and_exclusion() -> None:
    current = _transfer(9, _ts(0), account_id="A-1", memo="current")
    other_account = _transfer(1, _ts(-5), account_id="A-2", memo="other")
    assert _fact("f.last_memo", current, other_account) is None
    # The arriving TRANSFER is excluded, so a memo-less prior transfer yields None.
    no_memo = _transfer(2, _ts(-4), account_id="A-1", memo=None)
    assert _fact("f.last_memo", current, other_account, no_memo) is None


def test_last_out_memo_covers_transfers_and_cashouts() -> None:
    current = _transfer(9, _ts(0))
    transfer = _transfer(1, _ts(-10), memo="tr")
    cashout = _cashout(2, _ts(-5), memo="cash")
    assert _fact("f.last_out_memo", current, transfer) == "tr"
    assert _fact("f.last_out_memo", current, transfer, cashout) == "cash"
    # Cash-out memos are not part of f.last_memo.
    assert _fact("f.last_memo", current, transfer, cashout) == "tr"


def test_last_reset_method() -> None:
    current = _transfer(9, _ts(0))
    assert _fact("f.last_reset_method", current) is None
    otp = _password_reset(1, _ts(-10), method="OTP")
    branch = _password_reset(2, _ts(-5), method="BRANCH")
    other_customer = _password_reset(3, _ts(-1), customer_id="C-2", method="CALL")
    assert _fact("f.last_reset_method", current, otp, branch, other_customer) == "BRANCH"


def test_new_device_uses_latest_device_change() -> None:
    current = _transfer(9, _ts(0))
    assert _fact("f.new_device", current) is None
    old = _device_change(1, _ts(-20), new_device_id="D-2")
    recent = _device_change(2, _ts(-2), new_device_id="D-3")
    other_customer = _device_change(3, _ts(-1), customer_id="C-2", new_device_id="D-4")
    assert _fact("f.new_device", current, old, recent, other_customer) == "D-3"


# --------------------------------------------------------------------------------------
# Counts
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "minutes"),
    [
        ("f.out_count_10m", 10),
        ("f.out_count_15m", 15),
        ("f.out_count_20m", 20),
        ("f.out_count_25m", 25),
        ("f.out_count_30m", 30),
        ("f.out_cnt_60m", 60),
    ],
)
def test_out_count_families(name: str, minutes: int) -> None:
    current = _transfer(9, _ts(0))
    at_boundary = _transfer(1, _ts(-minutes))
    just_outside = _transfer(2, _ts(-minutes) - timedelta(seconds=1))
    inside = _card(3, _ts(-1))
    other_account = _cashout(4, _ts(-2), account_id="A-2")
    money_in = _salary_credit(5, _ts(-3))
    future = _bill(6, _ts(1))
    history = (at_boundary, just_outside, inside, other_account, money_in, future)
    assert _fact(name, current, *history) == 2


def test_out_count_covers_all_four_money_out_types() -> None:
    current = _transfer(9, _ts(0))
    history = (
        _transfer(1, _ts(-1)),
        _cashout(2, _ts(-2)),
        _card(3, _ts(-3)),
        _bill(4, _ts(-4)),
        _salary_credit(5, _ts(-5)),
    )
    assert _fact("f.out_count_30m", current, *history) == 4


@pytest.mark.parametrize(
    ("name", "minutes"),
    [
        ("f.card_cnt_5m", 5),
        ("f.card_count_10m", 10),
        ("f.card_txn_15m", 15),
        ("f.card_30m", 30),
    ],
)
def test_card_count_families(name: str, minutes: int) -> None:
    current = _transfer(9, _ts(0))
    history = (
        _card(1, _ts(-minutes)),
        _card(2, _ts(-minutes) - timedelta(seconds=1)),
        _card(3, _ts(-1), account_id="A-2"),
        _bill(4, _ts(-1)),
        _card(5, _ts(0), amount=9999),
    )
    # The last card shares the current event's timestamp but not its seq: it is counted.
    assert _fact(name, current, *history) == 2


@pytest.mark.parametrize(("name", "minutes"), [("f.cashouts_10m", 10), ("f.cash_count_60m", 60)])
def test_cash_count_families(name: str, minutes: int) -> None:
    current = _transfer(9, _ts(0))
    history = (
        _cashout(1, _ts(-minutes)),
        _cashout(2, _ts(-minutes) - timedelta(seconds=1)),
        _cashout(3, _ts(-1), account_id="A-2"),
        _card(4, _ts(-1)),
    )
    assert _fact(name, current, *history) == 1


def test_bills_20m() -> None:
    current = _transfer(9, _ts(0))
    history = (
        _bill(1, _ts(-20)),
        _bill(2, _ts(-20) - timedelta(seconds=1)),
        _bill(3, _ts(-1), account_id="A-2"),
        _card(4, _ts(-2)),
    )
    assert _fact("f.bills_20m", current, *history) == 1


def test_dev_big_60m_requires_device_and_large_amount() -> None:
    current = _transfer(9, _ts(0), device_id="D-1")
    assert _fact("f.dev_big_60m", current) == 0
    history = (
        _transfer(1, _ts(-10), device_id="D-1", amount=10000),
        _transfer(2, _ts(-10), device_id="D-1", amount=9999),
        _transfer(3, _ts(-10), device_id="D-2", amount=50000),
        _transfer(4, _ts(-61), device_id="D-1", amount=50000),
        _card(5, _ts(-10), amount=50000),
    )
    assert _fact("f.dev_big_60m", current, *history) == 1


def test_dev_fail_30m_counts_failed_logins_on_device() -> None:
    current = _login(9, _ts(0), device_id="D-1", success=True)
    history = (
        _login(1, _ts(-5), device_id="D-1", success=False),
        _login(2, _ts(-10), device_id="D-1", success=True),
        _login(3, _ts(-15), device_id="D-2", success=False),
        _login(4, _ts(-31), device_id="D-1", success=False),
    )
    assert _fact("f.dev_fail_30m", current, *history) == 1


@pytest.mark.parametrize(
    ("name", "minutes"),
    [
        ("f.failed_logins_20m", 20),
        ("f.failed_25m", 25),
        ("f.failed_logins_30m", 30),
        ("f.failed_logins_45m", 45),
        ("f.failed_logins_60m", 60),
    ],
)
def test_failed_login_families(name: str, minutes: int) -> None:
    current = _transfer(9, _ts(0))
    history = (
        _login(1, _ts(-minutes), success=False),
        _login(2, _ts(-minutes) - timedelta(seconds=1), success=False),
        _login(3, _ts(-1), success=False),
        _login(4, _ts(-2), success=True),
        _login(5, _ts(-3), customer_id="C-2", success=False),
    )
    assert _fact(name, current, *history) == 2


def test_small_card_10m() -> None:
    current = _card(9, _ts(0), amount=10)
    history = (
        _card(1, _ts(-1), amount=100),
        _card(2, _ts(-2), amount=101),
        _card(3, _ts(-11), amount=50),
        _cashout(4, _ts(-3), amount=50),
    )
    assert _fact("f.small_card_10m", current, *history) == 1


# --------------------------------------------------------------------------------------
# Sums
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "minutes"),
    [
        ("f.out_sum_15m", 15),
        ("f.out_sum_30m", 30),
        ("f.out_sum_60m", 60),
        ("f.out_sum_90m", 90),
    ],
)
def test_out_sum_families(name: str, minutes: int) -> None:
    current = _transfer(9, _ts(0), amount=100)
    history = (
        _transfer(1, _ts(-minutes), amount=1000),
        _transfer(2, _ts(-minutes) - timedelta(seconds=1), amount=5000),
        _cashout(3, _ts(-1), amount=300),
        _transfer(4, _ts(-2), account_id="A-2", amount=4000),
        _salary_credit(5, _ts(-3), amount=7000),
    )
    assert _fact(name, current, *history) == 1300


def test_cust_amt_60m_sums_money_out_for_customer() -> None:
    current = _transfer(9, _ts(0), customer_id="C-1", amount=1000)
    history = (
        _transfer(1, _ts(-10), customer_id="C-1", amount=2000),
        _cashout(2, _ts(-20), customer_id="C-1", amount=3000),
        _transfer(3, _ts(-30), customer_id="C-2", account_id="A-2", amount=9000),
        _salary_credit(4, _ts(-5), customer_id="C-1", amount=7000),
        _transfer(5, _ts(-61), customer_id="C-1", amount=8000),
    )
    assert _fact("f.cust_amt_60m", current, *history) == 5000


def test_out_new_sum_90m_only_new_payees() -> None:
    current = _transfer(9, _ts(0), counterparty_id="X-9")
    history = (
        _transfer(1, _ts(-10), amount=5000, counterparty_id="X-1", first_seen=None),
        _transfer(2, _ts(-10), amount=7000, counterparty_id="X-2", first_seen=_ts(-2000)),
        _cashout(3, _ts(-10), amount=9000),
        _transfer(4, _ts(-91), amount=11000, counterparty_id="X-3", first_seen=None),
        _transfer(5, _ts(-5), amount=13000, account_id="A-2", first_seen=None),
    )
    assert _fact("f.out_new_sum_90m", current, *history) == 5000


# --------------------------------------------------------------------------------------
# Maxes
# --------------------------------------------------------------------------------------


def test_card_max_30m() -> None:
    current = _card(9, _ts(0), amount=9999)
    history = (
        _card(1, _ts(-29), amount=400),
        _card(2, _ts(-5), amount=600),
        _card(3, _ts(-31), amount=70000),
        _cashout(4, _ts(-1), amount=80000),
    )
    assert _fact("f.card_max_30m", current, *history) == 600
    assert _fact("f.card_max_30m", current) is None


def test_card_max_120m_includes_current() -> None:
    current = _card(9, _ts(0), amount=900)
    history = (
        _card(1, _ts(-119), amount=500),
        _card(2, _ts(-121), amount=70000),
        _card(3, _ts(-1), account_id="A-2", amount=80000),
    )
    assert _fact("f.card_max_120m", current, *history) == 900


def test_cash_max_45m() -> None:
    current = _transfer(9, _ts(0))
    history = (
        _cashout(1, _ts(-44), amount=4000),
        _cashout(2, _ts(-46), amount=9000),
        _cashout(3, _ts(-1), account_id="A-2", amount=80000),
    )
    assert _fact("f.cash_max_45m", current, *history) == 4000
    assert _fact("f.cash_max_45m", current) is None


def test_tr_max_60m() -> None:
    current = _transfer(9, _ts(0), amount=99999)
    history = (
        _transfer(1, _ts(-59), amount=15000),
        _cashout(2, _ts(-5), amount=70000),
        _transfer(3, _ts(-61), amount=80000),
        _transfer(4, _ts(-5), account_id="A-2", amount=90000),
    )
    assert _fact("f.tr_max_60m", current, *history) == 15000
    assert _fact("f.tr_max_60m", current) is None


# --------------------------------------------------------------------------------------
# Missing semantics (None versus 0)
# --------------------------------------------------------------------------------------


def test_empty_history_defaults() -> None:
    current = _transfer(1, _ts(0))
    assert _fact("f.out_count_10m", current) == 0
    assert _fact("f.out_sum_90m", current) == 0
    assert _fact("f.cust_amt_60m", current) == 0
    assert _fact("f.out_new_sum_90m", current) == 0
    assert _fact("f.card_max_30m", current) is None
    assert _fact("f.tr_max_60m", current) is None
    assert _fact("f.cash_max_45m", current) is None
    assert _fact("f.agents_90m", current) == 0
    assert _fact("f.mins_since_out", current) is None
    assert _fact("f.mins_since_login", current) is None
    assert _fact("f.last_memo", current) is None
    assert _fact("f.last_reset_method", current) is None
    assert _fact("f.new_device", current) is None
    # Include-current families still see the arriving event itself.
    assert _fact("f.senders_15m", current) == 1
    assert _fact("f.cp_senders_30m", current) == 1
    assert _fact("f.senders_to_cp_60m", current) == 1
    assert _fact("f.out_sum_30m_inc", current) == 15000


def test_missing_scope_key_falls_back_to_empty_value() -> None:
    # A CARD_TXN carries neither device_id nor counterparty.account_id nor biller_category.
    current = _card(9, _ts(0))
    history = (_transfer(1, _ts(-5), device_id="D-1", amount=50000),)
    assert _fact("f.dev_big_60m", current, *history) == 0
    assert _fact("f.dev_fail_30m", current, *history) == 0
    assert _fact("f.senders_15m", current, *history) == 0
    assert _fact("f.cp_senders_30m", current, *history) == 0
    assert _fact("f.senders_to_cp_60m", current, *history) == 0
    assert _fact("f.payers_60m", _transfer(10, _ts(0)), *history) == 0
    assert _fact("f.dev_people_60m", current, *history) == 0


# --------------------------------------------------------------------------------------
# Night 0 fixture (problem_set/Night_Watch_Night_0.json, seq 1-6)
# --------------------------------------------------------------------------------------


def test_night0_fixture_history() -> None:
    history = (
        _session_start(1, _ts(-50)),  # 22:30 SESSION_START
        _login(2, _ts(-40), success=False),  # 22:40 failed login
        _login(3, _ts(-17), success=False),  # 23:03 failed login
        _sim_swap(4, _ts(-15)),  # 23:05 SIM_SWAP
    )
    transfer = _transfer(6, _ts(0), counterparty_id="X-771", amount=15000, memo="invest bonus")
    assert _fact("f.mins_since_sim_swap", transfer, *history) == 15
    assert _fact("f.out_count_10m", transfer, *history) == 0
    assert _fact("f.failed_logins_45m", transfer, *history) == 2
    # The same three values with the arriving event already appended to history.
    assert _fact("f.mins_since_sim_swap", transfer, *history, transfer) == 15
    assert _fact("f.out_count_10m", transfer, *history, transfer) == 0
    assert _fact("f.failed_logins_45m", transfer, *history, transfer) == 2


# --------------------------------------------------------------------------------------
# Coverage guard (must stay last: it asserts every fact name was exercised above)
# --------------------------------------------------------------------------------------


def test_every_window_fact_was_exercised() -> None:
    assert CONTRACT_FACT_NAMES <= _EXERCISED
