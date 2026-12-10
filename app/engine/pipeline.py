"""Decision pipeline — CONTRACT §3 (the 7 steps), §4.6 (explanation), §8 (ledger).

``process_event`` is synchronous by contract: every ledger mutation and the
history append already happen under the session (and account) locks that the
session machine holds (``app.engine.session.submit``, §9). Caching the response
under its ``seq`` is the caller's job, because only the session machine knows
whether the event was processed in order or drained out of the buffer.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Literal, cast

from app.clock import to_dhaka
from app.facts.registry import compute_facts
from app.facts.types import FactValue
from app.models.decision import Decision, FreezeAction
from app.models.envelope import BaseEvent
from app.models.events import (
    AnalystVerdictEvent,
    BeneficiaryAddEvent,
    BillPayEvent,
    CardTxnEvent,
    Event,
    MfsCashoutEvent,
    RemittanceInEvent,
    SalaryCreditEvent,
    SessionEndEvent,
    TransferEvent,
)
from app.models.state_types import Account, Hold, ProcessedEvent, SessionState
from app.rules.evaluate import EvalResult, evaluate

__all__ = ["format_fact_value", "process_event"]

type DecisionCode = Literal["APPROVE", "HOLD", "DECLINE"]
type MoneyOutEvent = TransferEvent | MfsCashoutEvent | CardTxnEvent | BillPayEvent

#: ``event.*`` leaves are rule-language facts (§4.4) but never response facts:
#: §3 step 7 and §4.6 list built-ins and ``f.*`` only, and the Night_0 fixture
#: omits ``event.amount`` from ``facts``/``explanation``.
_EVENT_FACT_PREFIX = "event."

_PLAIN_STRING = re.compile(r"[A-Za-z0-9_./-]+")


def process_event(event: BaseEvent, session: SessionState, now: datetime) -> Decision:
    """Run one event through the pipeline and return its decision (§3).

    The event is appended to ``session.history`` first: §5.2 pins that the
    arriving event is visible to the windowed facts and compared by ``seq``, so
    "exclude current" skips it while "include current" sees it exactly once.
    """
    session.history.append(ProcessedEvent(seq=event.seq, ts=event.ts, event=cast("Event", event)))

    if isinstance(event, (SalaryCreditEvent, RemittanceInEvent)):
        return _money_in(session, event)
    if isinstance(event, (TransferEvent, MfsCashoutEvent, CardTxnEvent, BillPayEvent)):
        return _money_out(session, event, now)
    return _non_money(session, event)


# --------------------------------------------------------------------------- #
# Non-money events (§3, §8)
# --------------------------------------------------------------------------- #


def _non_money(session: SessionState, event: BaseEvent) -> Decision:
    """``ACK`` for every control/security/review event, side effects applied first."""
    if isinstance(event, AnalystVerdictEvent):
        _apply_verdict(session, event)
    elif isinstance(event, BeneficiaryAddEvent):
        # Record the (customer, payee) add so ``counterparty.mins_since_beneficiary_add``
        # can measure "minutes since this customer last added this payee" (§5.1).
        # The latest add for the pair wins (§5.1 "latest BENEFICIARY_ADD").
        session.beneficiary_adds[(event.customer.id, event.beneficiary.account_id)] = event.ts
    elif isinstance(event, SessionEndEvent):
        session.closed = True
    return Decision(decision="ACK", reason_codes=["NONE"], matched_rules=[], actions=[])


def _apply_verdict(session: SessionState, event: AnalystVerdictEvent) -> None:
    """Apply an analyst verdict to the referenced event's ledger state (CONTRACT §8).

    ``ref_seq`` is validated to reference a processed event by the orchestrator
    (§1 ``400 INVALID_FIELD``); an unprocessed reference is a no-op here.
    """
    referenced = _processed_event(session, event.ref_seq)
    if referenced is None:
        return

    account_id = _money_account_id(referenced)
    account = None if account_id is None else session.accounts.get(account_id)
    hold = None if account is None else account.holds.get(event.ref_seq)
    if account is not None and hold is not None:
        account.reserved -= hold.amount
        if event.verdict == "LEGIT":
            account.balance -= hold.amount
            if hold.counterparty_id is not None:
                receiver = session.accounts.get(hold.counterparty_id)
                if receiver is not None:
                    receiver.balance += hold.amount
        del account.holds[event.ref_seq]

    if event.verdict == "FRAUD" and isinstance(referenced, TransferEvent):
        session.counterparty_fraud.add(referenced.counterparty.account_id)


def _processed_event(session: SessionState, seq: int) -> BaseEvent | None:
    """The processed event with ``seq``, or ``None`` when it is not in history."""
    for processed in reversed(session.history):
        if processed.seq == seq:
            return processed.event
    return None


# --------------------------------------------------------------------------- #
# Money-In (§3)
# --------------------------------------------------------------------------- #


def _money_in(session: SessionState, event: SalaryCreditEvent | RemittanceInEvent) -> Decision:
    """Credit ``amount`` immediately — even when the account is frozen — then stop."""
    account = _account(session, event.account_id)
    account.balance += event.amount
    return Decision(
        decision="APPROVE",
        reason_codes=["NONE"],
        matched_rules=[],
        actions=[],
        balance_after=account.available,
    )


# --------------------------------------------------------------------------- #
# Money-Out (§3 steps 1-7)
# --------------------------------------------------------------------------- #


def _money_out(session: SessionState, event: MoneyOutEvent, now: datetime) -> Decision:
    """Run the seven-step money-out pipeline in contract order."""
    account = _account(session, event.account_id)
    amount = event.amount

    # 1. Frozen account — no facts, no explanation (§3).
    if account.frozen:
        return _stop("DECLINE", "ACCOUNT_FROZEN", account)
    # 2. Insufficient funds — no facts, no explanation (§3).
    if account.available < amount:
        return _stop("DECLINE", "INSUFFICIENT_FUNDS", account)

    # 3. Rule engine over the facts read by the live ruleset.
    facts = _rule_facts(session, event, now)
    result = evaluate(session.ruleset, facts, event)
    decision = _decision_code(result.decision)
    reason_codes = list(result.reason_codes)

    # 4. Hold capacity for the event's Dhaka clock hour (only final HOLDs count).
    hour = to_dhaka(event.ts).hour
    holds_this_hour = session.holds_by_hour.get(hour, 0)
    if decision == "HOLD" and holds_this_hour >= session.config.hold_capacity_per_hour:
        decision = "APPROVE"
        reason_codes = ["HOLD_CAPACITY_EXCEEDED"]

    # 5. Freeze action (and the permanent freeze of §8) on a final DECLINE.
    actions: list[FreezeAction] = []
    if decision == "DECLINE" and result.freeze:
        account.frozen = True
        actions.append(FreezeAction(account_id=event.account_id))

    # 6. Ledger effect.
    if decision == "APPROVE":
        account.balance -= amount
        receiver = _internal_receiver(event)
        if receiver is not None:
            _account(session, receiver).balance += amount
    elif decision == "HOLD":
        account.reserved += amount
        account.holds[event.seq] = Hold(
            amount=amount,
            ts=event.ts,
            rail=_rail(event),
            counterparty_id=_internal_receiver(event),
        )
        session.holds_by_hour[hour] = holds_this_hour + 1

    # 7. Response assembly.
    explanation, response_facts = _explain(decision, reason_codes, result, facts)
    return Decision(
        decision=decision,
        reason_codes=reason_codes,
        matched_rules=list(result.matched_rules),
        actions=actions,
        balance_after=account.available,
        facts=response_facts,
        explanation=explanation,
    )


def _stop(decision: DecisionCode, reason: str, account: Account) -> Decision:
    """A pipeline stop before the rule engine ran: no ``facts``, no ``explanation``."""
    return Decision(
        decision=decision,
        reason_codes=[reason],
        matched_rules=[],
        actions=[],
        balance_after=account.available,
    )


def _decision_code(value: str) -> DecisionCode:
    """Map a rule outcome to a money-out decision; anything unknown fails closed."""
    if value == "APPROVE":
        return "APPROVE"
    if value == "HOLD":
        return "HOLD"
    return "DECLINE"


def _account(session: SessionState, account_id: str) -> Account:
    """The session's ledger for ``account_id`` (the orchestrator rejects the rest, §1)."""
    account = session.accounts.get(account_id)
    if account is None:
        raise KeyError(f"account {account_id!r} is not configured in {session.session_id!r}")
    return account


