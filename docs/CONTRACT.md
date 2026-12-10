# Night Watch — Frozen Contract (v1)

> **Authority:** this file. Written 2026-12-10 from `problem_set/night_watch_complete_guide.md` and `problem_set/Night_Watch_Night_0.json`.
> Any behavior not specified here must be raised as a contract-amendment question — never guessed.
> Where this document says **pinned**, it overrides intuition and the guide text.

---

## 0. Endpoints

| Method | Path | Success | Notes |
|---|---|---|---|
| GET | `/health` | `200` body exactly `{"status": "ok"}` | readiness ≤ 90 s after start |
| POST | `/decide` | `200` + decision JSON | one JSON event object per request, ≤ 8 s (including out-of-order gap waiting) |

- Request `Content-Type: application/json`; the raw body is parsed by the service (no framework default validation errors may leak — every failure returns `{"error": "<CODE>"}`).

## 1. Errors and validation precedence

Every error response body is exactly `{"error": "<CODE>"}`.

| Status | Code | Trigger | State impact |
|---|---|---|---|
| 400 | `MALFORMED_JSON` | Body is not valid JSON or not a JSON object (array/string/number/null) | none |
| 400 | `MISSING_FIELD` | Required field absent or null (except optional `memo`) | none |
| 400 | `INVALID_FIELD` | Wrong JSON type or invalid value (amount ≤ 0, non-int amount, bad timestamp, unknown `rail`/`entry_mode`/`verdict`, boolean where int required, `ts` not strictly increasing by `seq`, `SESSION_START` with `seq != 1`, `ANALYST_VERDICT` with unknown `ref_seq`) | none |
| 400 | `UNKNOWN_TYPE` | `type` is a string but not one of the 15 valid event types | none |
| 400 | `UNKNOWN_SESSION` | `session_id` has not received a `SESSION_START` yet | none |
| 400 | `UNKNOWN_ACCOUNT` | money-event `account_id` (or `counterparty.account_id` on `INTERNAL` transfer) not in `config.accounts` | none |
| 409 | `PAYLOAD_MISMATCH` | duplicate `seq` arrives with a different payload (type-strict canonical JSON comparison) | original state preserved |
| 409 | `STALE_SEQ` | event arrives for a `seq` the session has already moved past (gap expiry or a later seq processed) | never enters history |
| 422 | `COMPILATION_FAILED` | rules in `SESSION_START` / `RULES_UPDATE` fail to compile | **consumes `seq`**; SESSION_START → night runs with default rule only; RULES_UPDATE → previous ruleset stays active |

**Precedence:** `MALFORMED_JSON` → `MISSING_FIELD` (envelope fields first, then type-specific) → `INVALID_FIELD` → `UNKNOWN_TYPE` → `UNKNOWN_SESSION` → `UNKNOWN_ACCOUNT` → then session ordering (`PAYLOAD_MISMATCH` / `STALE_SEQ`) → then compilation (`COMPILATION_FAILED`).

### Pinned validation rules

- **Type strictness:** integer fields require `type(v) is int` — Python booleans never match `1`/`0`. Booleans require `type(v) is bool`. Timestamps are ISO-8601 strings with offset (e.g. `2026-12-10T22:30:00+06:00`).
- **`ts` strictly increasing by `seq` (not by HTTP arrival order):** for an arriving event with `seq = s`, require `prev_processed.ts < event.ts` and, when a buffered event with the smallest buffered seq `> s` exists, `event.ts < that_buffered.ts`. Violation → `INVALID_FIELD`.
- **`SESSION_START`:** must have `seq == 1`; otherwise `400 INVALID_FIELD` (it is not buffered).
- **`UNKNOWN_ACCOUNT` scope — money events only:**
  - Money-In (`SALARY_CREDIT`, `REMITTANCE_IN`) and Money-Out (`TRANSFER`, `MFS_CASHOUT`, `CARD_TXN`, `BILL_PAY`): `account_id` must be in `config.accounts`.
  - `INTERNAL` transfers additionally validate `counterparty.account_id`.
  - Security/control events (`LOGIN`, `SIM_SWAP`, `DEVICE_CHANGE`, `PASSWORD_RESET`, `BENEFICIARY_ADD`, `ANALYST_VERDICT`, `SESSION_*`, `RULES_UPDATE`) never trigger `UNKNOWN_ACCOUNT`; `BENEFICIARY_ADD.beneficiary.account_id` is external and never checked against `config.accounts`.
