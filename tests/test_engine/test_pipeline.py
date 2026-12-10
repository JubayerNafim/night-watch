"""Decision pipeline unit tests — CONTRACT §3 (7 steps), §4.6, §8.

The rulesets are hand-built ``CompiledRule`` objects (no parser involved), so
these tests pin the pipeline: early stops, hold capacity, freeze action, ledger
effects, verdicts and the exact explanation/wire shape.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Literal

from app.engine.pipeline import format_fact_value, process_event
from app.models.decision import Decision
from app.models.events import (
    AccountConfig,
    AnalystVerdictEvent,
    BeneficiaryAddEvent,
    BillPayEvent,
    CardTxnEvent,
    Counterparty,
    Customer,
    DefaultOutcome,
    DeviceChangeEvent,
    LoginEvent,
    Merchant,
    MfsCashoutEvent,
    PasswordResetEvent,
    RemittanceInEvent,
    RulesConfig,
    RulesUpdateEvent,
    SalaryCreditEvent,
    SessionConfig,
    SessionEndEvent,
    SessionStartEvent,
    SimSwapEvent,
    TransferEvent,
)
from app.models.rules_ast import AllCond, CompiledRule, Leaf, RuleSet, ThenClause
from app.models.state_types import Account, SessionState

type Rail = Literal["NPSB", "BEFTN", "RTGS", "INTERNAL"]

DHAKA = timezone(timedelta(hours=6))
BASE = datetime(2026, 12, 10, 22, 30, tzinfo=DHAKA)
SESSION_ID = "S-PIPELINE"

ACK_BODY: dict[str, object] = {
    "decision": "ACK",
    "reason_codes": ["NONE"],
    "matched_rules": [],
    "actions": [],
}

CUSTOMER = Customer(
    id="C-1",
    segment="SALARIED",
    age_band="26-35",
    avg_monthly_out=30000,
    home_geo="Rajshahi",
    account_age_days=1460,
    last_active_days=1,
)

COUNTERPARTY = Counterparty(
    account_id="A-2", bank="Eastern Bank", name="Rakib Traders", first_seen=None
)


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #


def _config(hold_capacity_per_hour: int = 5) -> SessionConfig:
    return SessionConfig(
        night_start=BASE,
        night_end=BASE + timedelta(hours=6),
        hold_capacity_per_hour=hold_capacity_per_hour,
        gap_timeout_ms=1500,
        accounts=[
            AccountConfig(account_id="A-1", customer_id="C-1", balance=100_000),
            AccountConfig(account_id="A-2", customer_id="C-2", balance=5_000),
        ],
        rules=RulesConfig(
            version="T-1",
            default=DefaultOutcome(decision="APPROVE", reason="NONE"),
            rules=[],
        ),
    )


def _ruleset(*rules: CompiledRule, decision: str = "APPROVE", reason: str = "NONE") -> RuleSet:
    return RuleSet(
        version="T-1",
        default=ThenClause(decision=decision, reason=reason),
        rules=rules,
    )


def _session(
    ruleset: RuleSet,
    *,
    balance: int = 100_000,
    receiver_balance: int = 5_000,
    hold_capacity_per_hour: int = 5,
) -> SessionState:
    return SessionState(
        session_id=SESSION_ID,
        config=_config(hold_capacity_per_hour),
        accounts={
            "A-1": Account(account_id="A-1", balance=balance),
            "A-2": Account(account_id="A-2", balance=receiver_balance),
        },
        ruleset=ruleset,
    )


def _at(seq: int) -> datetime:
    return BASE + timedelta(minutes=seq)


def _transfer(
    seq: int,
    *,
    amount: int = 1000,
    rail: Rail = "NPSB",
    geo: str = "Dhaka",
    account_id: str = "A-1",
    counterparty: str = "A-2",
) -> TransferEvent:
    ts = _at(seq)
    return TransferEvent(
        session_id=SESSION_ID,
        seq=seq,
        type="TRANSFER",
        ts=ts,
        received_at=ts,
        customer=CUSTOMER,
        account_id=account_id,
        amount=amount,
        rail=rail,
        device_id="D-1",
        geo=geo,
        counterparty=COUNTERPARTY.model_copy(update={"account_id": counterparty}),
        memo="invest bonus",
    )


def _cashout(seq: int, *, amount: int = 1000, geo: str = "Dhaka") -> MfsCashoutEvent:
    ts = _at(seq)
    return MfsCashoutEvent(
        session_id=SESSION_ID,
        seq=seq,
        type="MFS_CASHOUT",
        ts=ts,
        received_at=ts,
        customer=CUSTOMER,
        account_id="A-1",
        amount=amount,
        agent_id="AG-1",
        geo=geo,
        memo=None,
    )


def _card(seq: int, *, amount: int = 1000) -> CardTxnEvent:
    ts = _at(seq)
    return CardTxnEvent(
        session_id=SESSION_ID,
        seq=seq,
        type="CARD_TXN",
        ts=ts,
        received_at=ts,
        customer=CUSTOMER,
        account_id="A-1",
        amount=amount,
        card_id="CARD-1",
        merchant=Merchant(id="M-1", category="GROCERY", country="BD"),
        entry_mode="ONLINE",
    )


def _bill(seq: int, *, amount: int = 1000) -> BillPayEvent:
    ts = _at(seq)
    return BillPayEvent(
        session_id=SESSION_ID,
        seq=seq,
        type="BILL_PAY",
        ts=ts,
        received_at=ts,
        customer=CUSTOMER,
        account_id="A-1",
        amount=amount,
        biller_category="UTILITY",
    )


def _salary(seq: int, *, amount: int = 5000) -> SalaryCreditEvent:
    ts = _at(seq)
    return SalaryCreditEvent(
        session_id=SESSION_ID,
        seq=seq,
        type="SALARY_CREDIT",
        ts=ts,
        received_at=ts,
        customer=CUSTOMER,
        account_id="A-1",
        amount=amount,
        source="EMPLOYER",
    )


def _remittance(seq: int, *, amount: int = 5000) -> RemittanceInEvent:
    ts = _at(seq)
    return RemittanceInEvent(
        session_id=SESSION_ID,
        seq=seq,
        type="REMITTANCE_IN",
        ts=ts,
        received_at=ts,
        customer=CUSTOMER,
        account_id="A-1",
        amount=amount,
        source_country="UAE",
    )


def _login(seq: int, *, success: bool = False) -> LoginEvent:
    ts = _at(seq)
    return LoginEvent(
        session_id=SESSION_ID,
        seq=seq,
        type="LOGIN",
        ts=ts,
        received_at=ts,
        customer=CUSTOMER,
        device_id="D-1",
        geo="Dhaka",
        success=success,
    )


def _sim_swap(seq: int) -> SimSwapEvent:
    ts = _at(seq)
    return SimSwapEvent(
        session_id=SESSION_ID,
        seq=seq,
        type="SIM_SWAP",
        ts=ts,
        received_at=ts,
        customer=CUSTOMER,
    )


def _device_change(seq: int) -> DeviceChangeEvent:
    ts = _at(seq)
    return DeviceChangeEvent(
        session_id=SESSION_ID,
        seq=seq,
        type="DEVICE_CHANGE",
        ts=ts,
        received_at=ts,
        customer=CUSTOMER,
        old_device_id="D-1",
        new_device_id="D-2",
    )


def _password_reset(seq: int) -> PasswordResetEvent:
    ts = _at(seq)
    return PasswordResetEvent(
        session_id=SESSION_ID,
        seq=seq,
        type="PASSWORD_RESET",
        ts=ts,
        received_at=ts,
        customer=CUSTOMER,
        device_id="D-1",
        method="OTP",
    )


def _beneficiary_add(seq: int) -> BeneficiaryAddEvent:
    ts = _at(seq)
    return BeneficiaryAddEvent(
        session_id=SESSION_ID,
        seq=seq,
        type="BENEFICIARY_ADD",
        ts=ts,
        received_at=ts,
        customer=CUSTOMER,
        beneficiary=COUNTERPARTY,
    )


def _session_end(seq: int) -> SessionEndEvent:
    ts = _at(seq)
    return SessionEndEvent(
        session_id=SESSION_ID, seq=seq, type="SESSION_END", ts=ts, received_at=ts
    )


def _verdict(seq: int, ref_seq: int, verdict: Literal["FRAUD", "LEGIT"]) -> AnalystVerdictEvent:
    ts = _at(seq)
    return AnalystVerdictEvent(
        session_id=SESSION_ID,
        seq=seq,
        type="ANALYST_VERDICT",
        ts=ts,
        received_at=ts,
        ref_seq=ref_seq,
        verdict=verdict,
    )


def _run(event: object, session: SessionState) -> Decision:
    assert isinstance(
        event,
        (
            SessionStartEvent,
            RulesUpdateEvent,
            SessionEndEvent,
            LoginEvent,
            SimSwapEvent,
            DeviceChangeEvent,
            PasswordResetEvent,
            BeneficiaryAddEvent,
            AnalystVerdictEvent,
            SalaryCreditEvent,
            RemittanceInEvent,
            TransferEvent,
            MfsCashoutEvent,
            CardTxnEvent,
            BillPayEvent,
        ),
    )
    return process_event(event, session, event.ts)


HOLD_RULE = CompiledRule(
    id="R-HOLD",
    priority=10,
    enabled=True,
    when=Leaf(fact="txn.geo_is_home", op="eq", value=False),
    then=ThenClause(decision="HOLD", reason="ACCOUNT_TAKEOVER"),
)

DECLINE_FREEZE_RULE = CompiledRule(
    id="R-FREEZE",
    priority=10,
    enabled=True,
    when=AllCond(
        (
            Leaf(fact="event.amount", op="gte", value=50000),
            Leaf(fact="account.balance", op="gte", value=0),
        )
    ),
    then=ThenClause(decision="DECLINE", reason="MULE_ACTIVITY", freeze=True),
    stop=True,
)


# --------------------------------------------------------------------------- #
# Non-money events (§3)
# --------------------------------------------------------------------------- #


def test_non_money_events_return_the_exact_ack_body() -> None:
    session = _session(_ruleset())
    events = [
        _login(1),
        _sim_swap(2),
        _device_change(3),
        _password_reset(4),
        _beneficiary_add(5),
    ]
    for event in events:
        decision = _run(event, session)
        assert decision.to_wire() == ACK_BODY


def test_session_start_and_rules_update_ack() -> None:
    session = _session(_ruleset())
    start = SessionStartEvent(
        session_id=SESSION_ID,
        seq=1,
        type="SESSION_START",
        ts=BASE,
        received_at=BASE,
        config=_config(),
    )
    update = RulesUpdateEvent(
        session_id=SESSION_ID,
        seq=2,
        type="RULES_UPDATE",
        ts=_at(2),
        received_at=_at(2),
        rules=_config().rules,
    )

    assert _run(start, session).to_wire() == ACK_BODY
    assert _run(update, session).to_wire() == ACK_BODY


def test_session_end_acks_and_closes_the_session() -> None:
    session = _session(_ruleset())

    decision = _run(_session_end(1), session)

    assert decision.to_wire() == ACK_BODY
    assert session.closed is True


def test_history_records_the_arriving_event() -> None:
    session = _session(_ruleset())

    _run(_login(1), session)

    assert [processed.seq for processed in session.history] == [1]


# --------------------------------------------------------------------------- #
# Money-In (§3)
# --------------------------------------------------------------------------- #


def test_salary_credit_credits_even_a_frozen_account() -> None:
    session = _session(_ruleset())
    session.accounts["A-1"].frozen = True

    decision = _run(_salary(1, amount=5000), session)

    assert decision.to_wire() == {
        "decision": "APPROVE",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
        "balance_after": 105_000,
    }
    assert session.accounts["A-1"].balance == 105_000


def test_remittance_in_credits_the_available_balance() -> None:
    session = _session(_ruleset(), balance=1000)
    session.accounts["A-1"].reserved = 500

    decision = _run(_remittance(1, amount=5000), session)

    assert decision.balance_after == 5500
    assert decision.facts is None
    assert decision.explanation is None


# --------------------------------------------------------------------------- #
# Money-Out steps 1-2: the early stops (§3)
# --------------------------------------------------------------------------- #


def test_frozen_account_declines_before_the_rule_engine() -> None:
    session = _session(_ruleset(DECLINE_FREEZE_RULE))
    session.accounts["A-1"].frozen = True

    decision = _run(_transfer(1, amount=60_000), session)

    assert decision.to_wire() == {
        "decision": "DECLINE",
        "reason_codes": ["ACCOUNT_FROZEN"],
        "matched_rules": [],
        "actions": [],
        "balance_after": 100_000,
    }
    assert decision.facts is None
    assert decision.explanation is None


def test_insufficient_funds_declines_before_the_rule_engine() -> None:
    session = _session(_ruleset(DECLINE_FREEZE_RULE), balance=5000)
    session.accounts["A-1"].reserved = 4000

    decision = _run(_transfer(1, amount=2000), session)

    assert decision.to_wire() == {
        "decision": "DECLINE",
        "reason_codes": ["INSUFFICIENT_FUNDS"],
        "matched_rules": [],
        "actions": [],
        "balance_after": 1000,
    }
    assert decision.explanation is None


# --------------------------------------------------------------------------- #
# Money-Out step 3-7 (§3)
# --------------------------------------------------------------------------- #


def test_default_outcome_approves_and_debits() -> None:
    session = _session(_ruleset(decision="APPROVE", reason="NONE"))

    decision = _run(_transfer(1, amount=1000), session)

    assert decision.to_wire() == {
        "decision": "APPROVE",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
        "balance_after": 99_000,
        "explanation": "APPROVE by default (NONE)",
    }
    assert session.accounts["A-1"].balance == 99_000


def test_hold_reserves_the_amount_and_records_the_hold() -> None:
    session = _session(_ruleset(HOLD_RULE))

    decision = _run(_transfer(1, amount=15_000), session)

    account = session.accounts["A-1"]
    assert decision.decision == "HOLD"
    assert decision.reason_codes == ["ACCOUNT_TAKEOVER"]
    assert decision.matched_rules == ["R-HOLD"]
    assert decision.actions == []
    assert decision.balance_after == 85_000
    assert account.balance == 100_000
    assert account.reserved == 15_000
    assert account.holds[1].amount == 15_000
    assert account.holds[1].ts == _at(1)
    assert account.holds[1].rail == "NPSB"
    assert account.holds[1].counterparty_id is None
    assert session.holds_by_hour == {22: 1}
    assert decision.facts == {"txn.geo_is_home": False}
    assert decision.explanation == (
        "HOLD by R-HOLD (ACCOUNT_TAKEOVER); facts: txn.geo_is_home=false."
    )


def test_decline_with_a_freezing_rule_sets_the_freeze_action() -> None:
    session = _session(_ruleset(DECLINE_FREEZE_RULE))

    decision = _run(_transfer(1, amount=60_000), session)

    assert decision.decision == "DECLINE"
    assert decision.reason_codes == ["MULE_ACTIVITY"]
    assert decision.matched_rules == ["R-FREEZE"]
    assert [action.model_dump(mode="json") for action in decision.actions] == [
        {"type": "FREEZE", "account_id": "A-1"}
    ]
    assert session.accounts["A-1"].frozen is True
    assert session.accounts["A-1"].balance == 100_000
    assert decision.balance_after == 100_000
    assert decision.facts == {"account.balance": 100_000}
    assert decision.explanation == (
        "DECLINE by R-FREEZE (MULE_ACTIVITY); facts: account.balance=100000."
    )


def test_decline_without_a_freezing_rule_has_no_actions() -> None:
    plain_decline = CompiledRule(
        id="R-PLAIN",
        priority=10,
        enabled=True,
        when=Leaf(fact="event.amount", op="gte", value=1000),
        then=ThenClause(decision="DECLINE", reason="CARD_TESTING"),
    )
    session = _session(_ruleset(plain_decline))

    decision = _run(_transfer(1, amount=1000), session)

    assert decision.decision == "DECLINE"
    assert decision.actions == []
    assert session.accounts["A-1"].frozen is False
    assert session.accounts["A-1"].balance == 100_000


def test_a_rule_reading_only_event_leaves_omits_the_facts_key() -> None:
    event_only = CompiledRule(
        id="R-AMOUNT",
        priority=10,
        enabled=True,
        when=Leaf(fact="event.amount", op="gte", value=50000),
        then=ThenClause(decision="DECLINE", reason="MULE_ACTIVITY"),
    )
    session = _session(_ruleset(event_only))

    decision = _run(_transfer(1, amount=60_000), session)

    assert decision.decision == "DECLINE"
    assert decision.facts is None
    assert decision.explanation == "DECLINE by R-AMOUNT (MULE_ACTIVITY)"
    assert "facts" not in decision.to_wire()


def test_last_matched_rule_wins_without_stop() -> None:
    first = CompiledRule(
        id="R-1",
        priority=10,
        enabled=True,
        when=Leaf(fact="event.amount", op="gte", value=1),
        then=ThenClause(decision="APPROVE", reason="NONE"),
    )
    second = CompiledRule(
        id="R-2",
        priority=20,
        enabled=True,
        when=Leaf(fact="event.amount", op="gte", value=1),
        then=ThenClause(decision="HOLD", reason="ACCOUNT_TAKEOVER"),
    )
    session = _session(_ruleset(first, second))

    decision = _run(_transfer(1, amount=1000), session)

    assert decision.matched_rules == ["R-1", "R-2"]
    assert decision.decision == "HOLD"
    assert decision.reason_codes == ["ACCOUNT_TAKEOVER"]


# --------------------------------------------------------------------------- #
# Hold capacity (§3 step 4)
# --------------------------------------------------------------------------- #


def test_hold_capacity_override_approves_and_keeps_matched_rules() -> None:
    session = _session(_ruleset(HOLD_RULE), hold_capacity_per_hour=1)

    first = _run(_transfer(1, amount=1000), session)
    second = _run(_transfer(2, amount=2000), session)

    assert first.decision == "HOLD"
    assert second.decision == "APPROVE"
    assert second.reason_codes == ["HOLD_CAPACITY_EXCEEDED"]
    assert second.matched_rules == ["R-HOLD"]
    assert second.explanation == (
        "APPROVE by R-HOLD (HOLD_CAPACITY_EXCEEDED); facts: txn.geo_is_home=false."
    )
    # The overridden HOLD never counts: only one final HOLD was recorded (§3).
    assert session.holds_by_hour == {22: 1}
    # And it takes the APPROVE ledger path.
    assert session.accounts["A-1"].reserved == 1000
    assert session.accounts["A-1"].balance == 98_000
    assert second.balance_after == 97_000


def test_zero_hold_capacity_approves_every_hold() -> None:
    session = _session(_ruleset(HOLD_RULE), hold_capacity_per_hour=0)

    decision = _run(_transfer(1, amount=1000), session)

    assert decision.decision == "APPROVE"
    assert decision.reason_codes == ["HOLD_CAPACITY_EXCEEDED"]
    assert session.holds_by_hour == {}


def test_hold_capacity_is_scoped_to_the_dhaka_hour() -> None:
    session = _session(_ruleset(HOLD_RULE), hold_capacity_per_hour=1)

    _run(_transfer(1, amount=1000), session)
    # seq 61 lands one hour later (23:31) and gets its own hourly budget.
    later = TransferEvent(
        session_id=SESSION_ID,
        seq=61,
        type="TRANSFER",
        ts=BASE + timedelta(hours=1, minutes=1),
        received_at=BASE + timedelta(hours=1, minutes=1),
        customer=CUSTOMER,
        account_id="A-1",
        amount=1000,
        rail="NPSB",
        device_id="D-1",
        geo="Dhaka",
        counterparty=COUNTERPARTY,
        memo=None,
    )

    decision = _run(later, session)

    assert decision.decision == "HOLD"
    assert session.holds_by_hour == {22: 1, 23: 1}


# --------------------------------------------------------------------------- #
# INTERNAL transfers (§8)
# --------------------------------------------------------------------------- #


def test_internal_approve_credits_the_receiver_immediately() -> None:
    session = _session(_ruleset(decision="APPROVE"))

    decision = _run(_transfer(1, amount=1000, rail="INTERNAL"), session)

    assert decision.decision == "APPROVE"
    assert session.accounts["A-1"].balance == 99_000
    assert session.accounts["A-2"].balance == 6000
    assert decision.balance_after == 99_000


def test_internal_hold_leaves_the_receiver_untouched() -> None:
    session = _session(_ruleset(HOLD_RULE))

    decision = _run(_transfer(1, amount=1000, rail="INTERNAL"), session)

    assert decision.decision == "HOLD"
    assert session.accounts["A-1"].reserved == 1000
    assert session.accounts["A-2"].balance == 5000
    assert session.accounts["A-1"].holds[1].counterparty_id == "A-2"
    assert session.accounts["A-1"].holds[1].rail == "INTERNAL"


def test_non_rail_money_out_records_the_event_type_as_rail() -> None:
    session = _session(_ruleset(HOLD_RULE))

    _run(_cashout(1, amount=1000), session)

    assert session.accounts["A-1"].holds[1].rail == "MFS_CASHOUT"


# --------------------------------------------------------------------------- #
# Analyst verdicts (§8)
# --------------------------------------------------------------------------- #


def _held_internal_transfer(hold_capacity_per_hour: int = 5) -> SessionState:
    session = _session(_ruleset(HOLD_RULE), hold_capacity_per_hour=hold_capacity_per_hour)
    held = _run(_transfer(1, amount=1000, rail="INTERNAL"), session)
    assert held.decision == "HOLD"
    return session


def test_verdict_legit_settles_the_hold_and_pays_the_receiver() -> None:
    session = _held_internal_transfer()

    decision = _run(_verdict(2, 1, "LEGIT"), session)

    account = session.accounts["A-1"]
    assert decision.to_wire() == ACK_BODY
    assert account.reserved == 0
    assert account.balance == 99_000
    assert account.holds == {}
    assert session.accounts["A-2"].balance == 6000
    assert session.holds_by_hour == {22: 1}


def test_verdict_fraud_releases_the_hold() -> None:
    session = _held_internal_transfer()

    decision = _run(_verdict(2, 1, "FRAUD"), session)

    account = session.accounts["A-1"]
    assert decision.to_wire() == ACK_BODY
    assert account.reserved == 0
    assert account.balance == 100_000
    assert account.holds == {}
    assert session.accounts["A-2"].balance == 5000


def test_verdict_fraud_on_a_declined_transfer_flags_the_counterparty() -> None:
    session = _session(_ruleset(DECLINE_FREEZE_RULE))
    declined = _run(_transfer(1, amount=60_000), session)
    assert declined.decision == "DECLINE"

    decision = _run(_verdict(2, 1, "FRAUD"), session)

    assert decision.to_wire() == ACK_BODY
    assert session.counterparty_fraud == {"A-2"}
    assert session.accounts["A-1"].balance == 100_000


def test_verdict_legit_on_a_declined_transfer_only_acks() -> None:
    session = _session(_ruleset(DECLINE_FREEZE_RULE))
    _run(_transfer(1, amount=60_000), session)

    decision = _run(_verdict(2, 1, "LEGIT"), session)

    assert decision.to_wire() == ACK_BODY
    assert session.counterparty_fraud == set()
    assert session.accounts["A-1"].balance == 100_000


def test_verdict_with_an_unprocessed_reference_is_a_noop() -> None:
    session = _session(_ruleset())

    decision = _run(_verdict(1, 99, "LEGIT"), session)

    assert decision.to_wire() == ACK_BODY
    assert session.accounts["A-1"].balance == 100_000
    assert session.counterparty_fraud == set()


# --------------------------------------------------------------------------- #
# Explanation formatting (§4.6)
# --------------------------------------------------------------------------- #


def test_format_fact_value_follows_contract_section_4_6() -> None:
    assert format_fact_value(True) == "true"
    assert format_fact_value(False) == "false"
    assert format_fact_value(0) == "0"
    assert format_fact_value(-15) == "-15"
    assert format_fact_value(1.5) == "1.5"
    assert format_fact_value(1.0) == "1.0"
    assert format_fact_value(None) == "null"
    assert format_fact_value("invest_bonus") == "invest_bonus"
    assert format_fact_value("NPSB") == "NPSB"
    assert format_fact_value("UAE/2026-12") == "UAE/2026-12"
    assert format_fact_value("2026-12-10T22:30:00+06:00") == '"2026-12-10T22:30:00+06:00"'
    assert format_fact_value("invest bonus") == '"invest bonus"'
    assert format_fact_value("দুই টাকা") == '"দুই টাকা"'
    assert format_fact_value("") == '""'
    assert format_fact_value(["NPSB", "BEFTN"]) == '["NPSB","BEFTN"]'


def test_explanation_renders_every_fact_kind() -> None:
    mixed = CompiledRule(
        id="R-MIXED",
        priority=10,
        enabled=True,
        when=AllCond(
            (
                Leaf(fact="event.amount", op="gte", value=1),
                Leaf(fact="account.balance", op="gte", value=0),
                Leaf(fact="txn.geo_is_home", op="eq", value=False),
                Leaf(fact="f.out_count_10m", op="gte", value=0),
            )
        ),
        then=ThenClause(decision="HOLD", reason="MULE_ACTIVITY"),
    )
    session = _session(_ruleset(mixed))

    decision = _run(_transfer(1, amount=1000), session)

    assert decision.facts == {
        "account.balance": 100_000,
        "txn.geo_is_home": False,
        "f.out_count_10m": 0,
    }
    assert decision.explanation == (
        "HOLD by R-MIXED (MULE_ACTIVITY); facts: account.balance=100000, "
        "txn.geo_is_home=false, f.out_count_10m=0."
    )


def test_windowed_facts_see_history_but_not_the_arriving_event() -> None:
    session = _session(_ruleset(HOLD_RULE))
    _run(_cashout(1, amount=1000), session)

    counting = CompiledRule(
        id="R-COUNT",
        priority=10,
        enabled=True,
        when=Leaf(fact="f.out_count_10m", op="gte", value=1),
        then=ThenClause(decision="HOLD", reason="MULE_ACTIVITY"),
    )
    session.ruleset = _ruleset(counting)

    decision = _run(_transfer(2, amount=1000), session)

    # The SEQ-1 cash-out is inside the 10 minute window; the transfer itself is not
    # counted (it is compared by seq, CONTRACT §5.2).
    assert decision.facts == {"f.out_count_10m": 1}
    assert decision.matched_rules == ["R-COUNT"]


def test_disabled_rules_are_ignored() -> None:
    disabled = CompiledRule(
        id="R-OFF",
        priority=10,
        enabled=False,
        when=Leaf(fact="event.amount", op="gte", value=1),
        then=ThenClause(decision="DECLINE", reason="MULE_ACTIVITY"),
    )
    session = _session(_ruleset(disabled))

    decision = _run(_transfer(1, amount=1000), session)

    assert decision.decision == "APPROVE"
    assert decision.matched_rules == []
    assert decision.explanation == "APPROVE by default (NONE)"
