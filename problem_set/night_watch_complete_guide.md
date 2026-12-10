# Night Watch — Complete Problem, Rule Language & Night 0 Reference

> **Event:** RUET CSE Fest 2K27 — Byte City AI Hackathon (Mission 01: Online Preliminary)  
> **Task:** Build a real-time, stateful fraud-detection rule engine (`GET /health` & `POST /decide`) that parses natural-English fraud rules, handles out-of-order/duplicate/concurrent events, maintains bank account ledgers, and returns exact JSON decisions.

---

## 1. Big Picture: Non-Technical vs. Technical Overview

| Aspect | Non-Technical (Plain English) | Technical (Engineering Spec) |
| :--- | :--- | :--- |
| **Role** | You are the night-shift security guard for **Byte City Bank** during a massive transaction rush (salaries, weddings, remittances) while fraudsters try to drain accounts. | Build a stateful, low-latency HTTPS service exposing `GET /health` and `POST /decide` that processes isolated per-night sessions (`session_id`). |
| **Changing Rules** | Risk officers watch fraudsters adapt and rewrite rules out loud in plain English in the middle of the night. | Parse spoken-English rulesets arriving in `SESSION_START` and `RULES_UPDATE` into executable AST conditions mapped to the Keyword Table (`Rule Language §1–2`). |
| **Money & Rush Hour** | Thousands of customers transact at once. Letting one extra withdrawal slip past a low balance loses real money. | Serialize/lock per-account ledger mutations (`balance`, reserved `HOLD`s, `FREEZE` flags) across concurrent sessions and bursts (~30 requests). |
| **Messy Network** | Congested mobile networks cause messages to arrive late, out of order, twice, or never at all. | Order events by `seq` (strictly increasing with `ts`), buffer out-of-order (`ooo`) waves up to `gap_timeout_ms` (`1500 ms`), enforce idempotency on duplicate `seq`, and reject stale/mismatched events (`409`). |
| **Consequences** | If you miss an attack, the same fraudster strikes again later that night. Blocking honest customers also penalizes your score. | Maximize protected funds (`Saved = Fraud Stopped - 1.5 × Legit Stopped`) by adhering strictly to the live ruleset (`12` marks for Consequences + tie-breaker). |

---

## 2. API Contract & HTTP Behavior (`Problem Statement §5, §8.4, §12`)

### Endpoints
1. **`GET /health`**
   * **Response:** HTTP `200` with `{"status": "ok"}`.
   * **Readiness:** Grader waits up to **90 seconds** before the first night (accommodates cold starts).
2. **`POST /decide`**
   * **Request:** One JSON event object (`Content-Type: application/json`).
   * **Timeout:** Must respond within **8 seconds** per request (including time spent waiting for out-of-order gaps).
   * **Uptime:** Service must remain online across the entire 48-hour evaluation window (`10 Dec 10:00 PM – 12 Dec 10:00 PM` UTC+06:00).

### HTTP Status Codes & Error Responses
Every error response returns `{"error": "<CODE>"}`:

| HTTP Status | Error Code | When to Return | State Impact |
| :--- | :--- | :--- | :--- |
| **200** | *(Valid Response JSON)* | Valid event processed normally. | Stored under `seq`; mutates ledger/history. |
| **400** | `MALFORMED_JSON` | Body is not valid JSON or not a JSON object. | No state change; does not consume `seq`. |
| **400** | `MISSING_FIELD` | Required field is absent or `null` (except optional `memo`). | No state change; does not consume `seq`. |
| **400** | `INVALID_FIELD` | Wrong JSON type or invalid value (e.g., `amount <= 0`, non-integer amount, bad timestamp, unknown `rail`). | No state change; does not consume `seq`. |
| **400** | `UNKNOWN_TYPE` | `type` is not one of the 15 valid event types. | No state change; does not consume `seq`. |
| **400** | `UNKNOWN_SESSION` | `session_id` has not received a `SESSION_START` yet. | No state change; does not consume `seq`. |
| **400** | `UNKNOWN_ACCOUNT` | `account_id` (or `counterparty.account_id` on `INTERNAL` transfer) is not in `config.accounts`. | No state change; does not consume `seq`. |
| **409** | `PAYLOAD_MISMATCH` | Duplicate `seq` arrives with a *different* payload than the first delivery. | Returns `409`; original state preserved. |
| **409** | `STALE_SEQ` | Event arrives after the session has already timed out (`gap_timeout_ms`) and moved past that `seq`. | Rejected; never enters history. |
| **422** | `COMPILATION_FAILED` | Failed to compile English rules in `SESSION_START` or `RULES_UPDATE`. | **Consumes `seq`!** On `SESSION_START`, night runs with default rule only; on `RULES_UPDATE`, previous ruleset stays active. |