- **`ANALYST_VERDICT`:** `ref_seq` must reference a processed event; otherwise `400 INVALID_FIELD`.
- Unknown extra fields in the payload are ignored (not rejected).
- `received_at` is required on every event per the guide envelope spec; it is stored but never used by rules or the pipeline.

## 2. The 15 event types

Envelope (all events): `session_id` (str), `seq` (int), `type` (str), `ts` (timestamp), `received_at` (timestamp).

`Customer`: `id`, `segment`, `age_band`, `avg_monthly_out` (int), `home_geo`, `account_age_days` (int), `last_active_days` (int).
`Counterparty`: `account_id`, `bank`, `name`, `first_seen` (timestamp or `null`; `null` = never seen).
`AccountConfig`: `account_id`, `customer_id`, `balance` (int ≥ 0).
`RulesConfig`: `version` (str), `default` (`{decision, reason}`), `rules` (list of `{id, priority(int), enabled(bool, default true), text}`).

| Category | `type` | Required fields (beyond envelope) |
|---|---|---|
| Control | `SESSION_START` | `config` (`night_start`, `night_end`, `hold_capacity_per_hour` int ≥ 0, `gap_timeout_ms` int > 0, `accounts[]`, `rules`) |
| Control | `RULES_UPDATE` | `rules` |
| Control | `SESSION_END` | none |
| Money-In | `SALARY_CREDIT` | `customer`, `account_id`, `amount` (int > 0), `source` |
| Money-In | `REMITTANCE_IN` | `customer`, `account_id`, `amount`, `source_country` |
| Money-Out | `TRANSFER` | `customer`, `account_id`, `amount`, `rail` (`NPSB`\|`BEFTN`\|`RTGS`\|`INTERNAL`), `device_id`, `geo`, `counterparty`, `memo` (optional) |
| Money-Out | `MFS_CASHOUT` | `customer`, `account_id`, `amount`, `agent_id`, `geo`, `memo` (optional) |
| Money-Out | `CARD_TXN` | `customer`, `account_id`, `amount`, `card_id`, `merchant`, `entry_mode` (`ONLINE`\|`POS`) |
| Money-Out | `BILL_PAY` | `customer`, `account_id`, `amount`, `biller_category` |
| Security | `LOGIN` | `customer`, `device_id`, `geo`, `success` (bool) |
| Security | `SIM_SWAP` | `customer` |
| Security | `DEVICE_CHANGE` | `customer`, `old_device_id`, `new_device_id` |
| Security | `PASSWORD_RESET` | `customer`, `device_id`, `method` |
| Security | `BENEFICIARY_ADD` | `customer`, `beneficiary` (`account_id`, `bank`, `name`) |
| Review | `ANALYST_VERDICT` | `ref_seq` (int), `verdict` (`FRAUD`\|`LEGIT`) |

Set memberships (used everywhere):
- `MONEY_IN_TYPES = {SALARY_CREDIT, REMITTANCE_IN}`
- `MONEY_OUT_TYPES = {TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY}`
- `NON_MONEY_TYPES` = the remaining 9 control/security/review types.

## 3. Decision body and the 7-step pipeline

Wire shape (keys in this order; `balance_after`/`facts`/`explanation` omitted when not applicable):

