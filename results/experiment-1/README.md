# Experiment 1: Play Count Accuracy Under Concurrent Writes

## Question

When hundreds or thousands of clients concurrently report plays for
the same song, does the final play count in DynamoDB match the number
of events we sent? And what does it take to get that answer right?

## Two write paths

| Path | Endpoint | How it works |
|------|----------|-------------|
| **Direct (RMW)** | `POST /play-direct` | Handler reads current count (`GetItem`), increments in Go, writes back (`PutItem`). No conditional. Classic Read-Modify-Write race. |
| **SQS (buffered)** | `POST /play` | Handler enqueues to SQS and returns 202. Background consumer drains the queue and applies DynamoDB atomic `ADD`. |

RMW = **Read-Modify-Write**: the application reads the current value,
modifies it locally, and writes it back. This is safe when there's
exactly one writer. Under concurrency, two writers can read the same
"before" value, both compute the same "after" value, and the second
write silently overwrites the first — a **lost update**.

## Iteration progression

Each iteration built on the findings of the previous one.

| # | Bundle | Users | What was tested | Key finding | What it motivated |
|---|--------|-------|-----------------|-------------|-------------------|
| 1 | `20260411-220330-200u` | 200 / 10s / 60s | Baseline: RMW vs SQS | Direct: **2.78%** accuracy (162/5837). SQS: **102.35%** (0 lost, 230 duplicates). Stream CPU: 33%. | "Is this a capacity problem?" → scale up |
| 2 | `20260411-222201-500u` | 500 / 25s / 120s | Same code, 2.5x load | Direct collapsed to **0.87%** (86/9841), RPS *dropped*. SQS held at **103.08%**. CPU: 46%. | "Is the container the bottleneck?" → push harder |
| 3 | `20260411-225937-1000u` | 1000 / 50s / 180s | 10x baseline load | Direct: **0.37%** (59/15863), p99=21s. SQS: **103.74%**. Direct CPU hit **97%** — container finally saturated, but accuracy was already broken at 33%. | "SQS is always >100% — are those real duplicates?" → add dedupe |
| 4 | `20260419-160503-dedupe` | 200 / 10s / 60s | Consumer-side dedup (event_id + processed_events table) | **Zero duplicates caught** — SQS didn't redeliver at this load. The ~2% overcount was always a Locust shutdown measurement artifact. | "Does dedupe matter under real pressure?" → test at 1000u |
| 5 | `20260419-161812-dedupe-1000u` | 1000 / 50s / 180s | Dedupe under high load | Dedupe **caught real SQS redeliveries** (logged). But 5s handleMessage timeout caused 21/28685 events (0.07%) lost — PutItem succeeds, timeout fires, ADD never runs, redelivery skips as "already processed". | Fix: bump timeout to 15s → re-run |
| 6 | `20260419-170632-dedup+timeout-200u` | 200 / 10s / 60s | Dedupe + 15s timeout fix | dedupe_claimed=9965, **dedupe_lost=0**. Perfect match between dedupe table and play_count. Zero timeout errors. Confirms the fix works at moderate load. | Validate at 1000u |
| 7 | `20260419-171129-dedup+timeout-1000u` | 1000 / 50s / 180s | Dedupe + 15s timeout fix under high load | Zero `dedupe put failed` errors in logs (vs multiple at 5s). After full drain: play_count=23606 vs 23607 dedupe entries → **dedupe_lost=1** (0.004%). Down from 21 (0.07%) pre-fix — 17x improvement. | Experiment 1 complete |

## The timeout issue (discovered in iteration 5)

The consumer's `handleMessage` has a 5-second context timeout. With
dedupe enabled, each message requires 2 DynamoDB calls (PutItem to
dedupe table + UpdateItem to play_counts). At 1000u load, DynamoDB
response times climb and sometimes the PutItem takes longer than 5
seconds:

```
1. PutItem to processed_events → DynamoDB commits it
2. HTTP response arrives AFTER 5s deadline → context canceled → error
3. ADD never runs (function already returned)
4. Message stays in SQS → redelivered after 30s visibility timeout
5. Consumer retries → PutItem → ConditionalCheckFailed → "already processed" → skip
6. Result: event_id claimed but count never incremented → lost update
```

This turned SQS **at-least-once** delivery into **at-most-once** for
events that hit the timeout window. The fix is to bump the timeout
from 5s to 15s (the SQS visibility timeout is 30s, so 15s gives ample
headroom for both DynamoDB calls).

## The direct path story in one table

| Load | Successful requests | Final play_count | Accuracy | RPS | p99 |
|------|---------------------|------------------|----------|-----|-----|
| 200u | 5,837 | 162 | 2.78% | 102 | 4.3s |
| 500u | 9,841 | 86 | 0.87% | 82 | 9.5s |
| 1000u | 15,863 | 59 | 0.37% | 88 | 21s |

More users → fewer surviving writes (162 → 86 → 59). More users →
lower throughput (102 → 82 RPS). The system goes **backwards under
load**. This is the textbook signature of contention-bound
serialization on a single hot row.

## Bundle directory listing

Each bundle contains:
- `direct/summary.json` + Locust CSVs (the RMW control run)
- `sqs/summary.json` + Locust CSVs (the SQS experimental run)
- `exp1_*.png` comparison charts
- `README.md` with detailed findings for that iteration

```
results/experiment-1/
├── README.md                                ← this file
├── 20260411-220330-200u/                    ← baseline
├── 20260411-222201-500u/                    ← scaled
├── 20260411-225937-1000u/                   ← high load
├── 20260419-160503-dedupe/                  ← dedupe at 200u
├── 20260419-161812-dedupe-1000u/            ← dedupe at 1000u (timeout issue)
├── 20260419-170632-dedup+timeout-200u/      ← dedupe + timeout fix at 200u
└── 20260419-171129-dedup+timeout-1000u/     ← dedupe + timeout fix at 1000u (final)
```

## How to run

```bash
export PATH="experiments/.venv/bin:$PATH"

# Pick a bundle id (timestamp + descriptive suffix)
BUNDLE_ID="$(date -u +%Y%m%d-%H%M%S)-my-run"

# Run both paths with the same load profile
python experiments/experiment-1/runner.py --path direct --users 200 --spawn-rate 10 --duration 60 --run-id "$BUNDLE_ID"
python experiments/experiment-1/runner.py --path sqs    --users 200 --spawn-rate 10 --duration 60 --run-id "$BUNDLE_ID"

# Generate comparison charts
python experiments/experiment-1/plot.py --bundle "$BUNDLE_ID"
```

The runner auto-discovers the ALB DNS and SQS queue URL from
`terraform output`. Pass `--base-url` to override.