---

## 3. Event Schemas & Types (`Problem Statement §7`)

### Envelope (Present on Every Event)
* `session_id` (`string`): Isolated micro-night identifier.
* `seq` (`integer`): Sequence number `1 ... N` (`1` is always `SESSION_START`, `N` is always `SESSION_END`).
* `type` (`string`): Event type.
* `ts` (`timestamp`, `YYYY-MM-DDTHH:MM:SS+06:00`): Event occurrence time in Dhaka time (strictly increasing with `seq`).
* `received_at` (`timestamp`): Server arrival time (never used by rules or pipeline).

### All 15 Event Types

| Category | `type` | Required Fields (Beyond Envelope) |
| :--- | :--- | :--- |
| **Control** | `SESSION_START` | `config` (`night_start`, `night_end`, `hold_capacity_per_hour`, `gap_timeout_ms`, `accounts[]`, `rules`) |
| **Control** | `RULES_UPDATE` | `rules` (`version`, `default`, `rules[]`) |
| **Control** | `SESSION_END` | *(None)* |
| **Money-In** | `SALARY_CREDIT` | `customer`, `account_id`, `amount`, `source` |
| **Money-In** | `REMITTANCE_IN` | `customer`, `account_id`, `amount`, `source_country` |
| **Money-Out** | `TRANSFER` | `customer`, `account_id`, `amount`, `rail` (`NPSB`/`BEFTN`/`RTGS`/`INTERNAL`), `device_id`, `geo`, `counterparty`, `memo` *(optional)* |
| **Money-Out** | `MFS_CASHOUT` | `customer`, `account_id`, `amount`, `agent_id`, `geo`, `memo` *(optional)* |
| **Money-Out** | `CARD_TXN` | `customer`, `account_id`, `amount`, `card_id`, `merchant`, `entry_mode` (`ONLINE`/`POS`) |
| **Money-Out** | `BILL_PAY` | `customer`, `account_id`, `amount`, `biller_category` |
| **Security / State** | `LOGIN` | `customer`, `device_id`, `geo`, `success` (`boolean`) |
| **Security / State** | `SIM_SWAP` | `customer` |
| **Security / State** | `DEVICE_CHANGE` | `customer`, `old_device_id`, `new_device_id` |
| **Security / State** | `PASSWORD_RESET` | `customer`, `device_id`, `method` |
| **Security / State** | `BENEFICIARY_ADD` | `customer`, `beneficiary` (`account_id`, `bank`, `name`) |
| **Review** | `ANALYST_VERDICT` | `ref_seq`, `verdict` (`FRAUD`/`LEGIT`) |

---

## 4. Bank Mechanics & Decision Pipeline (`Problem Statement §10`)

### Non-Money Events
All non-money events (`SESSION_START`, `RULES_UPDATE`, `SESSION_END`, `LOGIN`, `SIM_SWAP`, `DEVICE_CHANGE`, `PASSWORD_RESET`, `BENEFICIARY_ADD`, `ANALYST_VERDICT`) return:
```json
{
  "decision": "ACK",
  "reason_codes": ["NONE"],
  "matched_rules": [],
  "actions": []
}
```
*(Note: `ANALYST_VERDICT` also updates open `HOLD` balances and `counterparty.confirmed_fraud` state before returning `ACK`.)*

### 7-Step Money Event Pipeline
1. **Money Coming In (`SALARY_CREDIT`, `REMITTANCE_IN`):**
   * Credit `amount` to `account_id` immediately (even if frozen).
   * Return `APPROVE`, `reason_codes: ["NONE"]`, `matched_rules: []`, `actions: []`, `balance_after`. Stop pipeline.
2. **Frozen Account Check:**
   * If `account_id` is frozen, return `DECLINE`, `reason_codes: ["ACCOUNT_FROZEN"]`, `matched_rules: []`, `actions: []`, `balance_after`. Stop pipeline.
3. **Insufficient Funds Check:**
   * If `available_balance < amount`, return `DECLINE`, `reason_codes: ["INSUFFICIENT_FUNDS"]`, `matched_rules: []`, `actions: []`, `balance_after`. Stop pipeline.