```json
{"decision": "ACK|APPROVE|HOLD|DECLINE", "reason_codes": ["…"], "matched_rules": ["…"],
 "actions": [], "balance_after": 65000,
 "facts": {"f.mins_since_sim_swap": 15},
 "explanation": "HOLD by R-ATO-03 (ACCOUNT_TAKEOVER); facts: f.mins_since_sim_swap=15, counterparty.is_new=true, f.out_count_10m=0, f.failed_logins_45m=2."}
```

- **Non-money events** → exactly `{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}` (no `balance_after`, `facts`, `explanation`). `ANALYST_VERDICT` applies its ledger/flag effects first, then returns this ACK.
- **Money-In** → credit `amount` immediately (even if frozen), then `{"decision":"APPROVE","reason_codes":["NONE"],"matched_rules":[],"actions":[],"balance_after":<new available>}`. No `facts`/`explanation`. Pipeline stops.
- **Money-Out pipeline, in order:**
  1. **Frozen:** final `DECLINE`, `reason_codes:["ACCOUNT_FROZEN"]`, `matched_rules:[]`, `actions:[]`, `balance_after`. Stop. (No facts/explanation.)
  2. **Insufficient funds:** `available_balance < amount` → `DECLINE`, `["INSUFFICIENT_FUNDS"]`, empty matched/actions, `balance_after`. Stop. (No facts/explanation.)
  3. **Rule engine:** enabled rules sorted by `(priority asc, id asc ASCII)`; evaluate `when` in order. Every matching rule appends its `id` to `matched_rules`. Evaluation halts after a matched rule with `stop: true`. The final `decision` is the **strictest** decision among the matched rules (`DECLINE` > `HOLD` > `APPROVE`); if none matched, from `ruleset.default`. `reason_codes` holds the reasons of the matched rules whose decision is the winning one, in evaluation order, deduplicated. (`actions` not yet final.)
  4. **Hold capacity:** if final decision is `HOLD`, count final `HOLD`s already recorded in the current Dhaka clock hour (`txn.hour` of this event). If that count ≥ `hold_capacity_per_hour` → decision becomes `APPROVE`, `reason_codes:["HOLD_CAPACITY_EXCEEDED"]`, `matched_rules` unchanged. Capacity never regenerates on verdicts.
  5. **Freeze action:** only if final decision is `DECLINE` and at least one matched rule had `then.decision == "DECLINE"` **and** `then.freeze == true` → `actions: [{"type":"FREEZE","account_id":"<account_id>"}]`, account frozen permanently for the rest of the night. Otherwise `actions: []`.
  6. **Ledger:** `APPROVE` → `balance -= amount` (`INTERNAL`: also credit `counterparty.account_id` immediately). `HOLD` → `reserved += amount` (hold recorded under `ref_seq`; `INTERNAL` receiver NOT credited). `DECLINE` → no balance change.
  7. **Response assembly:** `balance_after` = available balance after the effect; `facts` = **exactly the fact names referenced by enabled rules' leaves** (built-ins and `f.*` alike), in first-read order during rule evaluation; `explanation` per §4.6. Cache the response under `seq` before returning.
- If step 1 or 2 stops the pipeline, `facts` and `explanation` are omitted entirely (the rule engine never ran).

## 4. Rule language

### 4.1 Compiled AST

```json
{"id": "R-ATO-02",
 "when": {"all": [{"fact":"f.mins_since_sim_swap","op":"lte","value":60},
                  {"fact":"counterparty.is_new","op":"eq","value":true},
                  {"any": [{"fact":"event.amount","op":"gte","value":50000},
                           {"fact":"f.out_count_10m","op":"gte","value":1}]}]},
 "then": {"decision":"DECLINE","reason":"ACCOUNT_TAKEOVER","freeze":true},
 "stop": true}
```

Runtime types (frozen, `app/models/rules_ast.py`): `Leaf(fact, op, value)`, `AllCond(children)`, `AnyCond(children)`, `NotCond(child)`, `ThenClause(decision, reason, freeze)`, `CompiledRule(id, priority, enabled, when, then, stop)`, `RuleSet(version, default, rules)`.

