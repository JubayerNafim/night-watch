from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, StrictInt, StrictStr


class BaseEvent(BaseModel):
    model_config = ConfigDict(extra="ignore")

    session_id: StrictStr
    seq: StrictInt
    type: StrictStr
    ts: datetime
    received_at: datetime | None = None
