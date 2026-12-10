import time
from datetime import UTC, datetime

from fastapi import FastAPI
from pydantic import BaseModel

START_TIME = time.monotonic()

app = FastAPI(title="night-watch-api", version="0.1.0")


class ServiceInfo(BaseModel):
    service: str
    status: str


class HealthStatus(BaseModel):
    status: str
    uptime: float
    timestamp: datetime


class ApiIndex(BaseModel):
    name: str
    version: str
    endpoints: list[str]


@app.get("/")
def read_root() -> ServiceInfo:
    return ServiceInfo(service="night-watch-api", status="ok")


@app.get("/health")
def read_health() -> HealthStatus:
    return HealthStatus(
        status="ok",
        uptime=round(time.monotonic() - START_TIME, 3),
        timestamp=datetime.now(UTC),
    )


@app.get("/api")
def read_api_index() -> ApiIndex:
    return ApiIndex(name="night-watch-api", version="0.1.0", endpoints=["/health"])
