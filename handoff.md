# Session Handoff — Night Watch fraud engine

_Last updated: 2026-12-10 20:35 +06_

## Goal

Implement the RUET CSE Fest 2K27 Byte City AI Hackathon (Mission 01) task in this repo:
a real-time, stateful fraud-detection rule engine served as `GET /health` and `POST /decide`,
parsing natural-English fraud rules, handling out-of-order/duplicate events, maintaining a
bank ledger, and returning exact JSON decisions. Evaluation window: **2026-12-10 22:00 +06 →
2026-12-12 22:00 +06**.

## Current state

- **Live service:** `https://api.jubayernafim.me`
  - `GET /health` → HTTP 200, body exactly `{"status": "ok"}`
  - `POST /decide` → exact decision JSON per `docs/CONTRACT.md`
- **Golden proof:** `scripts/replay_night0.py` replays `problem_set/Night_Watch_Night_0.json`
  against the live HTTPS endpoint; all 7 recorded bodies match byte-for-byte (including the
  `HOLD` at seq 6 with `facts` and `explanation`).
- **Checks:** `ruff check .`, `mypy app tests` (strict), `pytest` — 850 tests green locally and
  in CI; CI builds `linux/amd64` + `linux/arm64` and auto-deploys `sha-a885015…` (deploy run
  `48569128160`, 49 s, success).
- **Deploy freeze:** in effect from 22:00 +06 tonight. Emergency-only pushes after that.

## Architecture (what was built)

| Module | Responsibility |
| --- | --- |
| `app/models/` | Frozen Pydantic event/decision schemas, rule AST dataclasses, session state types |
| `app/validation.py` | Stateless validation with exact error precedence (`MALFORMED_JSON` → `MISSING_FIELD` → `INVALID_FIELD` → `UNKNOWN_TYPE`), `type(v) is int` strictness |
| `app/rules/keywords.py`, `parser.py` | Table-driven English→AST compiler; full phrase map pinned in `docs/CONTRACT.md` §4.4–4.5; fail-closed `RuleCompileError` → 422 |
| `app/rules/evaluate.py` | Priority-ordered evaluator, type-strict operators, missing-fact-is-false, stop/default, freeze detection |
| `app/facts/builtin.py`, `windows.py`, `registry.py` | 8 built-ins + full `f.*` windowed feature table (pinned scopes/windows/include-current in CONTRACT §5.2), first-read-order `facts` assembly |
| `app/state/store.py` | In-memory `MemoryStore`: per-session and per-`(session, account)` `asyncio.Lock`s, canonical `build_session` |
| `app/engine/session.py` | Sequencing, `asyncio.Event` gap waits (lock-free), skip-mode staleness, canonical-JSON idempotency, cached responses |
| `app/engine/pipeline.py` | 7-step money pipeline, ledger (HOLD reserve / FREEZE / INTERNAL credit / verdicts), hold capacity, exact explanation format |
| `app/engine/decide.py` | Check precedence, session/rules lifecycle (`RULES_UPDATE` applied at processing time), `UNKNOWN_ACCOUNT` scope |
| `app/api/routes.py`, `app/main.py` | `/health` exact body; `/decide` raw-body (no FastAPI 422 leakage); `workers=1` enforced |

Key design points (all pinned in `docs/CONTRACT.md`):

- **No database, no new dependencies.** In-memory state, single uvicorn worker (`app/__main__.py`).
- **Gap mode:** production default `skip` (buffered ooo wait up to `gap_timeout_ms`, then missing
  seqs are skipped and late arrivals get `409 STALE_SEQ`). `GAP_MODE=lenient` exists only for the
  fixture-faithful offline replay (`scripts/replay_night0.py --gap-mode lenient`), because Night_0
  records a 66 s-late seq 3 being accepted.
- **`event.amount`** is an evaluation-only pseudo-fact (CONTRACT Amendment 1): supplied from the
  event, excluded from response `facts`/`explanation` (the fixture proves this).
- **Timezone:** `app/clock.py` falls back to fixed UTC+6 when the host lacks a tz database, so
  the container cannot crash on import.

## Files involved

- Contract: `docs/CONTRACT.md` (frozen; amendments require the orchestrator)
- Problem set: `problem_set/night_watch_complete_guide.md`, `Night_Watch_Night_0.json`, two PDFs
- Tests: `tests/test_validation.py`, `tests/test_rules/`, `tests/test_facts/`, `tests/test_state/`,
  `tests/test_engine/`, `tests/test_api/`, `tests/integration/` (golden replay, gap-skip, error
  matrix, burst, rules-update drain regression)
- Ops: `deploy/`, `.github/workflows/ci.yml`, `.github/workflows/deploy.yml`, `scripts/replay_night0.py`

## What changed

1. Froze the canonical contract and models (M0) from the problem guide + fixture.
2. Built the engine in a parallel multi-agent swarm: validation (A), rule compiler (B1), evaluator
   (B2), facts registry (C1+C2), memory store (D), session machine + pipeline + golden replay (E),
   HTTP surface + ops (F). Merged in dependency order (M1 → M2 → M3) with full CI gates at each step.
3. Fixed two integration issues found during merge review:
   - `RULES_UPDATE` ruleset replacement now happens **at processing time** (pending-rules map on
     the session), so a buffered higher-seq event drained in the same `submit` call evaluates under
     the new ruleset; regression test `tests/integration/test_rules_update_drain.py`.
   - `clock.py` tz fallback for hosts without a tz database.
4. Deployed: CI green → multi-arch image → EC2 → live `/health` exact and full Night_0 replay
   against `https://api.jubayernafim.me`.

## What failed and why

| Issue | Root cause | Resolution |
| --- | --- | --- |
| `ZoneInfoNotFoundError` on the Windows host | `.venv` had no `tzdata` (gitignored venv only) | Added fixed UTC+6 fallback in `app/clock.py`; no dependency change |
| Rules update could be evaluated with stale rules | `session.ruleset` replaced after `submit()`, but `submit` drains buffered events | Pending-rules map applied inside the process callback; regression test added |
| `event.amount` rules silently never fired | No fact provider for `event.*` leaves (registry returns None) | Engine fills `event.amount` from the event; response facts/explanation filter `event.*` (Amendment 1) |
| `pytest-asyncio` absent | Not in dev deps | Tests use `asyncio.run` inside sync test functions |
| Starlette `httpx2` deprecation warning | Upstream ecosystem | Harmless; all tests pass |

## Probable next steps

1. **Operate the 48 h window** (Dec 10 22:00 → Dec 12 22:00 +06): watch `/health`, keep deploys
   frozen, rollback path in `deploy/deploy.sh` is emergency-only.
2. If the grader contradicts a pinned assumption, flip in one place: `GAP_MODE` default
   (`app/api/routes.py`), `ANALYST_VERDICT` unknown-ref policy (`app/engine/decide.py`), or an
   ambiguity table row in `docs/CONTRACT.md` + parser (B1) or facts (C1/C2).
3. Post-window cleanup: remove the unused `db` service/`POSTGRES_*` plumbing from `deploy/` after
   confirming the grader never needs persistence; prune the `problem_set` PDFs if desired.
4. Optional hardening: structured logging, request rate limiting, uptime alerting.

Operational quick reference:

```bash
curl -sS https://api.jubayernafim.me/health
python scripts/replay_night0.py --base https://api.jubayernafim.me --gap-mode lenient
gh run list --workflow Deploy --limit 5
ssh -i "C:\Users\Jubayer\.ssh\ec2_keys.pem" ubuntu@13.229.225.65
cd ~/night-watch && sudo docker compose logs -f api
```