### 4.2 Operators

`eq`, `neq`, `gt`, `gte`, `lt`, `lte`, `in`, `not_in`, `contains_any`, `is_missing`.

- `in`/`not_in`: fact value must be a member of the rule's list value (type-strict equality).
- `contains_any`: value is a list of substrings; fact must be a string; compare after Unicode NFC normalization + lowercase. True if any substring is contained.
- `is_missing`: true iff the fact is missing, `null`, or absent from the facts dict.

### 4.3 Missing / type-mismatch semantics (pinned)

For every operator **except `is_missing`**, if the fact is missing, `null`, or of a mismatched JSON type for the operator (e.g. boolean `true` vs integer `1`, int vs string), the leaf evaluates to **`false`** — including `neq` and `not_in`. Wrapping `{"not": <leaf>}` flips `false` → `true`.

Compatibility: `eq/neq` require same type class (bool vs int are distinct; int and float compare numerically); `gt/gte/lt/lte` require both numeric (bool never numeric); `in/not_in/contains_any` follow the same rules per element.

### 4.4 Condition phrase map (English → AST)

Normalization before matching: lowercase, collapse whitespace, normalize punctuation. Conditions are split on `,` and ` and `; `either … or …` produces `any`; "three things come together" and "on top of both of those" are connectives (no leaf). All condition templates below are **required**:

| Phrase template (normalized) | Leaf |
|---|---|
| `(the customer's )?(latest )?sim (was )?swap(ped)? N minutes? ago( or less)?` / `latest sim swap was N minutes ago or less` | `f.mins_since_sim_swap lte N` |
| `failed to log in N or more times in the M minutes before this (event|transfer)` | `f.failed_logins_{M}m gte N` |
| `(it'?s )?a transfer to (a )?payee (they|the customer) (have|has) never paid before` | `counterparty.is_new eq true` |
| `the amount is at least N taka` / `N taka or more` | `event.amount gte N` |
| `the amount is more than N taka` | `event.amount gt N` |
| `the amount is less than N taka` | `event.amount lt N` |
| `(already )?(sent|made) N or more outgoing payments? (…)? in the M minutes before this (one|event)` | `f.out_count_{M}m gte N` |
| `(the )?account balance is (X or less|at least X|more than X|less than X)` | `account.balance <op> X` |
| `(the )?transaction hour is (one of …|X)` | `txn.hour in/eq …` |
| `(the )?geo is (not )?home` | `txn.geo_is_home eq true/false` |
| `the amount is X% or more of the monthly average` | `txn.amount_pct_of_monthly_avg gte X` |
| `(the )?payee (was )?first seen N days ago or less` | `counterparty.first_seen_days lte N` |
| `the (payee|counterparty) (was )?confirmed (as )?fraud` | `counterparty.confirmed_fraud eq true` |
| `(the )?beneficiary was added N minutes ago or less` | `counterparty.mins_since_beneficiary_add lte N` |
| `(the )?device (was )?changed N minutes ago or less` | `f.mins_since_device_change lte N` |
| `(the customer )?failed (to log in )?N minutes ago or less` | `f.mins_since_fail lte N` |
| `(the customer )?(last )?logged in N minutes ago or less` | `f.mins_since_login lte N` |
| `(the )?password was reset N minutes ago or less` | `f.mins_since_reset lte N` |
| `(the )?last outgoing (payment|transaction) was N minutes ago or less` | `f.mins_since_out lte N` |
| `(the )?(last )?memo (is|equals) "X"` | `f.last_memo eq "X"` |
| `(the )?(last )?outgoing memo (is|equals) "X"` | `f.last_out_memo eq "X"` |
| `(the )?reset method (is|equals) X` | `f.last_reset_method eq "X"` |
| `(the )?new device (is|equals) X` | `f.new_device eq "X"` |
| `N or more <count phrase> in the (last )?M minutes` | matched count fact `gte N` per §5.2 |

