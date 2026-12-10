"""Replay the Night_0 golden fixture against the Night Watch service (CONTRACT §11).

Usage (cmd.exe, from the repository root)::

    .venv\\Scripts\\python.exe scripts\\replay_night0.py
    .venv\\Scripts\\python.exe scripts\\replay_night0.py --gap-mode skip
    .venv\\Scripts\\python.exe scripts\\replay_night0.py --base https://api.example.com

Without ``--base`` the fixture is replayed in-process against ``app.main:app``
(FastAPI/Starlette ``TestClient``, no network at all). With ``--base`` every
delivery is POSTed to ``<base>/decide`` over HTTP(S) using :mod:`urllib`.

Deliveries are fed in fixture file order and every response body is compared to
the ``body`` recorded for that delivery; the first difference is printed and the
script exits non-zero. ``--gap-mode`` defaults to ``lenient`` because that is the
mode the fixture was recorded in (CONTRACT §7: lenient is offline-replay only).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_PATH = REPO_ROOT / "problem_set" / "Night_Watch_Night_0.json"
DEFAULT_GAP_MODE = "lenient"
GAP_MODES = ("skip", "lenient")
GAP_MODE_ENV = "GAP_MODE"
REQUEST_TIMEOUT_SECONDS = 8.0

#: ``post(raw_body) -> (status, decoded_body)``.
Poster = Callable[[bytes], tuple[int, object]]


def _decode(text: str) -> object:
    """Decode a response body as JSON, falling back to the raw text."""
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def _encode(event: object) -> bytes:
    """Serialise one event exactly as the service would receive it."""
    return json.dumps(event, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _dump(value: object) -> str:
    """Render a value for the mismatch report."""
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _first_diff(expected: object, actual: object) -> str | None:
    """Return the path of the first difference between two JSON values, else ``None``."""
    if isinstance(expected, dict) and isinstance(actual, dict):
        for key in expected:
            if key not in actual:
                return f"key {key!r} missing from response"
            nested = _first_diff(expected[key], actual[key])
            if nested is not None:
                return f"{key}.{nested}"
        for key in actual:
            if key not in expected:
                return f"unexpected key {key!r} in response"
        return None
    if isinstance(expected, list) and isinstance(actual, list):
        if len(expected) != len(actual):
            return f"list length {len(actual)} != expected {len(expected)}"
        for index, (left, right) in enumerate(zip(expected, actual, strict=True)):
            nested = _first_diff(left, right)
            if nested is not None:
                return f"[{index}].{nested}"
        return None
    if type(expected) is not type(actual) or expected != actual:
        return f"expected {_dump(expected)} got {_dump(actual)}"
    return None


def _in_process_poster(gap_mode: str) -> Poster:
    """POST into ``app.main:app`` in this process, without a socket."""
    os.environ[GAP_MODE_ENV] = gap_mode
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app)

    def post(raw: bytes) -> tuple[int, object]:
        response = client.post(
            "/decide",
            content=raw,
            headers={"Content-Type": "application/json"},
        )
        return response.status_code, _decode(response.text)

    return post


def _http_poster(base_url: str) -> Poster:
    """POST each delivery to ``<base_url>/decide`` over HTTP(S)."""
    url = base_url.rstrip("/") + "/decide"

    def post(raw: bytes) -> tuple[int, object]:
        request = urllib.request.Request(
            url,
            data=raw,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
                return int(response.status), _decode(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return int(exc.code), _decode(exc.read().decode("utf-8"))

    return post


def _load_deliveries(fixture_path: Path) -> list[dict[str, Any]]:
    """Load the fixture's ordered ``deliveries`` list."""
    data: Any = json.loads(fixture_path.read_text(encoding="utf-8"))
    deliveries: list[dict[str, Any]] = data["deliveries"]
    return deliveries


def _deliver(post: Poster, event: object, where: str) -> tuple[int | None, object]:
    """Send one delivery, turning transport failures into a clean CLI error."""
    try:
        return post(_encode(event))
    except OSError as exc:  # connection refused, DNS/TLS failure, socket timeout
        print(f"transport error on {where}: {exc}", file=sys.stderr)
        return None, None


def main(argv: Sequence[str] | None = None) -> int:
    """Replay the fixture; return ``0`` when every response matches, non-zero otherwise."""
    parser = argparse.ArgumentParser(
        prog="replay_night0.py",
        description="Replay Night_Watch_Night_0.json and diff every response body.",
    )
    parser.add_argument(
        "--base",
        default=None,
        help="service base URL (e.g. https://host); omit to replay in-process",
    )
    parser.add_argument(
        "--gap-mode",
        choices=GAP_MODES,
        default=DEFAULT_GAP_MODE,
        help="out-of-order gap strategy (default: %(default)s, the fixture-faithful mode)",
    )
    args = parser.parse_args(argv)

    if not FIXTURE_PATH.is_file():
        print(f"fixture not found: {FIXTURE_PATH}", file=sys.stderr)
        return 2

    deliveries = _load_deliveries(FIXTURE_PATH)
    gap_mode = str(args.gap_mode)
    post: Poster
    if args.base is None:
        print(f"replaying {len(deliveries)} deliveries in-process (gap-mode={gap_mode})")
        post = _in_process_poster(gap_mode)
    else:
        base = str(args.base)
        print(f"replaying {len(deliveries)} deliveries against {base}/decide")
        if gap_mode != "skip":
            print("note: over --base the gap mode is decided by the server's GAP_MODE environment")
        post = _http_poster(base)

    for index, delivery in enumerate(deliveries, start=1):
        event: dict[str, Any] = delivery["event"]
        expected_status: int = int(delivery["status"])
        expected_body: object = delivery["body"]
        where = (
            f"delivery {index}/{len(deliveries)} "
            f"seq={event.get('seq')} type={event.get('type')}"
        )

        status, body = _deliver(post, event, where)
        if status is None:
            return 2
        if status != expected_status:
            print(
                f"MISMATCH {where}: status {status} != expected {expected_status}"
                f" body={_dump(body)}",
                file=sys.stderr,
            )
            return 1
        difference = _first_diff(expected_body, body)
        if difference is not None:
            print(f"MISMATCH {where}: body differs at {difference}", file=sys.stderr)
            print(f"  expected: {_dump(expected_body)}", file=sys.stderr)
            print(f"  actual  : {_dump(body)}", file=sys.stderr)
            return 1
        print(f"ok {where} -> {status}")

    print(f"all {len(deliveries)} deliveries matched problem_set/Night_Watch_Night_0.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
