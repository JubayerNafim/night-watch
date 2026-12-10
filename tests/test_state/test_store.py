"""Unit tests for :mod:`app.state.store` (CONTRACT §7–§9).

Async scenarios are driven with ``asyncio.run`` from synchronous test functions:
the project does not depend on ``pytest-asyncio`` and no new dependency may be
added (§10), nor may the shared pytest configuration be edited from this track.
"""

from __future__ import annotations

import asyncio
from datetime import datetime

from app.models.events import AccountConfig, DefaultOutcome, RulesConfig, SessionConfig
from app.models.rules_ast import CompiledRule, Leaf, RuleSet, ThenClause
from app.models.state_types import SessionState
from app.state import store as store_module
from app.state.store import STORE, MemoryStore

BURST = 50


def _config(accounts: list[AccountConfig] | None = None) -> SessionConfig:
    if accounts is None:
        accounts = [
            AccountConfig(account_id="A-113", customer_id="C-113", balance=80000),
            AccountConfig(account_id="A-114", customer_id="C-114", balance=0),
        ]
    return SessionConfig(
        night_start=datetime.fromisoformat("2026-12-10T22:00:00+06:00"),
        night_end=datetime.fromisoformat("2026-12-11T06:00:00+06:00"),
        hold_capacity_per_hour=5,
        gap_timeout_ms=1500,
        accounts=accounts,
        rules=RulesConfig(
            version="R-1",
            default=DefaultOutcome(decision="APPROVE", reason="NONE"),
            rules=[],
        ),
    )


def _ruleset() -> RuleSet:
    return RuleSet(
        version="R-1",
        default=ThenClause(decision="APPROVE", reason="NONE"),
        rules=(
            CompiledRule(
                id="R-ATO-02",
                priority=10,
                enabled=True,
                when=Leaf(fact="event.amount", op="gte", value=50000),
                then=ThenClause(decision="DECLINE", reason="ACCOUNT_TAKEOVER", freeze=True),
                stop=True,
            ),
        ),
    )


# --------------------------------------------------------------------------- #
# Module singleton
# --------------------------------------------------------------------------- #


def test_module_singleton_is_a_memory_store() -> None:
    assert isinstance(STORE, MemoryStore)
    assert store_module.STORE is STORE


# --------------------------------------------------------------------------- #
# build_session
# --------------------------------------------------------------------------- #


def test_build_session_creates_one_account_per_config_entry() -> None:
    store = MemoryStore()
    config = _config()

    state = store.build_session("S-014", config, _ruleset())

    assert state.session_id == "S-014"
    assert list(state.accounts) == ["A-113", "A-114"]
    assert state.accounts["A-113"].account_id == "A-113"
    assert state.accounts["A-113"].balance == 80000
    assert state.accounts["A-114"].account_id == "A-114"
    assert state.accounts["A-114"].balance == 0


def test_build_session_accounts_start_unreserved_unfrozen_and_hold_free() -> None:
    store = MemoryStore()

    state = store.build_session("S-014", _config(), _ruleset())

    for account in state.accounts.values():
        assert account.reserved == 0
        assert account.frozen is False
        assert account.holds == {}
        assert account.available == account.balance


def test_build_session_seeds_contract_defaults_and_registers() -> None:
    store = MemoryStore()
    config = _config()
    ruleset = _ruleset()

    state = store.build_session("S-014", config, ruleset)

    assert state.config is config
    assert state.ruleset is ruleset
    assert state.next_seq == 1
    assert state.history == []
    assert state.buffered == {}
    assert state.cached == {}
    assert state.skipped == set()
    assert state.gaps == {}
    assert state.closed is False
    assert state.counterparty_fraud == set()
    assert state.beneficiary_adds == {}
    assert state.holds_by_hour == {}
    assert store.get("S-014") is state


def test_build_session_last_duplicate_account_entry_wins() -> None:
    store = MemoryStore()
    config = _config(
        [
            AccountConfig(account_id="A-113", customer_id="C-113", balance=80000),
            AccountConfig(account_id="A-113", customer_id="C-113", balance=1000),
        ]
    )

    state = store.build_session("S-014", config, _ruleset())

    assert list(state.accounts) == ["A-113"]
    assert state.accounts["A-113"].balance == 1000


def test_build_session_gives_each_account_a_fresh_object() -> None:
    store = MemoryStore()

    first = store.build_session("S-1", _config(), _ruleset())
    second = store.build_session("S-2", _config(), _ruleset())

    assert first.accounts["A-113"] is not second.accounts["A-113"]
    assert first.accounts["A-113"] is not first.accounts["A-114"]


# --------------------------------------------------------------------------- #
# get / put_session / reset
# --------------------------------------------------------------------------- #


def test_get_returns_none_for_unknown_session() -> None:
    store = MemoryStore()

    assert store.get("S-does-not-exist") is None


def test_put_session_get_roundtrip_and_replace() -> None:
    store = MemoryStore()
    state = SessionState(
        session_id="S-014", config=_config(), accounts={}, ruleset=_ruleset()
    )

    store.put_session(state)
    assert store.get("S-014") is state

    replacement = SessionState(
        session_id="S-014", config=_config(), accounts={}, ruleset=_ruleset()
    )
    store.put_session(replacement)
    assert store.get("S-014") is replacement


def test_reset_clears_sessions_and_locks() -> None:
    store = MemoryStore()
    store.build_session("S-1", _config(), _ruleset())
    store.build_session("S-2", _config(), _ruleset())
    store.session_lock("S-1")
    store.account_lock("S-1", "A-113")

    assert store.sessions
    assert store.session_locks
    assert store.account_locks

    store.reset()

    assert store.sessions == {}
    assert store.session_locks == {}
    assert store.account_locks == {}
    assert store.get("S-1") is None


