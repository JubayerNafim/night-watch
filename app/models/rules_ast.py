from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

type FactValue = int | float | bool | str | list[Any] | None


@dataclass(frozen=True)
class Leaf:
    fact: str
    op: str
    value: FactValue = None


@dataclass(frozen=True)
class AllCond:
    children: tuple[Cond, ...]


@dataclass(frozen=True)
class AnyCond:
    children: tuple[Cond, ...]


@dataclass(frozen=True)
class NotCond:
    child: Cond


type Cond = Leaf | AllCond | AnyCond | NotCond


@dataclass(frozen=True)
class ThenClause:
    decision: str
    reason: str
    freeze: bool = False


@dataclass(frozen=True)
class CompiledRule:
    id: str
    priority: int
    enabled: bool
    when: Cond
    then: ThenClause
    stop: bool = False


@dataclass(frozen=True)
class RuleSet:
    version: str
    default: ThenClause
    rules: tuple[CompiledRule, ...] = field(default_factory=tuple)
