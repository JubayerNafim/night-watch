# Night Watch

A real-time fraud-decision engine for Byte City Bank. The bank's risk desk rewrites its
fraud rules as **spoken English** and pushes them live in the middle of the night; Night
Watch compiles those rules, replays each night's events back into order, keeps every
account balance exact, and returns the one correct decision for every event — under
out-of-order delivery, duplicates, and concurrent bursts.

This is the solution to **Mission 01 (Online Preliminary)** of the RUET CSE Fest 2K27
"Byte City AI Hackathon". The graded surface is exactly two endpoints.

| Method | Path       | Purpose                                                        |
| ------ | ---------- | -------------------------------------------------------------- |
| GET    | `/health`  | Readiness. Body is exactly `{"status": "ok"}` (HTTP 200).       |
| POST   | `/decide`  | One event JSON in, one decision JSON out (HTTP 200 or error).   |

> **Authority.** The frozen, behavior-defining specification is
> [docs/CONTRACT.md](docs/CONTRACT.md). Every design decision in this codebase is traced
> to a section there. Where the problem PDF and the contract disagree, the contract wins.

---

## 1. The problem in one paragraph

The grader streams many simulated "nights" to the service. A night is one `session_id`
with events numbered `seq = 1..N`. For each event the service must (1) put it in its
correct `seq` position even though events arrive late, duplicated, or out of order;
(2) maintain per-night state — balances, holds, freezes, and full history; (3) compile
the live ruleset (which can be **replaced mid-night**) into exact rules and evaluate them;
and (4) return the single correct response synchronously, within 8 seconds.

Four properties make it hard, and each maps to an explicit design decision below:

