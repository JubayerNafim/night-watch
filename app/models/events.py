from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, StrictBool, StrictInt, StrictStr

from app.models.envelope import BaseEvent


class Customer(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: StrictStr
    segment: StrictStr
    age_band: StrictStr
    avg_monthly_out: StrictInt
    home_geo: StrictStr
    account_age_days: StrictInt
    last_active_days: StrictInt


class Counterparty(BaseModel):
    model_config = ConfigDict(extra="ignore")

    account_id: StrictStr
    bank: StrictStr
    name: StrictStr
    first_seen: date | datetime | None = None


class Merchant(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: StrictStr
    category: StrictStr
    country: StrictStr


class AccountConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    account_id: StrictStr
    customer_id: StrictStr
    balance: StrictInt


class RuleSpec(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: StrictStr
    priority: StrictInt
    enabled: StrictBool = True
    text: StrictStr


class DefaultOutcome(BaseModel):
    model_config = ConfigDict(extra="ignore")

    decision: StrictStr
    reason: StrictStr


class RulesConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    version: StrictStr
    default: DefaultOutcome
    rules: list[RuleSpec]


class SessionConfig(BaseModel):
    model_config = ConfigDict(extra="ignore")

    night_start: datetime
    night_end: datetime
    hold_capacity_per_hour: StrictInt
    gap_timeout_ms: StrictInt
    accounts: list[AccountConfig]
    rules: RulesConfig


class SessionStartEvent(BaseEvent):
    type: Literal["SESSION_START"]
    config: SessionConfig


class RulesUpdateEvent(BaseEvent):
    type: Literal["RULES_UPDATE"]
    rules: RulesConfig


class SessionEndEvent(BaseEvent):
    type: Literal["SESSION_END"]


class SalaryCreditEvent(BaseEvent):
    type: Literal["SALARY_CREDIT"]
    customer: Customer
    account_id: StrictStr
    amount: StrictInt
    source: StrictStr


class RemittanceInEvent(BaseEvent):
    type: Literal["REMITTANCE_IN"]
    customer: Customer
    account_id: StrictStr
    amount: StrictInt
    source_country: StrictStr


class TransferEvent(BaseEvent):
    type: Literal["TRANSFER"]
    customer: Customer
    account_id: StrictStr
    amount: StrictInt
    rail: Literal["NPSB", "BEFTN", "RTGS", "INTERNAL"]
    device_id: StrictStr
    geo: StrictStr
    counterparty: Counterparty
    memo: StrictStr | None = None


class MfsCashoutEvent(BaseEvent):
    type: Literal["MFS_CASHOUT"]
    customer: Customer
    account_id: StrictStr
    amount: StrictInt
    agent_id: StrictStr
    geo: StrictStr
    memo: StrictStr | None = None


class CardTxnEvent(BaseEvent):
    type: Literal["CARD_TXN"]
    customer: Customer
    account_id: StrictStr
    amount: StrictInt
    card_id: StrictStr
    merchant: Merchant
    entry_mode: Literal["ONLINE", "POS"]


class BillPayEvent(BaseEvent):
    type: Literal["BILL_PAY"]
    customer: Customer
    account_id: StrictStr
    amount: StrictInt
    biller_category: StrictStr


class LoginEvent(BaseEvent):
    type: Literal["LOGIN"]
    customer: Customer
    device_id: StrictStr
    geo: StrictStr
    success: StrictBool


class SimSwapEvent(BaseEvent):
    type: Literal["SIM_SWAP"]
    customer: Customer


class DeviceChangeEvent(BaseEvent):
    type: Literal["DEVICE_CHANGE"]
    customer: Customer
    old_device_id: StrictStr
    new_device_id: StrictStr


class PasswordResetEvent(BaseEvent):
    type: Literal["PASSWORD_RESET"]
    customer: Customer
    device_id: StrictStr
    method: StrictStr


class BeneficiaryAddEvent(BaseEvent):
    type: Literal["BENEFICIARY_ADD"]
    customer: Customer
    beneficiary: Counterparty


class AnalystVerdictEvent(BaseEvent):
    type: Literal["ANALYST_VERDICT"]
    ref_seq: StrictInt
    verdict: Literal["FRAUD", "LEGIT"]


type Event = (
    SessionStartEvent
    | RulesUpdateEvent
    | SessionEndEvent
    | SalaryCreditEvent
    | RemittanceInEvent
    | TransferEvent
    | MfsCashoutEvent
    | CardTxnEvent
    | BillPayEvent
    | LoginEvent
    | SimSwapEvent
    | DeviceChangeEvent
    | PasswordResetEvent
    | BeneficiaryAddEvent
    | AnalystVerdictEvent
)

MONEY_IN_TYPES: frozenset[str] = frozenset({"SALARY_CREDIT", "REMITTANCE_IN"})
MONEY_OUT_TYPES: frozenset[str] = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})
NON_MONEY_TYPES: frozenset[str] = frozenset(
    {
        "SESSION_START",
        "RULES_UPDATE",
        "SESSION_END",
        "LOGIN",
        "SIM_SWAP",
        "DEVICE_CHANGE",
        "PASSWORD_RESET",
        "BENEFICIARY_ADD",
        "ANALYST_VERDICT",
    }
)

EVENT_MODELS: dict[str, type[BaseEvent]] = {
    "SESSION_START": SessionStartEvent,
    "RULES_UPDATE": RulesUpdateEvent,
    "SESSION_END": SessionEndEvent,
    "SALARY_CREDIT": SalaryCreditEvent,
    "REMITTANCE_IN": RemittanceInEvent,
    "TRANSFER": TransferEvent,
    "MFS_CASHOUT": MfsCashoutEvent,
    "CARD_TXN": CardTxnEvent,
    "BILL_PAY": BillPayEvent,
    "LOGIN": LoginEvent,
    "SIM_SWAP": SimSwapEvent,
    "DEVICE_CHANGE": DeviceChangeEvent,
    "PASSWORD_RESET": PasswordResetEvent,
    "BENEFICIARY_ADD": BeneficiaryAddEvent,
    "ANALYST_VERDICT": AnalystVerdictEvent,
}


def parse_event(raw: dict[str, Any]) -> BaseEvent | None:
    """Construct a typed event from a raw dict, or return None for an unknown type string."""
    type_value = raw.get("type")
    if not isinstance(type_value, str):
        return None
    model = EVENT_MODELS.get(type_value)
    if model is None:
        return None
    return model.model_validate(raw)
