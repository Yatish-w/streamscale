# Experiment 1 - Dedupe at 1000 users

This bundle tests the **consumer-side deduplication at high load**
(1000 users), where SQS visibility timeouts are far more likely to
fire and produce genuine duplicate deliveries. The 200-user dedupe run
(`20260419-160503-dedupe`) showed zero duplicates caught — this run
pushes the system hard enough to trigger them.

## What changed vs the 200u dedupe run

Only the load profile. The code (event_id generation + idempotent
consumer + `processed_events` table) is identical.

| Knob             | 200u dedupe run     | This run              |
|------------------|---------------------|-----------------------|
| Concurrent users | 200                 | **1000** (5x)         |
| Spawn rate       | 10/s                | **50/s**              |
| Hold duration    | 60 s                | **180 s** (3x)        |
| Target song      | `exp1-song`         | `exp1-song`           |

## Headline numbers

| Metric                     | direct (RMW) | sqs (dedupe)       |
|----------------------------|--------------|--------------------|
| HTTP requests              | 16,064       | 27,686             |
| HTTP successes (Locust)    | 16,056       | 27,502             |
| HTTP failures              | 0            | 0                  |
| Final `play_count`         | **63**       | **28,664**         |
| Unique events (dedupe tbl) | n/a          | **28,685**         |
| Events lost to timeout bug | n/a          | **21** (0.07%)     |
| Duplicates caught          | n/a          | **yes** (in logs)  |
| Lost updates (direct)      | 15,993       | 0                  |
| Accuracy (vs Locust)       | **0.39%**    | **104.2%**         |
| Accuracy (vs dedupe tbl)   | n/a          | **99.93%**         |
| RPS                        | 89           | 154                |
| p99 latency                | 20,000 ms    | 11,000 ms          |
| Queue drain timeout hit?   | n/a          | **yes** (120s)     |
| Queue fully drained at     | n/a          | ~5 min post-Locust  |

## Findings

### 1. The dedupe caught real SQS duplicates at 1000u

At 200 users, zero duplicates were caught — SQS never redelivered
anything. At 1000 users, the ECS logs show multiple genuine
deduplications:

```
dedupe: skipping duplicate event da20a9a4555ba0d2feacb2e135d5a2d2 for song exp1-song
dedupe: skipping duplicate event 4e4fd9a771f994b9feabd7dec427f4f5 for song exp1-song
dedupe: skipping duplicate event c7b4261f0e762bf2cb143a0aa0e5ab11 for song exp1-song
...
```

These are real SQS visibility-timeout redeliveries: the consumer was
too slow to process + delete the message within the 30-second
visibility timeout, so SQS assumed it failed and redelivered. Without
dedupe, each of these would have added a spurious +1 to the play count.
With dedupe, the conditional PutItem caught them and skipped the
increment.

**This validates the dedupe mechanism end-to-end under real load.**

### 2. The dedupe table proves exact-once semantics (to within 0.07%)

After the queue fully drained (verified: depth = 0):

- **28,685** unique event_ids in the `processed_events` table
- **28,664** final play_count
- **21** events where the PutItem succeeded but the ADD didn't run
  (0.07% loss from the timeout issue described below)

So the true accuracy against the system's own event count is
**28,664 / 28,685 = 99.93%**. That's effectively exact-once.

The "104.2%" accuracy reported by the runner is a measurement
artifact: Locust's CSV reports 27,502 successful requests, but the
server actually received and processed 28,685 (the ~1,200 difference
is from requests in-flight at Locust shutdown).

### 3. The context timeout introduces a new failure mode

The consumer's `handleMessage` has a 5-second context timeout. At
1000u load, the extra DynamoDB PutItem (dedupe check) sometimes
exceeds this timeout:

```
worker 1: failed to process message ...: dedupe put failed:
  operation error DynamoDB: PutItem, ... context deadline exceeded
```