Count phrases mapping (case-insensitive, singular/plural): "bill payments"→`f.bills_{M}m`; "card transactions"→`f.card_txn_{M}m` / `f.card_count_{M}m` by explicit window keyword; "card payments"→`f.card_cnt_5m` when M=5; "cash-outs"/"cash withdrawals"→`f.cashouts_{M}m`; "large transactions (≥10000)"→`f.dev_big_60m`; "failed logins (on this device)"→`f.dev_fail_{M}m` / `f.failed_logins_{M}m` by subject ("on this device" vs customer); "outgoing payments"→`f.out_count_{M}m`; "small card payments (≤100)"→`f.small_card_10m`; "agents"→`f.agents_90m`; "senders to this payee"→`f.senders_to_cp_60m` / `f.cp_senders_{M}m`; "devices"→`f.devices_60m`; "people on this device"→`f.dev_people_60m`; "payers"→`f.payers_60m`; "senders"→`f.senders_15m`.
Window token `M` maps to the exact fact-name window (`10m`, `15m`, ...); if the phrase names a window not present in §5.2 for that family, compilation fails.

### 4.5 Outcome phrase map

| Phrase | Effect |
|---|---|
| `decline it` | `then.decision = "DECLINE"` |
| `hold it (for the analysts)` | `then.decision = "HOLD"` |
| `approve it` | `then.decision = "APPROVE"` |
| `as an account takeover` | `then.reason = "ACCOUNT_TAKEOVER"` |
| `as mule activity` | `then.reason = "MULE_ACTIVITY"` |
| `as a social engineering scam` | `then.reason = "SOCIAL_ENGINEERING_SCAM"` |
| `as card testing` | `then.reason = "CARD_TESTING"` |
| `as a dormant reactivation` | `then.reason = "DORMANT_REACTIVATION"` |
| `with no fraud reason` (or no reason phrase) | `then.reason = "NONE"` |
| `and freeze the account` | `then.freeze = true` (default false) |
| `and don't check any further rules` / `Once that matches, don't check any further rules.` | `stop = true` |
| `and keep checking the rest` | `stop = false` (default false) |

### 4.6 Explanation format (pinned from Night_0)

- Rule matched: `"<FINAL_DECISION> by <last_matched_rule_id> (<FINAL_REASON_CODE>); facts: <k>=<v>, <k>=<v>…"` — fact order = first-read order during rule evaluation; values formatted: `bool` → `true`/`false`, `int` → decimal, `float` → shortest round-trip repr, `str` → raw if `^[A-Za-z0-9_./-]+$` else JSON-quoted, `list` → compact JSON, `None` → `null`.
- No rule matched (default applied): `"<FINAL_DECISION> by default (<FINAL_REASON_CODE>)"`, and the `facts` key is omitted (no enabled rule read any fact).
- When hold-capacity overrides a HOLD to APPROVE: final strings in `explanation` reflect the **final** decision/reason (`APPROVE` / `HOLD_CAPACITY_EXCEEDED`) while `matched_rules` stays unchanged.

## 5. Facts registry

`facts` in a response = exactly the facts read by enabled rules, computed after steps 1–2 pass. Fact functions receive `FactContext(event, session, now)`; only **processed** events (valid, non-duplicate, in `seq` order) are visible in `session.history`.

### 5.1 Built-in facts

| Name | Definition |
|---|---|
| `account.balance` | available balance of the event's `account_id` immediately before this event = `balance − reserved` |
| `txn.hour` | Dhaka clock hour `0–23` of the event `ts` |
| `txn.geo_is_home` | `event.geo == event.customer.home_geo`; missing for money-out types without `geo` (CARD_TXN, BILL_PAY) |
| `txn.amount_pct_of_monthly_avg` | `(amount * 100) // max(1, avg_monthly_out)` — integer floor division, exactly |
| `counterparty.is_new` | `event.counterparty.first_seen is None` (TRANSFER only; missing otherwise) |
| `counterparty.first_seen_days` | `(to_dhaka(t).date() − to_dhaka(first_seen).date()).days`; missing if `first_seen` is `null` (TRANSFER only) |
| `counterparty.confirmed_fraud` | true iff `counterparty.account_id` is in the session's confirmed-fraud set (TRANSFER only) |
| `counterparty.mins_since_beneficiary_add` | floor minutes since the customer's latest `BENEFICIARY_ADD` for this `counterparty.account_id`; missing if never (TRANSFER only) |

