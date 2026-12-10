"""Request orchestration: validation precedence (§1) into the session machine (§7).

``ingest`` is the single decision entry point of the service: the API layer hands
it the raw request body and turns the returned ``(status, body)`` pair into an
HTTP response.

Ordering of the checks is the pinned precedence of CONTRACT §1, split by owner:

1. ``parse_body`` / ``validate`` — stateless (``app.validation``): malformed
   JSON, missing fields, invalid fields, unknown type.
2. ``UNKNOWN_SESSION`` — no accepted ``SESSION_START`` for the ``session_id``.
3. ``SESSION_START`` creates the session (compiling its ruleset; a compiler
   failure still creates the night, default rule only, and answers ``422``);
   ``RULES_UPDATE`` compiles its ruleset and keeps the previous one on failure.
4. Stateful ``INVALID_FIELD`` checks: ``ts`` strictly increasing by ``seq`` and
   ``ANALYST_VERDICT.ref_seq`` referencing a processed event.
5. ``UNKNOWN_ACCOUNT`` — money-event ``account_id`` and the ``INTERNAL``
   counterparty.
6. ``submit`` — payload mismatch, stale seq, closed session, ordering (§7) and
   finally ``COMPILATION_FAILED``, which is *consumed* under its seq.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import cast

from app.clock import now_dhaka
from app.engine.pipeline import process_event
from app.engine.session import GapMode, remember_error, submit
from app.models.decision import Decision
from app.models.envelope import BaseEvent
from app.models.errors import ErrorCode, ValidationIssue
from app.models.events import (
    AnalystVerdictEvent,
    BillPayEvent,
    CardTxnEvent,
    MfsCashoutEvent,
    RemittanceInEvent,
    RulesConfig,
    RulesUpdateEvent,
    SalaryCreditEvent,
    SessionStartEvent,
    TransferEvent,
)
from app.models.rules_ast import RuleSet, ThenClause
from app.models.state_types import SessionState
from app.rules.parser import RuleCompileError, compile_ruleset
from app.state.store import STORE, MemoryStore
from app.validation import error_body, parse_body, validate

__all__ = ["ingest"]

_PENDING_RULES_ATTR = "_nw_pending_rules"


def _pending_rules(session: SessionState) -> dict[int, RuleSet]:
    """Compiled rulesets waiting for their ``RULES_UPDATE`` event to be processed.

    Attached to the session (like the ordering bookkeeping in
    ``app.engine.session``) so a buffered ``RULES_UPDATE`` drained by another
    request's ``submit`` call still replaces the ruleset before any higher ``seq``
    event is evaluated under it.
    """
    existing = getattr(session, _PENDING_RULES_ATTR, None)
    if isinstance(existing, dict):
        return cast("dict[int, RuleSet]", existing)
    created: dict[int, RuleSet] = {}
    setattr(session, _PENDING_RULES_ATTR, created)
    return created


def _error(status: int, code: ErrorCode) -> tuple[int, dict[str, object]]:
    """The exact wire body of every error response: ``{"error": "<CODE>"}`` (§1)."""
    return status, {"error": code.value}


def _invalid(issue: ValidationIssue) -> tuple[int, dict[str, object]]:
    """Turn a validation issue into its ``400`` response."""
    return 400, {"error": error_body(issue)["error"]}


async def ingest(
    raw_body: bytes,
    store: MemoryStore = STORE,
    gap_mode: GapMode = "skip",
    now_fn: Callable[[], datetime] = now_dhaka,
) -> tuple[int, dict[str, object]]:
    """Validate, order and process one event; return ``(status, body)``."""
    parsed = parse_body(raw_body)
    if isinstance(parsed, ValidationIssue):
        return _invalid(parsed)
    event = validate(parsed)
    if isinstance(event, ValidationIssue):
        return _invalid(event)

    session = store.get(event.session_id)
    compile_error = False
    replacement: RuleSet | None = None
    # A replay must not re-apply a ruleset: §7 pins that a duplicate returns the
    # cached body "even after a RULES_UPDATE" and preserves the original state.
    replayed = session is not None and event.seq in session.cached

    if isinstance(event, SessionStartEvent):
        if session is None:
            ruleset, compile_error = _compile(event.config.rules, fallback=None)
            session = store.build_session(event.session_id, event.config, ruleset)
    elif session is None:
        return _error(400, ErrorCode.UNKNOWN_SESSION)
    elif isinstance(event, RulesUpdateEvent):
        replacement, compile_error = _compile(event.rules, fallback=session.ruleset)

    if isinstance(event, AnalystVerdictEvent) and event.ref_seq not in session.cached:
        return _error(400, ErrorCode.INVALID_FIELD)
    if event.seq >= session.next_seq and session.history and not session.history[-1].ts < event.ts:
        return _error(400, ErrorCode.INVALID_FIELD)
    if _unknown_account(session, event) is not None:
        return _error(400, ErrorCode.UNKNOWN_ACCOUNT)

    now = now_fn()

    def process(concrete: BaseEvent, state: SessionState) -> Decision:
        replacement_for_seq = _pending_rules(state).pop(concrete.seq, None)
        if replacement_for_seq is not None:
            state.ruleset = replacement_for_seq
        return process_event(concrete, state, now)

    if isinstance(event, RulesUpdateEvent) and replacement is not None and not replayed:
        # Apply at processing time, not after submit: a buffered higher-seq event
        # drained in the same submit call must evaluate under the new ruleset.
        _pending_rules(session)[event.seq] = replacement

    status, body = await submit(event, parsed, session, store, process, gap_mode)
    if status != 200:
        return status, body
    if compile_error:
        # §1: the event consumes its seq, so it is already processed and cached;
        # what the client sees is the compilation failure, replayed on duplicates.
        remember_error(session, event.seq, 422, {"error": ErrorCode.COMPILATION_FAILED.value})
        return 422, {"error": ErrorCode.COMPILATION_FAILED.value}
    return status, body


# --------------------------------------------------------------------------- #
# Ruleset compilation (§1 COMPILATION_FAILED, §7)
# --------------------------------------------------------------------------- #


def _compile(rules: RulesConfig, fallback: RuleSet | None) -> tuple[RuleSet, bool]:
    """Compile ``rules``; on failure return the fallback ruleset and ``True``.

    ``SESSION_START`` passes ``fallback=None`` so a failed compile yields the
    "default rule only" night of §7; ``RULES_UPDATE`` passes the live ruleset so
    the previous rules stay active.
    """
    try:
        return compile_ruleset(rules.model_dump()), False
    except RuleCompileError:
        return (fallback if fallback is not None else _default_only(rules)), True
    except (ValueError, TypeError, KeyError, AttributeError):
        # Fail closed: a compiler crash is still a compilation failure for the
        # client (§1), never an unhandled 500.
        return (fallback if fallback is not None else _default_only(rules)), True


def _default_only(rules: RulesConfig) -> RuleSet:
    """The ruleset a night runs with when its rules fail to compile (§7)."""
    return RuleSet(
        version=rules.version,
        default=ThenClause(decision=rules.default.decision, reason=rules.default.reason),
        rules=(),
    )


# --------------------------------------------------------------------------- #
# Account validation (§1 UNKNOWN_ACCOUNT)
# --------------------------------------------------------------------------- #


def _unknown_account(session: SessionState, event: BaseEvent) -> str | None:
    """The offending account id when a money event names an unconfigured account.

    Money-In and Money-Out check ``account_id``; ``INTERNAL`` transfers also
    check ``counterparty.account_id`` (§1). Security/control events never do.
    """
    checked: list[str] = []
    if isinstance(
        event, (SalaryCreditEvent, RemittanceInEvent, MfsCashoutEvent, CardTxnEvent, BillPayEvent)
    ):
        checked.append(event.account_id)
    elif isinstance(event, TransferEvent):
        checked.append(event.account_id)
        if event.rail == "INTERNAL":
            checked.append(event.counterparty.account_id)
    for account_id in checked:
        if account_id not in session.accounts:
            return account_id
    return None
