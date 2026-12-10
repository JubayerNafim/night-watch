from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.models.rules_ast import FactValue


class FreezeAction(BaseModel):
    model_config = ConfigDict(extra="ignore")

    type: Literal["FREEZE"] = "FREEZE"
    account_id: str


class Decision(BaseModel):
    model_config = ConfigDict(extra="ignore")

    decision: Literal["ACK", "APPROVE", "HOLD", "DECLINE"]
    reason_codes: list[str]
    matched_rules: list[str]
    actions: list[FreezeAction] = Field(default_factory=list)
    balance_after: int | None = None
    facts: dict[str, FactValue] | None = None
    explanation: str | None = None

    def to_wire(self) -> dict[str, object]:
        return self.model_dump(mode="json", exclude_none=True)
