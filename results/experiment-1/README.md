# Experiment 1: Play Count Accuracy Under Concurrent Writes

## Question

When many clients concurrently report plays for the same song, does the
play count we store in DynamoDB actually reflect what happened? And what
does it cost (in latency) to get that right?

## Setup

Two write paths against the same song row:

| Path                | Endpoint            | Pattern                                              |
|---------------------|---------------------|------------------------------------------------------|
| **direct (RMW)**    | `POST /play-direct` | Handler does `GetItem` -> increment in Go -> `PutItem`. No conditional. |
| **sqs (buffered)**  | `POST /play`        | Handler enqueues an event to SQS and returns. A consumer worker drains the queue and applies an atomic DynamoDB `ADD`. |

**RMW** = **Read-Modify-Write**: the classic non-atomic update pattern
where the application reads the current value, computes a new value
locally, and writes it back. It works fine in isolation and breaks the
moment two clients do it concurrently against the same row, because
both reads see the same "before" value, both writes carry the same
"after" value, and the second write silently overwrites the first
instead of building on it. That is the failure mode this experiment is
designed to catch.

Same load profile for both runs:

- **200 concurrent users**, ramped at 10/s
- **60 second** test window
- **`wait_time = constant(0)`** in Locust (no think time, max pressure)
- All requests targeted at a single `song_id` (`exp1-song`) so every
  write contends on the same DynamoDB partition row
- DynamoDB row reset to `play_count = 0` before each run, SQS queue
  purged before each run

Infra: ECS Fargate, single task per service, ALB in front.

Tooling: `experiments/experiment-1/runner.py` orchestrates reset ->
locust -> queue drain -> read final count -> write `summary.json`.
`experiments/experiment-1/plot.py` generates the comparison charts.

## Headline numbers

Both runs at 200 users / 10 spawn / 60s, recorded on 2026-04-11.

| Metric                  | direct (RMW) | sqs (buffered) |
|-------------------------|--------------|----------------|
| HTTP requests           | 5,848        | 9,813          |
| HTTP successes          | 5,837        | 9,783          |
| HTTP failures           | 0            | 0              |
| Final `play_count`      | **162**      | **10,013**     |
| Lost updates            | 5,675        | 0              |
| **Accuracy**            | **2.78%**    | **102.35%**    |
| RPS (achieved)          | 102          | 165            |
| p50 latency             | 1,700 ms     | 990 ms         |
| p99 latency             | 4,300 ms     | 2,300 ms       |
| Max latency             | 6,703 ms     | 3,003 ms       |
| Stream task CPU peak    | n/a          | **33.2%**      |
| Stream task memory peak | n/a          | **4.7%**       |

CPU/memory peaks are from CloudWatch on the `stream-service` ECS task,
covering the union of both run windows.

Charts:

- `exp1_expected_vs_actual.png` - the headline result
- `exp1_accuracy.png` - same story normalised to %
- `exp1_p99_latency.png` - the latency cost the SQS path pays (turns out it doesn't)
- `exp1_failure_rate.png` - sanity check (zero failures on both paths)

Raw per-run data lives in `direct/<run-id>/` and `sqs/<run-id>/`
(`summary.json` plus the original Locust CSVs).

## Findings

### 1. The naive direct path (RMW) lost ~97% of writes

Out of 5,837 successful HTTP responses, only 162 increments survived.
Every other request was a lost update: two handlers read the same value,
both incremented it locally, both wrote back, and the second `PutItem`
silently overwrote the first. This is the textbook RMW race, and it
manifests at every level of concurrency above 1.

The HTTP failure rate was zero. From the client's perspective every
write succeeded. The data is wrong anyway. **This is the worst kind of
bug**: a system that confidently reports success while losing data.

### 2. The race is a property of the pattern, not the load

The stream-service ECS task peaked at **33% CPU and 5% memory**. There
was 3x of CPU headroom and 20x of memory headroom. The container was
not the bottleneck. Doubling the task size or adding tasks would not
have prevented a single lost update, because the collisions are between
two requests that both read the same row before either writes back -
that happens regardless of how much CPU you throw at the handler. The
RMW window is open whenever two requests overlap, period.

### 3. The "safe" path is also the *faster* path

The intuitive expectation was that SQS buffering would trade latency
for safety. It did not:

- **p99: 2,300 ms vs 4,300 ms** - SQS path is ~1.9x faster at the tail.
- **RPS: 165 vs 102** - SQS path served ~62% more requests in the same window.

The reason is that the direct path's latency is dominated by DynamoDB
serialising conflicting writes on a single hot row. Every concurrent
RMW cycle has to wait its turn. The SQS handler returns the moment the
message is enqueued and never blocks on DynamoDB at all - the consumer
applies the `ADD` async and never contends with itself the way 200
parallel handlers do.

So the direct path is *both* less correct *and* slower under contention.
There is no tradeoff to discuss.

### 4. The SQS path overshot expected by ~2.4%

Final count: 10,013. Expected (Locust successful requests): 9,783. A
delta of +230, or 2.35% over.

This is **SQS at-least-once delivery**. When the consumer takes too long
to delete a message (or crashes mid-processing), the visibility timeout
expires and the message reappears in the queue, gets picked up again,
and applied again. The consumer happily runs the atomic `ADD` a second
time.

So we traded *lost updates* (97% data loss, silent) for *duplicate
updates* (2.4% over-count, also silent). The SQS pattern fixes the
correctness ceiling - we no longer lose data - but we have not yet
reached exact-once semantics.

The fix is idempotency: include a per-event UUID in each SQS message,
record processed UUIDs in DynamoDB (or keep an attribute on the song
row), and skip duplicates on the consumer side. That is the natural
follow-up to this experiment.

### 5. The SQS consumer is the new bottleneck

Per the runner output, queue depth during drain oscillated between
~1,300 and ~10,000 messages and took ~45 seconds to clear after Locust
finished. The handler accepts requests faster than the consumer can
drain them. That is fine for correctness (the queue is durable, things
catch up) but it tells us where the next tuning knob is: consumer
worker count, batch size, or scaling out the stream-service task count
so multiple consumers run in parallel.

## Reproducing

```bash
# from repo root, with infra deployed and songs seeded
source experiments/.venv/bin/activate

python experiments/experiment-1/runner.py --path direct --users 200 --spawn-rate 10 --duration 60
python experiments/experiment-1/runner.py --path sqs    --users 200 --spawn-rate 10 --duration 60
python experiments/experiment-1/plot.py
```

Each runner invocation writes a fresh timestamped folder under
`results/experiment-1/<path>/`. `plot.py` picks up the latest run for
each path by default; pass `--direct-run` / `--sqs-run` to pin specific
runs.
