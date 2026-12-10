"""Golden Night_0 replay — CONTRACT §11 ("the fixture's recorded bodies, byte-for-byte").

Every delivery of ``problem_set/Night_Watch_Night_0.json`` is fed to
``app.engine.decide.ingest`` as ``json.dumps(event)`` in file order, against a
fresh ``MemoryStore``, with ``gap_mode="lenient"`` — the offline replay mode of
§7. Both the status and the response body must equal what the fixture records.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from app.engine.decide import ingest
from app.state.store import MemoryStore

FIXTURE = Path(__file__).resolve().parents[2] / "problem_set" / "Night_Watch_Night_0.json"

REPLAY_TIMEOUT_SECONDS = 30.0
RECORDED_STATUS = 200


def _fixture() -> dict[str, Any]:
    payload: dict[str, Any] = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return payload


def _deliveries(payload: dict[str, Any]) -> list[dict[str, Any]]:
    deliveries: list[dict[str, Any]] = payload["deliveries"]
    return deliveries


def test_night0_fixture_is_the_expected_night() -> None:
    payload = _fixture()

    assert payload["night"] == "P-03"
    assert payload["waves"] == [{"kind": "ooo", "order": [4, 3]}]
    assert [delivery["event"]["seq"] for delivery in _deliveries(payload)] == [1, 2, 3, 4, 5, 6, 7]


def test_night0_replay_reproduces_every_recorded_body() -> None:
    deliveries = _deliveries(_fixture())

    async def replay() -> list[tuple[int, dict[str, object]]]:
        store = MemoryStore()
        results: list[tuple[int, dict[str, object]]] = []
        for delivery in deliveries:
            raw_body = json.dumps(delivery["event"]).encode("utf-8")
            results.append(await ingest(raw_body, store=store, gap_mode="lenient"))
        return results

    results = asyncio.run(asyncio.wait_for(replay(), timeout=REPLAY_TIMEOUT_SECONDS))

    assert len(results) == len(deliveries)
    for delivery, (status, body) in zip(deliveries, results, strict=True):
        seq = delivery["event"]["seq"]
        assert status == RECORDED_STATUS, f"seq {seq}: status {status}"
        assert body == delivery["body"], f"seq {seq}: body {body!r}"


def test_night0_replay_leaves_the_session_closed() -> None:
    deliveries = _deliveries(_fixture())

    async def replay() -> tuple[bool, list[int]]:
        store = MemoryStore()
        for delivery in deliveries:
            raw_body = json.dumps(delivery["event"]).encode("utf-8")
            status, _body = await ingest(raw_body, store=store, gap_mode="lenient")
            assert status == RECORDED_STATUS
        session = store.get("S-014")
        assert session is not None, "SESSION_START must have created S-014"
        return session.closed, [processed.seq for processed in session.history]

    closed, seqs = asyncio.run(asyncio.wait_for(replay(), timeout=REPLAY_TIMEOUT_SECONDS))

    assert closed is True
    assert seqs == [1, 2, 3, 4, 5, 6, 7]