**Amendment 1 — `event.*` pseudo-facts (evaluation-only):** rule leaves may reference `event.amount` (CONTRACT §4.4). It is supplied to the evaluator from the event's `amount` field. `event.*` names are **evaluation-only**: they are excluded from the response `facts` dict and from the `explanation` facts suffix (Night_0's recorded `facts` omits `event.amount` while R-ATO-02's AST references it). The engine provides `event.amount` in the evaluator's facts mapping when any enabled rule leaf reads it.

### 5.2 Time-windowed `f.*` features

Window rule: event with `ts = e` is inside window `W` of current event time `t` iff **`0 <= (t − e) <= W`** (both bounds inclusive). "Exclude current" means the arriving event itself is not counted (it is compared by `seq`, not `ts`). Counts/sums default `0`; maxes and "latest" are missing if none; minutes are floor-rounded; distinct counts default `0`.

| Name | Scope key | Source event(s) | Window | Incl. current |
|---|---|---|---|---|
| `f.mins_since_device_change` | `customer.id` | latest `DEVICE_CHANGE` | unbounded | n/a |
| `f.mins_since_fail` | `customer.id` | latest failed `LOGIN` | unbounded | n/a |
| `f.mins_since_login` | `customer.id` | latest successful `LOGIN` | unbounded | n/a |
| `f.mins_since_out` | `account_id` | latest `TRANSFER`/`MFS_CASHOUT`/`CARD_TXN`/`BILL_PAY` | unbounded | n/a |
| `f.mins_since_reset` | `customer.id` | latest `PASSWORD_RESET` | unbounded | n/a |
| `f.mins_since_sim_swap` | `customer.id` | latest `SIM_SWAP` | unbounded | n/a |
| `f.last_memo` | `account_id` | latest `TRANSFER.memo` | unbounded | n/a |
| `f.last_out_memo` | `account_id` | latest `TRANSFER`/`MFS_CASHOUT.memo` | unbounded | n/a |
| `f.last_reset_method` | `customer.id` | latest `PASSWORD_RESET.method` | unbounded | n/a |
| `f.new_device` | `customer.id` | latest `DEVICE_CHANGE.new_device_id` | unbounded | n/a |
| `f.bills_20m` | `account_id` | count `BILL_PAY` | 20 m | no |
| `f.card_30m` | `account_id` | count `CARD_TXN` | 30 m | no |
| `f.card_cnt_5m` | `account_id` | count `CARD_TXN` | 5 m | no |
| `f.card_count_10m` | `account_id` | count `CARD_TXN` | 10 m | no |
| `f.card_txn_15m` | `account_id` | count `CARD_TXN` | 15 m | no |
| `f.cash_count_60m` | `account_id` | count `MFS_CASHOUT` | 60 m | no |
| `f.cashouts_10m` | `account_id` | count `MFS_CASHOUT` | 10 m | no |
| `f.dev_big_60m` | `device_id` | count money-out with `device_id` and `amount >= 10000` | 60 m | no |
| `f.dev_fail_30m` | `device_id` | count failed `LOGIN` | 30 m | no |
| `f.failed_25m` | `customer.id` | count failed `LOGIN` | 25 m | no |
| `f.failed_logins_20m` | `customer.id` | count failed `LOGIN` | 20 m | no |
| `f.failed_logins_30m` | `customer.id` | count failed `LOGIN` | 30 m | no |
| `f.failed_logins_45m` | `customer.id` | count failed `LOGIN` | 45 m | no |
| `f.failed_logins_60m` | `customer.id` | count failed `LOGIN` | 60 m | no |
| `f.out_cnt_60m` | `account_id` | count money-out | 60 m | no |
| `f.out_count_10m` | `account_id` | count money-out | 10 m | no |
| `f.out_count_15m` | `account_id` | count money-out | 15 m | no |
| `f.out_count_20m` | `account_id` | count money-out | 20 m | no |
| `f.out_count_25m` | `account_id` | count money-out | 25 m | no |
| `f.out_count_30m` | `account_id` | count money-out | 30 m | no |
| `f.small_card_10m` | `account_id` | count `CARD_TXN` with `amount <= 100` | 10 m | no |
| `f.cust_amt_60m` | `customer.id` | sum money-out `amount` | 60 m | no |
| `f.out_new_sum_90m` | `account_id` | sum `TRANSFER` amount where `counterparty.first_seen is None` | 90 m | no |
| `f.out_sum_15m` | `account_id` | sum money-out `amount` | 15 m | no |
| `f.out_sum_30m` | `account_id` | sum money-out `amount` | 30 m | no |
| `f.out_sum_60m` | `account_id` | sum money-out `amount` | 60 m | no |
| `f.out_sum_90m` | `account_id` | sum money-out `amount` | 90 m | no |
| `f.out_sum_30m_inc` | `account_id` | sum money-out `amount` | 30 m | **yes** |
| `f.card_max_30m` | `account_id` | max `CARD_TXN` amount | 30 m | no |
| `f.card_max_120m` | `account_id` | max `CARD_TXN` amount | 120 m | **yes** |
| `f.cash_max_45m` | `account_id` | max `MFS_CASHOUT` amount | 45 m | no |
| `f.tr_max_60m` | `account_id` | max `TRANSFER` amount | 60 m | no |
| `f.agents_90m` | `account_id` | distinct `agent_id` in `MFS_CASHOUT` | 90 m | **yes** |
| `f.cp_senders_30m` | `counterparty.account_id` | distinct `customer.id` of `TRANSFER` senders | 30 m | **yes** |
| `f.dev_people_60m` | `device_id` | distinct `customer.id` seen from that device | 60 m | no |
| `f.devices_60m` | `customer.id` | distinct `device_id` seen for that customer | 60 m | no |
| `f.payers_60m` | biller category | distinct `customer.id` of `BILL_PAY` with the same `biller_category` | 60 m | no |
| `f.senders_15m` | `counterparty.account_id` | distinct `customer.id` of `TRANSFER` senders | 15 m | **yes** |
| `f.senders_to_cp_60m` | `counterparty.account_id` | distinct `customer.id` of `TRANSFER` senders | 60 m | **yes** |