| Twist                | Meaning                                                              | Where it is handled                 |
| -------------------- | -------------------------------------------------------------------- | ----------------------------------- |
| Rules are spoken, and change | Rules arrive as natural English and are swapped mid-night via `RULES_UPDATE`. | [Rule compiler](#6-rule-language) |
| Money is real        | Balances must stay exact under concurrent requests for the same account. | [Ledger](#8-ledger) + [locks](#9-concurrency) |
| Delivery is messy    | Events arrive out of order, twice, late, or never.                    | [Session machine](#5-session-machine) |
| Mistakes have consequences | Fraud you miss comes back; every Taka saved or lost is scored.        | [Pipeline](#4-decision-pipeline) + [facts](#7-facts) |

---

## 2. Architecture

### 2.1 Core principles

- **Single process, in-memory state, no database.** All state lives in one
  `MemoryStore` keyed by `session_id`. Nights are isolated; nothing carries over between
  them, and nothing is ever queried across sessions — so a database adds a round-trip
  and a failure mode with no benefit. The Postgres service in
  `deploy/docker-compose.yml` is leftover starter infrastructure and is **not used** by
  the engine.
- **One Uvicorn worker** (`workers=1`, enforced in `app/__main__.py`). Two workers would
  serve divergent copies of the same in-memory night.
- **Deterministic, not probabilistic.** There is exactly one correct response per event.
  The rule compiler is a conservative parser that either produces the exact AST or raises
  `422 COMPILATION_FAILED` — it never guesses. No LLM, no external state, no new
  dependencies.
- **Async with two lock families.** One `asyncio.Lock` per session (sequencing) and one
  per `(session_id, account_id)` (ledger). Lock order is always session → account, and no
  lock is ever held across a gap wait.

### 2.2 Module map

```text
app/
├── main.py                 # FastAPI assembly; "/" and "/api" are ops-only conveniences
├── api/routes.py           # the graded surface: GET /health, POST /decide
├── validation.py           # stateless payload validation (§1 precedence)
├── engine/
│   ├── decide.py           # orchestrator: validation → session → account → submit
│   ├── session.py          # ordering, out-of-order buffer, gap timeout, idempotency
│   └── pipeline.py         # the 7-step money pipeline + explanation formatting
├── state/store.py          # MemoryStore + session/account locks
├── rules/
│   ├── keywords.py         # English → keyword/operator vocabulary (data-first)
│   ├── parser.py           # rule text → frozen AST (conservative, never guesses)
│   └── evaluate.py         # AST evaluator with strict type/missing semantics
├── facts/
│   ├── registry.py         # fact-name collection + dispatch for the response "facts"
│   ├── builtin.py          # the 8 built-in facts (account.balance, txn.*, counterparty.*)
│   ├── windows.py          # the time-windowed f.* features
│   └── types.py            # FactContext / FactFn / FactValue
├── clock.py                # Asia/Dhaka (UTC+06:00) timezone, with fallback
└── models/                 # pydantic events + frozen dataclasses (rules_ast, state_types)
docs/CONTRACT.md            # the frozen specification
scripts/replay_night0.py    # golden Night-0 replay / live smoke test
tests/                      # 423 tests across 17 files
```

### 2.3 Component diagram

```mermaid
flowchart TB
    subgraph Ingress
        GW["Caddy reverse proxy<br/>(HTTPS, ports 80/443)"]
        API["FastAPI · app/api/routes.py<br/>GET /health · POST /decide"]
    end

    GW --> API

    subgraph Engine["Decision engine"]
        VAL["app/validation.py<br/>stateless 400 checks"]
        ORCH["app/engine/decide.py<br/>orchestrator / precedence"]
        SM["app/engine/session.py<br/>ordering · buffer · idempotency"]
        PIPE["app/engine/pipeline.py<br/>7-step money pipeline"]
        STORE["app/state/store.py<br/>in-memory sessions + locks"]
        RULES["app/rules/<br/>parser + evaluator"]
        FACTS["app/facts/<br/>built-ins + f.* windows"]
        CLOCK["app/clock.py<br/>Asia/Dhaka time"]
    end

    API --> VAL --> ORCH
    ORCH --> SM
    ORCH --> STORE
    SM --> PIPE
    PIPE --> RULES
    PIPE --> FACTS
    PIPE --> CLOCK
    RULES --> FACTS
    STORE -. shared in-memory state .-> PIPE
```

---

## 3. Request lifecycle

```mermaid
sequenceDiagram
    participant G as Grader
    participant A as /decide (routes.py)
    participant O as engine/decide.py
    participant S as engine/session.py
    participant P as engine/pipeline.py

    G->>A: POST /decide (raw JSON body)
    A->>O: ingest(raw_body)
    O->>O: parse → validate (MALFORMED/MISSING/INVALID/UNKNOWN_TYPE)
    O->>O: UNKNOWN_SESSION / UNKNOWN_ACCOUNT
    O->>S: submit(event)
    alt seq == next_seq (in order)
        S->>P: process_event()
        P-->>S: Decision
        S->>S: cache + advance + drain buffered
    else seq > next_seq (out of order)
        S->>S: buffer + register gap Event
        S-->>S: await gap (≤ gap_timeout_ms, no locks)
        Note over S: gap filled → process in order<br/>gap expired → skip missing seqs (STALE later)
    else seq already cached (duplicate)
        S-->>O: replay cached body (or 409 PAYLOAD_MISMATCH)
    else seq < next_seq
        S-->>O: 409 STALE_SEQ
    end
    O-->>A: (status, body)
    A-->>G: HTTP response
```

---

## 4. Decision pipeline

Money-out events (`TRANSFER`, `MFS_CASHOUT`, `CARD_TXN`, `BILL_PAY`) run the seven steps
of CONTRACT §3, in order. The first step that produces a response ends the pipeline
(steps 5–7 always follow step 4):

1. **Frozen account** → `DECLINE` / `["ACCOUNT_FROZEN"]` (no facts, no explanation).
2. **Insufficient funds** (`available < amount`) → `DECLINE` / `["INSUFFICIENT_FUNDS"]`.
3. **Rule engine** — enabled rules sorted by `(priority asc, id asc)`; every match appends
   to `matched_rules`; a matching `stop` rule halts. Final decision/reason come from the
   **last** matched rule, or the ruleset default if none matched.
4. **Hold capacity** — a final `HOLD` past `hold_capacity_per_hour` (for this Dhaka-clock
   hour) is downgraded to `APPROVE` with `["HOLD_CAPACITY_EXCEEDED"]`; `matched_rules`
   unchanged.
5. **Freeze** — a final `DECLINE` where a matched DECLINE rule had `freeze: true` emits
   `actions: [{"type":"FREEZE", ...}]` and freezes the account permanently.
6. **Ledger effect** — `APPROVE` debits (and credits the receiver on `INTERNAL`); `HOLD`
   reserves; `DECLINE` changes nothing.
7. **Response assembly** — `balance_after`, the graded `facts` object, and the
   `explanation` string; the response is cached under `seq`.

Money-in (`SALARY_CREDIT`, `REMITTANCE_IN`) always credits — even a frozen account — and
returns `APPROVE` / `["NONE"]` with no rules. Every other event returns the plain ACK
`{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}` (an
`ANALYST_VERDICT` applies its ledger effects first, then ACKs).

---

## 5. Session machine

Ordering, out-of-order handling, and idempotency are the domain of
[`app/engine/session.py`](app/engine/session.py):

- **In order** (`seq == next_seq`): process under the session lock, cache, then drain any
  contiguous buffered events.
- **Out of order** (`seq > next_seq`): buffer the event, register an `asyncio.Event` for
  the smallest missing seq, and wait on it up to `gap_timeout_ms` **with no locks held**.
  When the gap fills, the buffered events are drained in `seq` order. On timeout the
  missing seqs are marked skipped and processing advances; a late arrival for a skipped
  seq returns `409 STALE_SEQ`.
- **Duplicates**: an already-answered `seq` is compared with a **type-strict canonical
  JSON** payload (sorted keys; `1` ≠ `true` ≠ `1.0`). Identical → replay the cached body,
  even after a `RULES_UPDATE`. Different → `409 PAYLOAD_MISMATCH`, state untouched.
- **Gap modes**: production uses `skip` (timeout advances past missing seqs). `lenient`
  is offline-replay-only and never skips; `scripts/replay_night0.py` uses it to reproduce
  the fixture's recorded 66-second-late acceptance.
- **Isolation**: every mutable structure is keyed by `session_id` (and the ledger further
  by `account_id`); nothing leaks between nights.

---

## 6. Rule language

A ruleset arrives in `SESSION_START.config.rules` and as a complete replacement in each
`RULES_UPDATE`. Only `version`, `default`, and each rule's `id`/`priority`/`enabled` are
JSON; each rule's condition, outcome, and stop flag are **one piece of natural English**.

The compiler pipeline is:

```
rule text → normalize → split outcome phrases → parse condition → frozen AST
```

- [`app/rules/keywords.py`](app/rules/keywords.py) is the data-first vocabulary: every
  phrase a risk officer can say (conditions, operators, outcomes, stop/continue, and the
  `f.*` count-phrase map) is one table entry. Extending the language never touches parser
  control flow.
- [`app/rules/parser.py`](app/rules/parser.py) splits on top-level commas/`and`/`or`
  (masking quotes, parentheses, and `one of …` lists), extracts the outcome, and builds
  `Leaf` / `AllCond` / `AnyCond` / `NotCond` nodes.
- **Conservative by design**: anything that cannot be mapped exactly raises
  `RuleCompileError`, which becomes `422 COMPILATION_FAILED`. A `SESSION_START` that fails
  to compile still creates the night (default rule only); a failed `RULES_UPDATE` keeps
  the previous ruleset.
- [`app/rules/evaluate.py`](app/rules/evaluate.py) applies the strict §4.3 semantics:
  missing/null/wrong-type leaves are `false` for every operator except `is_missing`;
  `bool` and `int` are distinct types; `not` flips a false leaf to true.

---

## 7. Facts

The response `facts` object contains **exactly** the fact names referenced by enabled
rules' leaves, in first-read evaluation order — built-ins and `f.*` alike. `event.*`
pseudo-facts are evaluation-only and are excluded from the response (Night-0's recorded
body omits `event.amount`).

- Built-ins ([`app/facts/builtin.py`](app/facts/builtin.py)): `account.balance`,
  `txn.hour`, `txn.geo_is_home`, `txn.amount_pct_of_monthly_avg`,
  `counterparty.is_new`, `counterparty.first_seen_days`,
  `counterparty.confirmed_fraud`, `counterparty.mins_since_beneficiary_add`.
- Windowed features ([`app/facts/windows.py`](app/facts/windows.py)): ~60 `f.*` facts
  (counts, sums, maxes, distinct counts, "minutes since", and "latest value") generated
  from a small set of factories over `FactContext`. Window rule is
  `0 <= (t - e) <= W` (both bounds inclusive), scoped by account/customer/device/
  counterparty/biller, with "include current" per the contract table.

---

## 8. Ledger

[`app/engine/pipeline.py`](app/engine/pipeline.py) + [`app/models/state_types.py`](app/models/state_types.py):

- `Account` holds `balance`, `reserved`, `frozen`, and `holds {seq → Hold}`;
  `available = balance − reserved`.
- Money-in credits `balance` even when frozen. `APPROVE` debits (INTERNAL credits the
  receiver now); `HOLD` reserves (receiver **not** credited yet); `DECLINE` changes nothing.
- `ANALYST_VERDICT` on an open hold: `LEGIT` captures (and credits the INTERNAL receiver);
  `FRAUD` releases the reservation. A `FRAUD` verdict on any `TRANSFER` also marks its
  payee `counterparty.confirmed_fraud` for the rest of the night.
- A `FREEZE` is permanent for the night; money-in is unaffected.

---

## 9. Concurrency

[`app/state/store.py`](app/state/store.py) owns the state and two lock families:

1. One `asyncio.Lock` per `session_id` for sequencing decisions.
2. One `asyncio.Lock` per `(session_id, account_id)` for ledger mutations.

Rules: acquire **session → account** (never the reverse); never hold a lock across a gap
`Event.wait()`. This lets different nights (and different accounts within a night) run
independently while keeping each account's balance exact under a 30-request burst.
`tests/integration/test_burst.py` proves 30 concurrent calls against one account settle
to the serial result with no deadlock and no 500s.

---

## 10. Repository layout

```text
app/            the decision engine (see §2.2 module map)
tests/          423 tests — unit + integration (golden Night-0, gap skip, error matrix, burst)
docs/CONTRACT.md the frozen specification every module cites
scripts/        replay_night0.py — golden replay and live smoke test
deploy/         Caddyfile + docker-compose.yml + deploy.sh (server only)
problem_set/    the released problem statement, rule language, and Night-0 fixture
.github/        CI (lint/typecheck/test + image) and Deploy (SSH to EC2)
```

---

## 11. Rebuild / local development

```bash
python3 -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
```

Run the service:

```bash
uvicorn app.main:app --reload --host 0.0.0.0 --port 3000
# or, without reload (uses $PORT, default 3000):
python -m app
```

| Command   | Purpose                          |
| --------- | -------------------------------- |
| `ruff check .`  | Lint                      |
| `mypy app tests` | Type check (strict)       |
| `pytest`        | Run all 423 tests         |
| `python scripts/replay_night0.py` | Replay the golden fixture in-process |

Replay against a live deployment:

```bash
python scripts/replay_night0.py --base https://api.example.com
```

### Contract check

Any behavior question is answered by [docs/CONTRACT.md](docs/CONTRACT.md). The golden
gate is `tests/integration/test_night0_replay.py`, which feeds every delivery of
`problem_set/Night_Watch_Night_0.json` and asserts each status and body **byte-for-byte**.

---

## 12. CI/CD and deployment

1. **CI** (`.github/workflows/ci.yml`) runs `ruff check`, `mypy app tests`, and `pytest`
   on every push and PR. On `main` it also builds a multi-arch image
   (`linux/amd64`, `linux/arm64`) and pushes it to GHCR as `:sha-<commit>` and `:latest`.
2. **Deploy** (`.github/workflows/deploy.yml`) runs after CI succeeds on `main` (or
   manually via `gh workflow run Deploy`): it copies `deploy/` to the EC2 server, pulls
   the image, starts Caddy + the API, waits on `/health`, and rolls back on failure.

Live base URL: `https://api.jubayernafim.me`. Full operational reference:
[DEPLOYMENT.md](DEPLOYMENT.md).

> The engine is database-free; the Postgres service in `deploy/docker-compose.yml` is
> unused by the solution and can be ignored.