4. **Rule Engine Evaluation:**
   * Sort `enabled: true` rules by `priority` ascending (ties broken by `id` ascending ASCII/code-point order).
   * Evaluate each rule's `when` condition:
     * If true: append `rule.id` to `matched_rules`, record its decision/reason/freeze, and if `stop: true`, halt checking further rules.
     * Note on precedence if multiple rules match without stopping: follow rule evaluation order / ruleset outcome semantics; if no rule matches, use `ruleset.default` (`decision`, `reason`).
5. **Analyst Hold Capacity Check:**
   * If decision is `HOLD`, check how many final `HOLD`s have already occurred in the current Dhaka clock hour (`txn.hour`).
   * If count $\ge$ `hold_capacity_per_hour`: change `decision` to `APPROVE` and `reason_codes` to `["HOLD_CAPACITY_EXCEEDED"]` (keep `matched_rules` unchanged). Capacity never regenerates when verdicts arrive.
6. **Freeze Action:**
   * If final decision is `DECLINE` and **any** matched `DECLINE` rule had `freeze: true`: set `actions: [{"type": "FREEZE", "account_id": "<account_id>"}]` and freeze the account permanently for the rest of the night. Otherwise `actions: []`.
7. **Apply Ledger Effect & Store Response:**
   * `APPROVE`: Deduct `amount` from `account_id` (if `INTERNAL` transfer, immediately credit `counterparty.account_id`).
   * `HOLD`: Reserve `amount` (reduces `available_balance`; if `INTERNAL` transfer, receiver is *not* credited unless an analyst later sends `LEGIT`).
   * `DECLINE`: No balance change.
   * Attach `balance_after`, `facts` (all built-in facts and `f.*` features read by *enabled* rules in the live ruleset), and `explanation`, then cache response under `seq`.

### Analyst Verdicts (`ANALYST_VERDICT`)
* References an earlier event via `ref_seq`:
  * **If `ref_seq` is an open `HOLD`:**
    * `LEGIT`: Converts reservation into a final debit (if `INTERNAL` transfer, credits receiver now).
    * `FRAUD`: Releases reserved amount back into sender's `available_balance`.
  * **Payee Fraud Flag:** If `ref_seq` was a `TRANSFER` (regardless of whether it was `APPROVE`, `HOLD`, or `DECLINE`) and `verdict == "FRAUD"`, mark `counterparty.account_id` so `counterparty.confirmed_fraud` becomes `true` for all subsequent transfers to that payee.

---

## 5. Rule Language & Keyword Table (`Rule Language §1–2`)

### Compiled Rule Structure
```json
{
  "id": "R-ATO-02",
  "when": {
    "all": [
      { "fact": "f.mins_since_sim_swap", "op": "lte", "value": 60 },
      { "fact": "counterparty.is_new", "op": "eq", "value": true },
      {
        "any": [
          { "fact": "event.amount", "op": "gte", "value": 50000 },
          { "fact": "f.out_count_10m", "op": "gte", "value": 1 }
        ]
      }
    ]
  },
  "then": {
    "decision": "DECLINE",
    "reason": "ACCOUNT_TAKEOVER",
    "freeze": true
  },
  "stop": true
}
```

### Operators & Type Strictness
* **Operators:** `eq`, `neq`, `gt`, `gte`, `lt`, `lte`, `in`, `not_in`, `contains_any` (Unicode NFC + lowercase substring), `is_missing`.
* **Missing & Type Mismatch Rule:** For every operator *except* `is_missing`, if the fact is missing, `null`, or has a mismatched JSON type (e.g., comparing boolean `true` with integer `1`), the leaf evaluates to **`false`** (including `neq` and `not_in`). Wrapping `{"not": ...}` flips `false` to `true`.

### Desk Speaking Conventions (`Rule Language §1.7`)
* **Boundaries:** `gte` $\rightarrow$ `"X or more"`, `"at least X"`; `lte` $\rightarrow$ `"X or less"`, `"no more than X"`; `gt` $\rightarrow$ `"more than X"`; `lt` $\rightarrow$ `"less than X"`.
* **Outcomes:**
  * Decision: `"approve it"`, `"hold it (for the analysts)"`, `"decline it"`.
  * Reason: `"as an account takeover"` (`ACCOUNT_TAKEOVER`), `"as mule activity"` (`MULE_ACTIVITY`), `"as a social engineering scam"` (`SOCIAL_ENGINEERING_SCAM`), `"as card testing"` (`CARD_TESTING`), `"as a dormant reactivation"` (`DORMANT_REACTIVATION`), `"with no fraud reason"` (`NONE`).
  * Freeze: `"and freeze the account"` (`freeze: true`).
  * Stop: `"and don't check any further rules"` (`stop: true`) vs. `"and keep checking the rest"` (`stop: false`).