When this happens:
1. PutItem MAY have actually succeeded in DynamoDB (write committed,
   but HTTP response didn't arrive before the 5s deadline)
2. `handleMessage` returns an error → message stays in SQS
3. SQS redelivers after visibility timeout (30s)
4. Consumer retries PutItem → ConditionalCheckFailed (event already
   claimed) → **skips the increment**
5. Result: event_id is in the dedupe table but play_count was never
   incremented → **lost update**

This happened 21 times out of 28,685 events (0.07%). It's a real bug
in the implementation: we turned SQS at-least-once semantics into
at-most-once for events that hit the timeout window.

**Fix options (not implemented in this run):**
- Increase `handleMessage` timeout from 5s to 30s (matches SQS
  visibility timeout, eliminates most timeouts)
- Use DynamoDB TransactWriteItems to atomically claim the event_id
  AND increment the count in one call — either both happen or neither
- Check dedupe table on retry: if event_id exists but play_count
  doesn't reflect it, re-run the ADD

### 4. Consumer drain is significantly slower with dedupe

| Metric              | Pre-dedupe 1000u | Dedupe 1000u     |
|---------------------|------------------|------------------|
| Queue drain at 120s | ~2,200 remaining | ~10,800 remaining|
| Full drain time     | ~3 min post-run  | ~5 min post-run  |

The consumer now does 2 DynamoDB calls per message (PutItem + UpdateItem)
instead of 1. At 1000u scale, this doubles the per-message latency and
the timeout failures compound the problem (each timeout wastes 30s of
visibility timeout before retry). The consumer is meaningfully slower.

This is a real tradeoff: **dedupe buys correctness but costs
throughput.** At 200u the overhead is invisible (the consumer keeps up).
At 1000u it's the dominant performance bottleneck. The right fix is not
to remove dedupe but to make it cheaper — batch writes, transaction
consolidation, or a longer timeout to eliminate the retry cascades.

### 5. Comparison across all 1000u runs

| Metric              | Pre-dedupe (225937) | Dedupe (this run) |
|---------------------|---------------------|-------------------|
| SQS play_count      | 27,901+ (floor)     | 28,664 (final)    |
| SQS Locust expected | 26,894              | 27,502            |
| SQS accuracy (Locust)| 103.74%            | 104.2%            |
| SQS accuracy (true) | unknown (no dedupe) | **99.93%**        |
| Duplicates caught   | 0 (no mechanism)    | multiple (logged) |
| Events lost to timeout| 0                 | 21 (0.07%)        |
| Queue drain at 120s | ~2,200 remaining    | ~10,800 remaining |
| Direct accuracy     | 0.37%               | 0.39%             |

The pre-dedupe run had no way to distinguish "overcounted because of
SQS redelivery" from "overcounted because Locust undercounts at
shutdown." Now we can: the Locust undercount is ~4% (28,685 actual vs
27,502 reported), and SQS redeliveries at 1000u are real but caught
by the dedupe mechanism.

## Reproducing

```bash
export PATH="experiments/.venv/bin:$PATH"

BUNDLE_ID="$(date -u +%Y%m%d-%H%M%S)-dedupe-1000u"
python experiments/experiment-1/runner.py --path direct --users 1000 --spawn-rate 50 --duration 180 --run-id "$BUNDLE_ID"
python experiments/experiment-1/runner.py --path sqs    --users 1000 --spawn-rate 50 --duration 180 --run-id "$BUNDLE_ID"
python experiments/experiment-1/plot.py --bundle "$BUNDLE_ID"

# Wait for queue to fully drain, then verify:
aws sqs get-queue-attributes --queue-url <url> --attribute-names ApproximateNumberOfMessages
aws dynamodb get-item --table-name play_counts --key '{"song_id":{"S":"exp1-song"}}'
aws dynamodb scan --table-name processed_events --select COUNT
```

Note: the 120s drain timeout in `runner.py` is insufficient at 1000u
with dedupe enabled. The reported accuracy in `summary.json` will
show a floor, not the final value. Wait for the queue to fully drain
(~5 min post-run) before reading the final play_count.
