from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

from app.models.decision import Decision
from app.models.events import SessionConfig
from app.models.rules_ast import RuleSet

if TYPE_CHECKING:
    from app.models.events import Event


@dataclass
class Hold:
    amount: int
    ts: datetime
    rail: str
    counterparty_id: str | None = None


@dataclass
class Account:
    account_id: str
    balance: int
    reserved: int = 0
    frozen: bool = False
    holds: dict[int, Hold] = field(default_factory=dict)

    @property
    def available(self) -> int:
        return self.balance - self.reserved


@dataclass
class ProcessedEvent:
    seq: int
    ts: datetime
    event: Event


@dataclass
class SessionState:
    session_id: str
    config: SessionConfig
    accounts: dict[str, Account]
    ruleset: RuleSet
    history: list[ProcessedEvent] = field(default_factory=list)
    next_seq: int = 1
    buffered: dict[int, Event] = field(default_factory=dict)
    cached: dict[int, Decision] = field(default_factory=dict)
    skipped: set[int] = field(default_factory=set)
    gaps: dict[int, asyncio.Event] = field(default_factory=dict)
    closed: bool = False
    counterparty_fraud: set[str] = field(default_factory=set)
    beneficiary_adds: dict[tuple[str, str], datetime] = field(default_factory=dict)
    holds_by_hour: dict[int, int] = field(default_factory=dict)