### Built-In Facts (`Rule Language §1.5, §2`)
| Keyword | Scope | Definition |
| :--- | :--- | :--- |
| `account.balance` | Money-out | Available balance of `account_id` *just before* this event. |
| `txn.hour` | Money-out | Dhaka clock hour (`0–23`) at event `ts`. |
| `txn.geo_is_home` | Money-out with `geo` | `event.geo == event.customer.home_geo` (`boolean`). |
| `txn.amount_pct_of_monthly_avg` | Money-out | $\lfloor \text{amount} \times 100 / \max(1, \text{avg\_monthly\_out}) \rfloor$. |
| `counterparty.is_new` | `TRANSFER` only | `event.counterparty.first_seen == null` (`boolean`). |
| `counterparty.first_seen_days` | `TRANSFER` only | Calendar days in Dhaka since `first_seen` (missing if `first_seen` is `null`). |
| `counterparty.confirmed_fraud` | `TRANSFER` only | `true` if an analyst gave `FRAUD` on an earlier `TRANSFER` to this `counterparty.account_id`. |
| `counterparty.mins_since_beneficiary_add` | `TRANSFER` only | Whole minutes (rounded down) since customer last added `counterparty.account_id` via `BENEFICIARY_ADD` (missing if never). |

### Time-Windowed Features (`f.*`) (`Rule Language §1.6, §2`)
* Computed over valid, non-duplicate events already processed in `seq` order whose `ts` lies in $[t - W, t]$.
* **"Minutes since" features** (whole minutes rounded down; missing if none):
  * `f.mins_since_device_change` (`DEVICE_CHANGE` by `customer.id`)
  * `f.mins_since_fail` (`LOGIN` with `success == false` by `customer.id`)
  * `f.mins_since_login` (`LOGIN` with `success == true` by `customer.id`)
  * `f.mins_since_out` (`TRANSFER`, `MFS_CASHOUT`, `CARD_TXN`, `BILL_PAY` by `account_id`)
  * `f.mins_since_reset` (`PASSWORD_RESET` by `customer.id`)
  * `f.mins_since_sim_swap` (`SIM_SWAP` by `customer.id`)
* **Latest value features** (missing if none):
  * `f.last_memo` (latest `TRANSFER` `memo` by `account_id`)
  * `f.last_out_memo` (latest `TRANSFER` or `MFS_CASHOUT` `memo` by `account_id`)
  * `f.last_reset_method` (latest `PASSWORD_RESET` `method` by `customer.id`)
  * `f.new_device` (latest `DEVICE_CHANGE` `new_device_id` by `customer.id`)
* **Windowed counts, sums, maxes, and distinct counts** (default `0` for counts/sums, `missing` for maxes):
  * **Counts (exclude current):** `f.bills_20m`, `f.card_30m`, `f.card_cnt_5m`, `f.card_count_10m`, `f.card_txn_15m`, `f.cash_count_60m`, `f.cashouts_10m`, `f.dev_big_60m` (`amount >= 10000`), `f.dev_fail_30m`, `f.failed_25m`, `f.failed_logins_{N}m` ($N \in \{20, 30, 45, 60\}$), `f.out_cnt_60m`, `f.out_count_{N}m` ($N \in \{10, 15, 20, 25, 30\}$), `f.small_card_10m` (`amount <= 100`).
  * **Sums & Maxes (exclude current unless `_inc` or `card_max_120m`):** `f.cust_amt_60m`, `f.out_new_sum_90m`, `f.out_sum_{N}m` ($N \in \{15, 30, 60, 90\}$), `f.out_sum_30m_inc` *(includes current)*, `f.card_max_30m`, `f.card_max_120m` *(includes current)*, `f.cash_max_45m`, `f.tr_max_60m`.
  * **Distinct Counts:** `f.agents_90m` *(includes current)*, `f.cp_senders_30m` *(includes current)*, `f.dev_people_60m` *(excludes current)*, `f.devices_60m` *(excludes current)*, `f.payers_60m` *(excludes current)*, `f.senders_15m` *(includes current)*, `f.senders_to_cp_60m` *(includes current)*.

---

## 6. Step-by-Step Walkthrough of `Night_Watch_Night_0.json` (`P-03`)