def _money_account_id(event: BaseEvent) -> str | None:
    """``account_id`` of a money event, ``None`` for every other event type."""
    account_id = getattr(event, "account_id", None)
    return account_id if isinstance(account_id, str) else None


def _internal_receiver(event: BaseEvent) -> str | None:
    """Counterparty credited immediately by an ``INTERNAL`` APPROVE (§8)."""
    if isinstance(event, TransferEvent) and event.rail == "INTERNAL":
        return event.counterparty.account_id
    return None


def _rail(event: MoneyOutEvent) -> str:
    """Rail recorded on a hold: the transfer rail, or the event type for non-rails."""
    return event.rail if isinstance(event, TransferEvent) else event.type


# --------------------------------------------------------------------------- #
# Facts (§3 step 7, §5)
# --------------------------------------------------------------------------- #


def _rule_facts(session: SessionState, event: MoneyOutEvent, now: datetime) -> dict[str, FactValue]:
    """``compute_facts`` output plus the ``event.*`` values its leaves depend on.

    ``app.facts.registry`` serves the §5.1 built-ins and the §5.2 windowed
    features; the ``event.*`` leaves of §4.4 (today only ``event.amount``, from
    the "amount is at least N taka" family) have no registered function there and
    would read as *missing* — i.e. permanently false for every rule. Filling them
    here keeps the rule language usable without touching another track's module;
    a value the registry does compute is never overwritten.
    """
    facts: dict[str, FactValue] = dict(compute_facts(session, event, session.ruleset, now))
    if facts.get("event.amount") is None:
        facts["event.amount"] = event.amount
    return facts


