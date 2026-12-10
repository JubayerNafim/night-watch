from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.models.envelope import BaseEvent
    from app.models.state_types import SessionState

type FactValue = int | float | bool | str | list[object] | None


@dataclass
class FactContext:
    event: BaseEvent
    session: SessionState
    now: datetime


type FactFn = Callable[[FactContext], FactValue]
