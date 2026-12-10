"""Built-in facts (CONTRACT §5.1).

Each callable takes a :class:`~app.facts.types.FactContext` and returns the fact value,
or ``None`` when the fact is *missing* for the current event (CONTRACT §4.3: a missing
fact matches no operator except ``is_missing``).

Scope, taken literally from CONTRACT §5.1 / §6 and the guide's fact table:

* ``account.balance`` and ``txn.amount_pct_of_monthly_avg`` need a money event's
  ``account_id`` / ``amount`` / ``customer``; any other event reads as missing. An
  ``account_id`` that is absent from the session ledger also reads as missing instead of
  raising (the pipeline validates accounts long before facts are computed).
* ``txn.geo_is_home`` exists only for money-out events that carry ``geo`` (``TRANSFER``,
  ``MFS_CASHOUT``); ``CARD_TXN`` / ``BILL_PAY`` and non-money events are missing.
* ``counterparty.*`` facts exist only for ``TRANSFER`` events (explicit in §5.1).
* ``txn.hour`` is defined for every event: it only needs ``ts``.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from app.clock import to_dhaka
from app.facts.types import FactContext, FactFn, FactValue
from app.models.events import (
    BillPayEvent,
    CardTxnEvent,
    MfsCashoutEvent,
    RemittanceInEvent,
    SalaryCreditEvent,
    TransferEvent,
)


def _floor_minutes(delta: timedelta) -> int:
    """Whole minutes, rounded down (CONTRACT §6: ``int(total_seconds() // 60)``)."""
    return int(delta.total_seconds() // 60)


def _account_balance(context: FactContext) -> FactValue:
    """``account.balance``: available balance (``balance - reserved``) of the event account.

    Facts are evaluated after steps 1-2 and before the ledger step (CONTRACT §3), so the
    ledger still holds the pre-event state at computation time.
    """
    event = context.event
    if not isinstance(
        event,
        (
            SalaryCreditEvent,
            RemittanceInEvent,
            TransferEvent,
            MfsCashoutEvent,
            CardTxnEvent,
            BillPayEvent,
        ),
    ):
        return None
    account = context.session.accounts.get(event.account_id)
    if account is None:
        return None
    return account.available


def _txn_hour(context: FactContext) -> FactValue:
    """``txn.hour``: Dhaka clock hour (0-23) of the event ``ts`` (CONTRACT §6)."""
    return to_dhaka(context.event.ts).hour


def _txn_geo_is_home(context: FactContext) -> FactValue:
    """``txn.geo_is_home``: ``event.geo == customer.home_geo`` for money-out events with geo."""
    event = context.event
    if not isinstance(event, (TransferEvent, MfsCashoutEvent)):
        return None
    return event.geo == event.customer.home_geo


def _txn_amount_pct_of_monthly_avg(context: FactContext) -> FactValue:
    """``txn.amount_pct_of_monthly_avg``: ``(amount * 100) // max(1, avg_monthly_out)``."""
    event = context.event
    if not isinstance(
        event,
        (
            SalaryCreditEvent,
            RemittanceInEvent,
            TransferEvent,
            MfsCashoutEvent,
            CardTxnEvent,
            BillPayEvent,
        ),
    ):
        return None
    return (event.amount * 100) // max(1, event.customer.avg_monthly_out)


def _counterparty_is_new(context: FactContext) -> FactValue:
    """``counterparty.is_new``: the payee has never been seen before (``first_seen is null``)."""
    event = context.event
    if not isinstance(event, TransferEvent):
        return None
    return event.counterparty.first_seen is None


def _counterparty_first_seen_days(context: FactContext) -> FactValue:
    """``counterparty.first_seen_days``: Dhaka calendar days from ``first_seen`` to ``ts``."""
    event = context.event
    if not isinstance(event, TransferEvent):
        return None
    first_seen = event.counterparty.first_seen
    if first_seen is None:
        return None
    # A bare date (YYYY-MM-DD) has no time zone; treat it as a Dhaka calendar day.
    if isinstance(first_seen, date) and not isinstance(first_seen, datetime):
        return (to_dhaka(event.ts).date() - first_seen).days
    return (to_dhaka(event.ts).date() - to_dhaka(first_seen).date()).days


def _counterparty_confirmed_fraud(context: FactContext) -> FactValue:
    """``counterparty.confirmed_fraud``: payee flagged FRAUD by an analyst this session."""
    event = context.event
    if not isinstance(event, TransferEvent):
        return None
    return event.counterparty.account_id in context.session.counterparty_fraud


def _counterparty_mins_since_beneficiary_add(context: FactContext) -> FactValue:
    """``counterparty.mins_since_beneficiary_add``: floor minutes since the latest add."""
    event = context.event
    if not isinstance(event, TransferEvent):
        return None
    added_at = context.session.beneficiary_adds.get(
        (event.customer.id, event.counterparty.account_id)
    )
    if added_at is None:
        return None
    return _floor_minutes(event.ts - added_at)


BUILTIN_FACTS: dict[str, FactFn] = {
    "account.balance": _account_balance,
    "txn.hour": _txn_hour,
    "txn.geo_is_home": _txn_geo_is_home,
    "txn.amount_pct_of_monthly_avg": _txn_amount_pct_of_monthly_avg,
    "counterparty.is_new": _counterparty_is_new,
    "counterparty.first_seen_days": _counterparty_first_seen_days,
    "counterparty.confirmed_fraud": _counterparty_confirmed_fraud,
    "counterparty.mins_since_beneficiary_add": _counterparty_mins_since_beneficiary_add,
}