# --------------------------------------------------------------------------- #
# Lock identity, laziness and keying
# --------------------------------------------------------------------------- #


def test_session_and_account_locks_are_created_lazily_and_reused() -> None:
    store = MemoryStore()

    assert store.session_locks == {}
    assert store.account_locks == {}

    seq_lock = store.session_lock("S-1")
    assert store.session_locks == {"S-1": seq_lock}
    assert store.session_lock("S-1") is seq_lock

    ledger_lock = store.account_lock("S-1", "A-113")
    assert store.account_locks == {("S-1", "A-113"): ledger_lock}
    assert store.account_lock("S-1", "A-113") is ledger_lock


def test_session_and_account_locks_are_distinct_objects() -> None:
    store = MemoryStore()

    seq_lock = store.session_lock("S-1")
    ledger_lock = store.account_lock("S-1", "A-113")

    assert isinstance(seq_lock, asyncio.Lock)
    assert isinstance(ledger_lock, asyncio.Lock)
    assert seq_lock is not ledger_lock


def test_account_locks_are_keyed_by_session_and_account() -> None:
    store = MemoryStore()

    first = store.account_lock("S-1", "A-113")
    same_session_other_account = store.account_lock("S-1", "A-114")
    other_session_same_account = store.account_lock("S-2", "A-113")

    assert first is not same_session_other_account
    assert first is not other_session_same_account
    assert first is store.account_lock("S-1", "A-113")


def test_session_locks_are_keyed_by_session() -> None:
    store = MemoryStore()

    first = store.session_lock("S-1")
    second = store.session_lock("S-2")

    assert first is not second
    assert first is store.session_lock("S-1")


# --------------------------------------------------------------------------- #
# Serialization
# --------------------------------------------------------------------------- #


def test_account_lock_serializes_concurrent_balance_updates() -> None:
    async def run() -> int:
        store = MemoryStore()
        account = store.build_session("S-1", _config(), _ruleset()).accounts["A-113"]
        opening = account.balance

        async def bump() -> None:
            async with store.account_lock("S-1", "A-113"):
                current = account.balance
                await asyncio.sleep(0)
                account.balance = current + 1

        await asyncio.gather(*(bump() for _ in range(BURST)))
        return account.balance - opening

    assert asyncio.run(run()) == BURST


def test_unsynchronized_updates_lose_increments() -> None:
    """Control case: the same burst without the lock really does lose updates."""

    async def run() -> int:
        store = MemoryStore()
        account = store.build_session("S-1", _config(), _ruleset()).accounts["A-113"]
        opening = account.balance

        async def bump() -> None:
            current = account.balance
            await asyncio.sleep(0)
            account.balance = current + 1

        await asyncio.gather(*(bump() for _ in range(BURST)))
        return account.balance - opening

    assert asyncio.run(run()) < BURST


def test_session_lock_allows_a_single_holder_at_a_time() -> None:
    async def run() -> tuple[int, int]:
        store = MemoryStore()
        active = [0]
        peak = [0]

        async def worker() -> None:
            async with store.session_lock("S-1"):
                active[0] += 1
                peak[0] = max(peak[0], active[0])
                await asyncio.sleep(0)
                active[0] -= 1

        await asyncio.gather(*(worker() for _ in range(25)))
        return peak[0], active[0]

    peak, still_active = asyncio.run(run())
    assert peak == 1
    assert still_active == 0


def test_distinct_session_locks_do_not_serialize_each_other() -> None:
    async def run() -> int:
        store = MemoryStore()
        active = [0]
        peak = [0]

        async def worker(session_id: str) -> None:
            async with store.session_lock(session_id):
                active[0] += 1
                peak[0] = max(peak[0], active[0])
                for _ in range(3):
                    await asyncio.sleep(0)
                active[0] -= 1

        await asyncio.gather(worker("S-1"), worker("S-2"))
        return peak[0]

    assert asyncio.run(run()) == 2


def test_session_then_account_lock_order_updates_burst_without_deadlock() -> None:
    async def run() -> int:
        store = MemoryStore()
        account = store.build_session("S-1", _config(), _ruleset()).accounts["A-113"]
        opening = account.balance

        async def bump() -> None:
            async with store.session_lock("S-1"), store.account_lock("S-1", "A-113"):
                current = account.balance
                await asyncio.sleep(0)
                account.balance = current + 1

        await asyncio.wait_for(
            asyncio.gather(*(bump() for _ in range(BURST))), timeout=5.0
        )
        return account.balance - opening

    assert asyncio.run(run()) == BURST


# --------------------------------------------------------------------------- #
# Session isolation (§7)
# --------------------------------------------------------------------------- #


def test_sessions_with_the_same_account_id_are_independent() -> None:
    store = MemoryStore()
    first = store.build_session("S-1", _config(), _ruleset())
    second = store.build_session("S-2", _config(), _ruleset())

    first_account = first.accounts["A-113"]
    second_account = second.accounts["A-113"]
    assert first_account is not second_account

    first_account.balance -= 15000
    first_account.reserved += 3000
    first_account.frozen = True

    assert second_account.balance == 80000
    assert second_account.reserved == 0
    assert second_account.frozen is False
    assert second_account.available == 80000


def test_session_sequencing_state_does_not_leak_across_sessions() -> None:
    store = MemoryStore()
    first = store.build_session("S-1", _config(), _ruleset())
    second = store.build_session("S-2", _config(), _ruleset())

    first.next_seq = 7
    first.closed = True
    first.counterparty_fraud.add("X-771")

    assert second.next_seq == 1
    assert second.closed is False
    assert second.counterparty_fraud == set()
    assert store.get("S-1") is first
    assert store.get("S-2") is second
