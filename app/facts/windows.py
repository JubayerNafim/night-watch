"""Time-windowed ``f.*`` facts — CONTRACT §5.2 (the table is pinned).

Every fact reads ``FactContext``: ``ctx.event`` is the arriving event and its ``ts`` is the
window origin ``t``; ``ctx.session.history`` holds the processed events (``seq`` order) and is
the only history visible; ``ctx.now`` is not used, because CONTRACT §5.2/§6 pin the window
arithmetic to the event timestamp ``t``.

Window rule (CONTRACT §5.2): an event with ``ts = e`` is inside window ``W`` minutes of ``t``
iff ``0 <= (t - e) <= W`` — both bounds inclusive. "Exclude current" skips the arriving event
itself (compared by ``seq``, which is also what keeps a history copy of it from being counted
twice); "include current" additionally considers the arriving event.

Not pinned by CONTRACT §5.2 (documented assumption): when the arriving event carries no value
for a fact's scope key (e.g. ``device_id`` on a ``CARD_TXN``, ``counterparty.account_id`` on a
``MFS_CASHOUT``, ``biller_category`` on a ``TRANSFER``), the fact falls back to its empty-value
semantics — ``0`` for counts/sums/distinct counts, ``None`` for maxes, "latest" and
"minutes since" values.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from typing import Literal

from app.facts.types import FactContext, FactFn, FactValue
from app.models.envelope import BaseEvent
from app.models.events import (
    BillPayEvent,
    CardTxnEvent,
    Counterparty,
    Customer,
    DeviceChangeEvent,
    LoginEvent,
    MfsCashoutEvent,
    PasswordResetEvent,
    SimSwapEvent,
    TransferEvent,
)

type ScopeKey = Literal["customer", "account", "device", "counterparty", "biller"]
type EventPredicate = Callable[[BaseEvent], bool]
type StrExtractor = Callable[[BaseEvent], str | None]


# --------------------------------------------------------------------------------------
# Time math (CONTRACT §6)
# --------------------------------------------------------------------------------------


def _in_window(t: datetime, e: datetime, minutes: int) -> bool:
    """True iff ``e`` is inside window ``W = minutes`` of ``t``: ``0 <= (t - e) <= W``."""
    delta = t - e
    return timedelta(0) <= delta <= timedelta(minutes=minutes)


def _floor_minutes(t: datetime, e: datetime) -> int:
    """Whole minutes between ``e`` and ``t``, floor-rounded (``int(total_seconds() // 60)``)."""
    return int((t - e).total_seconds() // 60)


# --------------------------------------------------------------------------------------
# Attribute extraction (scope keys and aggregation values)
# --------------------------------------------------------------------------------------


def _customer_id(event: BaseEvent) -> str | None:
    customer = getattr(event, "customer", None)
    return customer.id if isinstance(customer, Customer) else None


def _account_id(event: BaseEvent) -> str | None:
    account_id = getattr(event, "account_id", None)
    return account_id if isinstance(account_id, str) else None


def _device_id(event: BaseEvent) -> str | None:
    device_id = getattr(event, "device_id", None)
    return device_id if isinstance(device_id, str) else None


def _counterparty_id(event: BaseEvent) -> str | None:
    counterparty = getattr(event, "counterparty", None)
    return counterparty.account_id if isinstance(counterparty, Counterparty) else None


def _biller_category(event: BaseEvent) -> str | None:
    category = getattr(event, "biller_category", None)
    return category if isinstance(category, str) else None


def _scope_value(event: BaseEvent, key: ScopeKey) -> str | None:
    """Value of the fact's scope key on ``event`` (``None`` when the event has no such key)."""
    match key:
        case "customer":
            return _customer_id(event)
        case "account":
            return _account_id(event)
        case "device":
            return _device_id(event)
        case "counterparty":
            return _counterparty_id(event)
        case "biller":
            return _biller_category(event)


def _amount(event: BaseEvent) -> int | None:
    amount = getattr(event, "amount", None)
    return amount if isinstance(amount, int) else None


def _agent_id(event: BaseEvent) -> str | None:
    return event.agent_id if isinstance(event, MfsCashoutEvent) else None


def _transfer_sender(event: BaseEvent) -> str | None:
    return event.customer.id if isinstance(event, TransferEvent) else None


def _transfer_memo(event: BaseEvent) -> str | None:
    return event.memo if isinstance(event, TransferEvent) else None


def _out_memo(event: BaseEvent) -> str | None:
    return event.memo if isinstance(event, TransferEvent | MfsCashoutEvent) else None


def _reset_method(event: BaseEvent) -> str | None:
    return event.method if isinstance(event, PasswordResetEvent) else None


def _new_device(event: BaseEvent) -> str | None:
    return event.new_device_id if isinstance(event, DeviceChangeEvent) else None


# --------------------------------------------------------------------------------------
# Event predicates (CONTRACT §5.2 source-event column)
# --------------------------------------------------------------------------------------


def _is_money_out(event: BaseEvent) -> bool:
    return isinstance(event, TransferEvent | MfsCashoutEvent | CardTxnEvent | BillPayEvent)


def _is_transfer(event: BaseEvent) -> bool:
    return isinstance(event, TransferEvent)


def _is_out_memo_source(event: BaseEvent) -> bool:
    return isinstance(event, TransferEvent | MfsCashoutEvent)


def _is_card_txn(event: BaseEvent) -> bool:
    return isinstance(event, CardTxnEvent)


def _is_cashout(event: BaseEvent) -> bool:
    return isinstance(event, MfsCashoutEvent)


def _is_bill_pay(event: BaseEvent) -> bool:
    return isinstance(event, BillPayEvent)


def _is_failed_login(event: BaseEvent) -> bool:
    return isinstance(event, LoginEvent) and not event.success


def _is_successful_login(event: BaseEvent) -> bool:
    return isinstance(event, LoginEvent) and event.success


def _is_sim_swap(event: BaseEvent) -> bool:
    return isinstance(event, SimSwapEvent)


def _is_device_change(event: BaseEvent) -> bool:
    return isinstance(event, DeviceChangeEvent)


def _is_password_reset(event: BaseEvent) -> bool:
    return isinstance(event, PasswordResetEvent)


def _is_big_money_out(event: BaseEvent) -> bool:
    amount = _amount(event)
    return (
        _is_money_out(event)
        and _device_id(event) is not None
        and amount is not None
        and amount >= 10000
    )


def _is_small_card_txn(event: BaseEvent) -> bool:
    amount = _amount(event)
    return isinstance(event, CardTxnEvent) and amount is not None and amount <= 100


def _is_new_payee_transfer(event: BaseEvent) -> bool:
    return isinstance(event, TransferEvent) and event.counterparty.first_seen is None


def _any_event(event: BaseEvent) -> bool:
    return True


# --------------------------------------------------------------------------------------
# Visibility + windowed collection
# --------------------------------------------------------------------------------------


def _visible_events(
    ctx: FactContext, *, include_current: bool
) -> Iterator[tuple[datetime, BaseEvent]]:
    """Yield ``(ts, event)`` pairs that are visible to the fact.

    History entries carrying the arriving event's ``seq`` are always skipped (the arriving
    event is compared by ``seq``); ``include_current`` then re-adds the arriving event once.
    """
    current_seq = ctx.event.seq
    for processed in ctx.session.history:
        if processed.seq == current_seq:
            continue
        yield processed.ts, processed.event
    if include_current:
        yield ctx.event.ts, ctx.event


def _collect(
    ctx: FactContext,
    scope: ScopeKey,
    predicate: EventPredicate,
    *,
    minutes: int | None,
    include_current: bool,
) -> list[tuple[datetime, BaseEvent]]:
    """Visible events in ``scope`` that match ``predicate`` and the window.

    ``minutes is None`` means unbounded lookback: every matching event that already happened
    (``ts <= t``) is collected. Future events are never collected.
    """
    scope_value = _scope_value(ctx.event, scope)
    if scope_value is None:
        return []
    t = ctx.event.ts
    matched: list[tuple[datetime, BaseEvent]] = []
    for ts, event in _visible_events(ctx, include_current=include_current):
        if minutes is None:
            if ts > t:
                continue
        elif not _in_window(t, ts, minutes):
            continue
        if _scope_value(event, scope) != scope_value:
            continue
        if not predicate(event):
            continue
        matched.append((ts, event))
    return matched


# --------------------------------------------------------------------------------------
# Fact factories
# --------------------------------------------------------------------------------------


def _minutes_since_fact(scope: ScopeKey, predicate: EventPredicate) -> FactFn:
    """Floor minutes since the latest matching event (unbounded lookback); ``None`` if none."""

    def fact(ctx: FactContext) -> FactValue:
        matched = _collect(ctx, scope, predicate, minutes=None, include_current=False)
        if not matched:
            return None
        latest_ts = max(ts for ts, _event in matched)
        return _floor_minutes(ctx.event.ts, latest_ts)

    return fact


def _latest_fact(
    scope: ScopeKey, predicate: EventPredicate, value_of: Callable[[BaseEvent], FactValue]
) -> FactFn:
    """Attribute of the latest matching event (unbounded lookback); ``None`` if none."""

    def fact(ctx: FactContext) -> FactValue:
        matched = _collect(ctx, scope, predicate, minutes=None, include_current=False)
        if not matched:
            return None
        latest = max(matched, key=lambda item: item[0])
        return value_of(latest[1])

    return fact


def _count_fact(scope: ScopeKey, predicate: EventPredicate, minutes: int) -> FactFn:
    """Count of matching events in the window, current event excluded; defaults to 0."""

    def fact(ctx: FactContext) -> FactValue:
        return len(_collect(ctx, scope, predicate, minutes=minutes, include_current=False))

    return fact


def _sum_fact(
    scope: ScopeKey,
    predicate: EventPredicate,
    minutes: int,
    *,
    include_current: bool = False,
) -> FactFn:
    """Sum of matching money-out amounts in the window; defaults to 0."""

    def fact(ctx: FactContext) -> FactValue:
        total = 0
        for _ts, event in _collect(
            ctx, scope, predicate, minutes=minutes, include_current=include_current
        ):
            amount = _amount(event)
            if amount is not None:
                total += amount
        return total

    return fact


def _max_fact(
    scope: ScopeKey,
    predicate: EventPredicate,
    minutes: int,
    *,
    include_current: bool = False,
) -> FactFn:
    """Max matching money-out amount in the window; ``None`` if none."""

    def fact(ctx: FactContext) -> FactValue:
        maximum: int | None = None
        for _ts, event in _collect(
            ctx, scope, predicate, minutes=minutes, include_current=include_current
        ):
            amount = _amount(event)
            if amount is not None and (maximum is None or amount > maximum):
                maximum = amount
        return maximum

    return fact


def _distinct_fact(
    scope: ScopeKey,
    predicate: EventPredicate,
    value_of: StrExtractor,
    minutes: int,
    *,
    include_current: bool = False,
) -> FactFn:
    """Distinct count of ``value_of`` over matching events in the window; defaults to 0."""

    def fact(ctx: FactContext) -> FactValue:
        values: set[str] = set()
        for _ts, event in _collect(
            ctx, scope, predicate, minutes=minutes, include_current=include_current
        ):
            value = value_of(event)
            if value is not None:
                values.add(value)
        return len(values)

    return fact


# --------------------------------------------------------------------------------------
# CONTRACT §5.2 table
# --------------------------------------------------------------------------------------

WINDOW_FACTS: dict[str, FactFn] = {
    # --- minutes since: latest matching event, unbounded lookback ---
    "f.mins_since_device_change": _minutes_since_fact("customer", _is_device_change),
    "f.mins_since_fail": _minutes_since_fact("customer", _is_failed_login),
    "f.mins_since_login": _minutes_since_fact("customer", _is_successful_login),
    "f.mins_since_out": _minutes_since_fact("account", _is_money_out),
    "f.mins_since_reset": _minutes_since_fact("customer", _is_password_reset),
    "f.mins_since_sim_swap": _minutes_since_fact("customer", _is_sim_swap),
    # --- latest value: latest matching event, unbounded lookback ---
    "f.last_memo": _latest_fact("account", _is_transfer, _transfer_memo),
    "f.last_out_memo": _latest_fact("account", _is_out_memo_source, _out_memo),
    "f.last_reset_method": _latest_fact("customer", _is_password_reset, _reset_method),
    "f.new_device": _latest_fact("customer", _is_device_change, _new_device),
    # --- counts (current excluded) ---
    "f.bills_20m": _count_fact("account", _is_bill_pay, 20),
    "f.card_30m": _count_fact("account", _is_card_txn, 30),
    "f.card_cnt_5m": _count_fact("account", _is_card_txn, 5),
    "f.card_count_10m": _count_fact("account", _is_card_txn, 10),
    "f.card_txn_15m": _count_fact("account", _is_card_txn, 15),
    "f.cash_count_60m": _count_fact("account", _is_cashout, 60),
    "f.cashouts_10m": _count_fact("account", _is_cashout, 10),
    "f.dev_big_60m": _count_fact("device", _is_big_money_out, 60),
    "f.dev_fail_30m": _count_fact("device", _is_failed_login, 30),
    "f.failed_25m": _count_fact("customer", _is_failed_login, 25),
    "f.failed_logins_20m": _count_fact("customer", _is_failed_login, 20),
    "f.failed_logins_30m": _count_fact("customer", _is_failed_login, 30),
    "f.failed_logins_45m": _count_fact("customer", _is_failed_login, 45),
    "f.failed_logins_60m": _count_fact("customer", _is_failed_login, 60),
    "f.out_cnt_60m": _count_fact("account", _is_money_out, 60),
    "f.out_count_10m": _count_fact("account", _is_money_out, 10),
    "f.out_count_15m": _count_fact("account", _is_money_out, 15),
    "f.out_count_20m": _count_fact("account", _is_money_out, 20),
    "f.out_count_25m": _count_fact("account", _is_money_out, 25),
    "f.out_count_30m": _count_fact("account", _is_money_out, 30),
    "f.small_card_10m": _count_fact("account", _is_small_card_txn, 10),
    # --- sums (current excluded unless noted) ---
    "f.cust_amt_60m": _sum_fact("customer", _is_money_out, 60),
    "f.out_new_sum_90m": _sum_fact("account", _is_new_payee_transfer, 90),
    "f.out_sum_15m": _sum_fact("account", _is_money_out, 15),
    "f.out_sum_30m": _sum_fact("account", _is_money_out, 30),
    "f.out_sum_60m": _sum_fact("account", _is_money_out, 60),
    "f.out_sum_90m": _sum_fact("account", _is_money_out, 90),
    "f.out_sum_30m_inc": _sum_fact("account", _is_money_out, 30, include_current=True),
    # --- maxes (current excluded unless noted) ---
    "f.card_max_30m": _max_fact("account", _is_card_txn, 30),
    "f.card_max_120m": _max_fact("account", _is_card_txn, 120, include_current=True),
    "f.cash_max_45m": _max_fact("account", _is_cashout, 45),
    "f.tr_max_60m": _max_fact("account", _is_transfer, 60),
    # --- distinct counts (current excluded unless noted) ---
    "f.agents_90m": _distinct_fact("account", _is_cashout, _agent_id, 90, include_current=True),
    "f.cp_senders_30m": _distinct_fact(
        "counterparty", _is_transfer, _transfer_sender, 30, include_current=True
    ),
    "f.dev_people_60m": _distinct_fact("device", _any_event, _customer_id, 60),
    "f.devices_60m": _distinct_fact("customer", _any_event, _device_id, 60),
    "f.payers_60m": _distinct_fact("biller", _is_bill_pay, _customer_id, 60),
    "f.senders_15m": _distinct_fact(
        "counterparty", _is_transfer, _transfer_sender, 15, include_current=True
    ),
    "f.senders_to_cp_60m": _distinct_fact(
        "counterparty", _is_transfer, _transfer_sender, 60, include_current=True
    ),
}