Where the guide's naming leaves the scope ambiguous, this table is authoritative for the engine.

## 6. Time math

- All timestamp arithmetic uses exact `datetime` objects (aware, UTC+6).
- `floor_minutes(delta) = delta.days * 1440 + delta.seconds // 60` computed on a non-negative whole-second delta; use `int(total_seconds() // 60)`.
- Dhaka calendar days: `(to_dhaka(t).date() - to_dhaka(first_seen).date()).days`.
- `txn.hour = to_dhaka(ts).hour`.

## 7. Session machine (ordering, out-of-order, idempotency)

State per session: `next_seq` (= last processed + 1), `buffered: dict[seq, Event]`, `cached: dict[seq, Decision]`, `skipped: set[int]`, `gaps: dict[missing_seq, asyncio.Event]`.

- **In-order** (`seq == next_seq`): process under the session sequencing lock, cache the decision, then drain: while `next_seq` is buffered/available, process it in seq order.
- **Out-of-order** (`seq > next_seq`, `GAP_MODE=skip`, production default): buffer the event under the session lock (registering an `asyncio.Event` for the smallest missing seq), then **wait on that Event up to `gap_timeout_ms` with NO locks held**. When the missing seq arrives, the filler processes buffered events in order and sets the Event; the waiter returns its cached decision. On timeout, the waiter re-acquires the session lock, marks `(next_seq … seq−1)` skipped, processes buffered events in order, and responds. Late arrivals of skipped seqs → `409 STALE_SEQ`.
- **`GAP_MODE=lenient` is offline-replay only** (never production): no skipping on timeout — buffering persists until the gap fills or the session ends; `STALE_SEQ` only applies when a higher seq has already been processed. It exists solely so the Night_0 replay can reproduce the fixture's recorded 66 s-late seq acceptance.
- **Idempotency:** duplicate `seq` → compare the arriving payload to the stored payload with **type-strict canonical JSON** (sorted keys; JSON types preserved; `1` and `true` are different; `1` and `1.0` are different), **ignoring `received_at`** (a duplicate may carry a different `received_at`). Identical → `200` + cached body, even after a `RULES_UPDATE`. Different → `409 PAYLOAD_MISMATCH`, original state preserved.
- **Stale:** `seq < next_seq` and not cached (i.e. skipped/advanced past) → `409 STALE_SEQ`; never enters history.
- **SESSION_END:** ACK and mark the session closed; any later event for that session → `409 STALE_SEQ`.
- **Compilation failures:** rule compile error on `SESSION_START` → `422` consumed under its `seq` (cached); session runs with `default` only. On `RULES_UPDATE` → `422` consumed; previous ruleset stays.
- **Isolation:** all state keyed by `session_id`; accounts additionally keyed by `account_id`; nothing leaks across sessions.

