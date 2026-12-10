"""In-memory session and ledger store (CONTRACT §7–§9).

Single process, no database, no external state (CONTRACT §10). Every piece of
mutable state lives behind a ``session_id`` key so concurrent nights cannot leak
into each other (§7 "Isolation"); ledger locks are additionally keyed by
``account_id`` so two accounts of the same night mutate independently (§9).

Lock discipline — pinned by CONTRACT §9, binding on every caller
----------------------------------------------------------------
1. Acquisition order is always **session lock → account lock**. Sequencing is
   decided under the session lock; ledger mutation happens under the account
   lock of the ``(session_id, account_id)`` pair being touched.
2. Never take an account lock before the session lock of the same session, and
   never take a second session lock while holding one.
3. **No lock is ever held across a gap ``asyncio.Event.wait()``.** The
   out-of-order waiter of §7 buffers the event under the session lock, releases
   the lock, and only then awaits the gap ``asyncio.Event`` under the
   ``gap_timeout_ms`` deadline. Holding the lock across that wait would serialize
   the filler and deadlock the request.
4. Locks are created lazily on first request and cached, so two coroutines
   asking for the same key always contend on the same ``asyncio.Lock`` object.

The store itself never awaits: it only owns state and hands out locks. All
mutation ordering is therefore the caller's responsibility, per the rules above.

The module-level ``STORE`` is meant for the one event loop of the single uvicorn
worker (§10). A ``MemoryStore`` whose locks have already been contended must not
be shared across event loops, so tests that spin up several ``asyncio.run`` calls
should build a fresh ``MemoryStore`` instead of reusing ``STORE`` (§11 tests do).
"""

from __future__ import annotations

import asyncio

from app.models.events import SessionConfig
from app.models.rules_ast import RuleSet
from app.models.state_types import Account, SessionState

__all__ = ["STORE", "MemoryStore"]


class MemoryStore:
    """In-process holder of session state plus the two lock families of §9.

    Attributes:
        sessions: live ``SessionState`` per ``session_id``. A key exists only
            after a ``SESSION_START`` was accepted, so a missing key is exactly
            the ``400 UNKNOWN_SESSION`` condition of §1.
        session_locks: one sequencing lock per ``session_id`` (§7/§9), created
            lazily by :meth:`session_lock`.
        account_locks: one ledger lock per ``(session_id, account_id)`` (§9),
            created lazily by :meth:`account_lock`. Keying on the pair (not on
            ``account_id`` alone) keeps identically named accounts of different
            sessions fully independent.
    """

    def __init__(self) -> None:
        self.sessions: dict[str, SessionState] = {}
        self.session_locks: dict[str, asyncio.Lock] = {}
        self.account_locks: dict[tuple[str, str], asyncio.Lock] = {}

    def get(self, session_id: str) -> SessionState | None:
        """Return the state registered for ``session_id``, or ``None`` if unknown.

        A ``None`` result means the session never received an accepted
        ``SESSION_START``; the caller must fail closed with
        ``400 UNKNOWN_SESSION`` (§1) and must not create state implicitly.
        """
        return self.sessions.get(session_id)

    def put_session(self, state: SessionState) -> None:
        """Register ``state`` under its own ``session_id``, replacing any previous one.

        Registration is keyed by ``state.session_id`` (not by an argument) so a
        state object can never be filed under the wrong night (§7 isolation).
        """
        self.sessions[state.session_id] = state

    def session_lock(self, session_id: str) -> asyncio.Lock:
        """Return the sequencing lock for ``session_id``, creating it on first use.

        Held while deciding in-order processing, buffering an out-of-order event,
        or advancing ``next_seq`` (§7). Must be released before awaiting a gap
        ``asyncio.Event`` — see the lock discipline in the module docstring.
        """
        lock = self.session_locks.get(session_id)
        if lock is None:
            lock = asyncio.Lock()
            self.session_locks[session_id] = lock
        return lock

    def account_lock(self, session_id: str, account_id: str) -> asyncio.Lock:
        """Return the ledger lock for ``(session_id, account_id)``, creating it on first use.

        Held for every ledger mutation and history-adjacent write of that
        account (§8/§9): debits, hold reservations, releases, freezes and the
        immediate credit of an ``INTERNAL`` transfer receiver. Always acquired
        **after** the session lock, never the other way round.
        """
        key = (session_id, account_id)
        lock = self.account_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self.account_locks[key] = lock
        return lock

    def build_session(
        self, session_id: str, config: SessionConfig, ruleset: RuleSet
    ) -> SessionState:
        """Build and register the canonical ``SessionState`` for a ``SESSION_START``.

        One fresh ``Account`` is created per ``config.accounts`` entry with the
        config's ``balance`` copied verbatim, ``reserved`` 0, ``frozen`` False and
        no holds (§8). ``balance`` is not clamped or rewritten here: range
        validation (``balance`` ≥ 0, unique ``account_id``) belongs to the
        validation layer, and the store must never mask a bad config. If the same
        ``account_id`` appears twice in ``config.accounts`` the last entry wins.

        Every remaining field keeps its contract default (§7): ``next_seq = 1``,
        empty ``history``/``buffered``/``cached``/``skipped``/``gaps``,
        ``closed`` False, empty confirmed-fraud set and no beneficiary adds.

        The new state is also registered via :meth:`put_session` because an
        accepted ``SESSION_START`` is precisely the moment the ``session_id``
        becomes known (§1/§7). Calling this twice for the same id simply replaces
        the previous session object.
        """
        accounts = {
            entry.account_id: Account(account_id=entry.account_id, balance=entry.balance)
            for entry in config.accounts
        }
        state = SessionState(
            session_id=session_id,
            config=config,
            accounts=accounts,
            ruleset=ruleset,
        )
        self.put_session(state)
        return state

    def reset(self) -> None:
        """Drop all sessions and all cached locks.

        Test-only escape hatch (one store instance is reused across tests). Live
        requests must never call this: it discards ledger state mid-night.
        """
        self.sessions.clear()
        self.session_locks.clear()
        self.account_locks.clear()


STORE: MemoryStore = MemoryStore()
"""Process-wide singleton store used by the API layer and the decision pipeline."""