# --------------------------------------------------------------------------- #
# Explanation (§4.6)
# --------------------------------------------------------------------------- #


def format_fact_value(value: FactValue) -> str:
    """Render one fact value exactly as §4.6 pins it."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, str):
        if _PLAIN_STRING.fullmatch(value):
            return value
        return json.dumps(value, ensure_ascii=False)
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def _response_facts(facts: dict[str, FactValue]) -> dict[str, FactValue]:
    """Drop the ``event.*`` leaves: response facts are the built-ins and ``f.*``."""
    return {
        name: value for name, value in facts.items() if not name.startswith(_EVENT_FACT_PREFIX)
    }


def _explain(
    decision: DecisionCode,
    reason_codes: list[str],
    result: EvalResult,
    facts: dict[str, FactValue],
) -> tuple[str, dict[str, FactValue] | None]:
    """Build the §4.6 explanation plus the response ``facts`` object.

    A rule match names the *winning* rule (the last matched rule whose decision
    is the final decision); the default path names no rule and omits ``facts``
    entirely (§4.6). Both strings use the *final* decision and reason, so a
    hold-capacity override is reflected (§4.6).
    """
    reason = reason_codes[0] if reason_codes else "NONE"
    if not result.matched_rules:
        return f"{decision} by default ({reason})", None
    matched = result.winning_rule if result.winning_rule is not None else result.matched_rules[-1]
    response_facts = _response_facts(facts)
    if not response_facts:
        return f"{decision} by {matched} ({reason})", None
    rendered = ", ".join(
        f"{name}={format_fact_value(value)}" for name, value in response_facts.items()
    )
    return f"{decision} by {matched} ({reason}); facts: {rendered}.", response_facts