## 8. Ledger

- `Account`: `balance`, `reserved`, `frozen`, `holds: {ref_seq: Hold(amount, ts, rail, counterparty_id?)}`; `available = balance − reserved`.
- Money-In credits `balance` even if frozen.
- `HOLD` increments `reserved` and records the hold under the event `seq`.
- `APPROVE` debits `balance`; `INTERNAL` transfers also credit `counterparty.account_id` immediately.
- `DECLINE` changes nothing.
- `ANALYST_VERDICT`:
  - `ref_seq` is an open HOLD: `LEGIT` → `reserved -= amount; balance -= amount` (INTERNAL: credit receiver now); `FRAUD` → `reserved -= amount` (funds released). Hold closed either way.
  - If `ref_seq` references a `TRANSFER` (whatever its final decision) and verdict is `FRAUD` → add `counterparty.account_id` to the session's confirmed-fraud set.
  - Unknown/unprocessed `ref_seq` → `400 INVALID_FIELD`.
- `FREEZE` is permanent for the rest of the night.

## 9. Concurrency and locking

- Single process. `MemoryStore` owns one `asyncio.Lock` per `session_id` (sequencing) and one per `(session_id, account_id)` (ledger).
- Lock order is always **session lock → account lock**. No lock may be held across a gap `Event.wait()`.
- Ledger mutations and history appends happen only while holding the appropriate locks.

## 10. Runtime and operations

- No database, no external state, no new dependencies. `requirements*.txt` unchanged.
- Uvicorn runs with `workers=1` (enforced in `app/__main__.py`); the existing container command `python -m app` is used.
- Deploys freeze once the evaluation window opens (2026-12-10 22:00 +06); the existing rollback path is emergency-only.

## 11. Quality gates

- `ruff check .`, `mypy app tests` (strict), `pytest` — zero findings/errors/failures.
- Golden test `tests/integration/test_night0_replay.py` (lenient replay) must match the fixture's recorded bodies byte-for-byte.
- `tests/integration/test_gap_skip.py` must prove the skip semantics, including `409 STALE_SEQ` for late arrivals.
- `tests/integration/test_error_matrix.py` covers every row of §1.
- `tests/integration/test_burst.py`: 30 concurrent `/decide` calls against one account — final balance equals the serial result, no 500s, no deadlock, p95 < 8 s.