* **Session:** `S-014` | **Customer:** `C-113` (Salaried, home: `Rajshahi`, opening balance on `A-113`: `80,000` Taka)
* **Out-of-order Wave:** Deliveries arrive in sequence order `1, 2, 4, 3, 5, 6, 7`.

| Delivery Order | `seq` | `ts` (Dhaka) | Event Type | What Happens (Non-Technical & Technical) | Expected Response |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **1** | `1` | `22:30:00` | `SESSION_START` | Initializes `A-113` with `৳80,000`, `hold_capacity_per_hour: 5`, `gap_timeout_ms: 1500`, and ruleset `R-1` containing `R-ATO-02` (Decline + Freeze if SIM swap $\le 60\text{m}$, new payee, and either `amount >= 50000` or `f.out_count_10m >= 1`). | `200` `ACK` |
| **2** | `2` | `22:40:00` | `LOGIN` | Customer `C-113` fails to log in (`success: false`) from `Dhaka` on device `D-ff02`. Recorded in history. | `200` `ACK` |
| **3** | `4` | `23:05:00` | `SIM_SWAP` | **Arrives early (`wave: "ooo"`).** Service buffers `seq 4` because `seq 3` has not arrived yet. | *(Buffered until `seq 3` arrives)* $\rightarrow$ `200` `ACK` |
| **4** | `3` | `23:03:00` | `LOGIN` | **Arrives late (`wave: "ooo"`).** Second failed login (`success: false`). Now `seq 3` is processed first, immediately followed by buffered `seq 4` (`SIM_SWAP`). | `200` `ACK` |
| **5** | `5` | `23:10:00` | `RULES_UPDATE` | Replaces `R-1` with `R-2`: keeps `R-ATO-02` (reworded) and adds `R-ATO-03` (`priority: 20`: if `f.failed_logins_45m >= 2` and `f.mins_since_sim_swap <= 60`, `HOLD` as `ACCOUNT_TAKEOVER`, `stop: false`). | `200` `ACK` |
| **6** | `6` | `23:20:00` | `TRANSFER` | Transfers `৳15,000` (`NPSB`) to new payee `X-771` (`Rakib Traders`).<br>• **Facts evaluated:** `f.mins_since_sim_swap = 15` (`23:20 - 23:05`), `counterparty.is_new = true`, `f.out_count_10m = 0`, `f.failed_logins_45m = 2` (`22:40` and `23:03` are both within 45 mins of `23:20`).<br>• **`R-ATO-02`:** False (`amount` is `15000 < 50000` and `f.out_count_10m` is `0`).<br>• **`R-ATO-03`:** True (`2 >= 2` and `15 <= 60`) $\rightarrow$ `HOLD`.<br>• **Ledger:** `৳15,000` reserved $\rightarrow$ `balance_after: 65000`. | `200` `HOLD` (`ACCOUNT_TAKEOVER`, `matched_rules: ["R-ATO-03"]`, `balance_after: 65000`) |
| **7** | `7` | `23:30:00` | `SESSION_END` | Closes the night session cleanly. | `200` `ACK` |

---

## 7. Scoring Breakdown (`Problem Statement §11`)

| Dimension | Marks | What It Tests |
| :--- | :---: | :--- |
| **Facts & features** | 18 | Exact calculation of `facts` dictionary for enabled rules. |
| **Rule engine** | 14 | Accurate NLP-to-AST rule parsing, operator semantics, and priority evaluation. |
| **Concurrency** | 12 | Thread-safe/atomic balance & hold updates during rush-hour bursts. |
| **Out-of-order handling** | 12 | `seq` reordering, `1500 ms` gap timeout buffering, and `409 STALE_SEQ`. |
| **Consequences (Taka)** | 12 | Ratio $\text{Saved}_{\text{you}} / \text{Saved}_{\text{reference}}$ where $\text{Saved} = \text{Fraud Stopped} - 1.5 \times \text{Legit Stopped}$. |
| **Ledger** | 10 | Opening balances, debits, holds, analyst verdicts, freezes, and internal transfers. |
| **Idempotency** | 9 | Returning exact cached responses for duplicate `seq` (even after `RULES_UPDATE`) and `409 PAYLOAD_MISMATCH`. |
| **Validation** | 7 | Returning exact `400` error codes for malformed/missing/invalid payloads. |
| **Isolation** | 6 | Zero state leakage between concurrent `session_id` nights. |
| **Total** | **100** | *Tie-breakers: (1) Total Taka saved, (2) Explanation video.* |