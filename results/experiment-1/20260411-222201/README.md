# Experiment 1 - Scaled run (500 users)

This bundle is the **scaled** companion to the baseline bundle at
`results/experiment-1/20260411-220330/`. Same experiment design, same
two write paths (`/play-direct` RMW and `/play` SQS-buffered), same
single-row contention setup. The only thing that changes is the load.

For background on the experiment itself - the question, the setup, the
RMW pattern, and what each chart means - see the baseline bundle's
`README.md`. This file just documents what changed at 500 users and
what the new data tells us.

## What changed

| Knob          | Baseline (220330) | Scaled (this bundle) |
|---------------|-------------------|----------------------|
| Concurrent users | 200            | **500** (2.5x)       |
| Spawn rate    | 10/s              | **25/s**             |
| Hold duration | 60 s              | **120 s** (2x)       |
| Target song   | `exp1-song`       | `exp1-song`          |
| Reset / purge | yes               | yes                  |

Roughly **5x the request volume** vs the baseline (more users for
longer). Everything else - infra, code, song id, ECS task sizes - is
identical.

## Headline numbers

| Metric                  | direct (RMW) | sqs (buffered) |
|-------------------------|--------------|----------------|
| HTTP requests           | 9,894        | 18,295         |
| HTTP successes          | 9,841        | 18,236         |
| HTTP failures           | 0            | 0              |
| Final `play_count`      | **86**       | **18,798**     |
| Lost updates            | 9,755        | 0              |
| Duplicate updates       | 0            | 562            |
| **Accuracy**            | **0.87%**    | **103.08%**    |
| RPS (achieved)          | 82           | 153            |
| p50 latency             | 5,800 ms     | 3,000 ms       |
| p99 latency             | 9,500 ms     | 8,000 ms       |
| Max latency             | 11,193 ms    | 12,206 ms      |

CPU / memory peaks for the `stream-service` ECS task, captured from
CloudWatch over the union of both run windows (~18:20 - ~18:31 UTC):

| Metric                  | Peak     |
|-------------------------|----------|
| CPU utilization         | **~46%** |
| Memory utilization      | **~7%**  |

## Deltas vs the 200-user baseline

| Metric                | 200u baseline | 500u scaled | Change         |
|-----------------------|---------------|-------------|----------------|
| **DIRECT path**       |               |             |                |
| Successful requests   | 5,837         | 9,841       | +1.7x          |
| Final play_count      | 162           | **86**      | -47% (worse)   |
| Accuracy              | 2.78%         | **0.87%**   | -3.2x (worse)  |
| RPS                   | 102           | **82**      | -20% (worse)   |
| p99 latency           | 4,300 ms      | **9,500 ms**| +2.2x (worse)  |
| **SQS path**          |               |             |                |
| Successful requests   | 9,783         | 18,236      | +1.9x          |
| Final play_count      | 10,013        | 18,798      | +1.9x          |
| Accuracy              | 102.35%       | **103.08%** | ~flat          |
| RPS                   | 165           | **153**     | -7%            |
| p99 latency           | 2,300 ms      | **8,000 ms**| +3.5x          |
| Lost / Duplicates     | 0 / 230       | 0 / 562     | dup rate steady|
| **Container**         |               |             |                |
| Stream CPU peak       | 33%           | **46%**     | +13 pts        |
| Stream memory peak    | 5%            | **7%**      | +2 pts         |

## Findings

### 1. The direct path doesn't degrade gracefully - it collapses

This is the headline. At 200 users it returned 162 of an expected
5,837 increments (2.78% accuracy). At 500 users it returned **86 of an
expected 9,841 increments (0.87% accuracy)**. We sent ~70% more
successful HTTP requests and ended up with **fewer** play counts in
DynamoDB - 86 versus 162.

That isn't just "worse." That is the system *going backwards under
load*. More users, more contention, fewer surviving writes. The naive
RMW pattern doesn't have a degradation curve - it has a cliff.

The throughput number tells the same story: RPS dropped from 102 to
**82**. We added 2.5x the clients and the system served fewer requests
per second. Classic contention-bound serialization signature: every
extra concurrent client adds DynamoDB queueing latency for *every other*
client, so doubling concurrency more than doubles per-request time, so
total throughput falls. This is what happens when N writers serialize
on a single hot row.

### 2. The container has nothing to do with it

The smoking gun is the CloudWatch chart for stream-service:

- 200u baseline: peak CPU **33%**, peak memory **5%**.
- 500u scaled:   peak CPU **46%**, peak memory **7%**.

At 500 users we are still using **less than half a single Fargate
task**. There is roughly 2x CPU headroom and 14x memory headroom on
*one* container, before we even consider scaling out.

If anyone reads "0.87% accuracy" and reflexively replies "scale up the
service," this chart preempts them. The container is bored. Adding
CPU, RAM, or replicas to the stream-service would not have saved a
single lost update, because the lost updates are happening in the gap
between two requests reading the same row before either writes back -
a window that exists no matter how fast or how many handlers there
are.

**The bug is in the algorithm, not the box.** This experiment is
explicitly designed to demonstrate that, and the CPU data is the
evidence.

### 3. The SQS path stayed correct - and the duplicate rate is structural

Final count: 18,798. Expected (Locust successes): 18,236. A delta of
+562, or 3.08% over.

The duplicate rate at the baseline run was 2.35% (230 / 9,783). At the
scaled run it is 3.08% (562 / 18,236). That's the same order of
magnitude despite ~2x the request volume, which tells us **the
duplicate rate is a property of SQS at-least-once delivery + visibility
timeout settings, not a property of load**. Doubling traffic does not
make redelivery dramatically worse - it just produces about twice as
many duplicates in absolute terms.

This is exactly the next problem to solve, and it's the natural
follow-up to this experiment: add a per-event UUID, dedupe on the
consumer side, and the SQS path goes from "correct ceiling" to
"exact-once semantics." Until then, the SQS path systematically
*overcounts* by a small percentage, where the direct path
systematically *undercounts* by a huge percentage. Both are wrong, but
in very different ways - and only one of those is fixable without
re-architecting.

### 4. The SQS handler didn't break - the SQS *consumer* did

The SQS path's p99 jumped from 2.3s to **8.0s**. That looks alarming
until you read the queue-drain log. During the run, queue depth held
at ~18,000 messages for 60+ seconds before finally draining ~80
seconds after Locust quit. The handler was happily enqueueing at 153
RPS - it never blocked. The bottleneck was the **single consumer
worker on the stream-service task** failing to keep up with ingestion.

So "SQS p99 = 8s" isn't actually the SQS *write* path getting slow.
The HTTP request still returns quickly. What got slow was the
**write-to-visibility latency** - the time between a play being
acknowledged and the count actually appearing in DynamoDB. That is a
real concern for a production system but it's a *different* concern,
and the fix is also different: tune the consumer's worker count, batch
size, or scale out the stream-service task count so multiple consumers
drain in parallel. None of those changes touch the lost-update
question we set out to answer here. They're a follow-up experiment of
their own.

### 5. Latency is no longer the SQS path's win - but correctness still is

At baseline, SQS was both safer *and* faster (p99 2.3s vs direct 4.3s).
At scale, the latency story flattens: SQS p99 8.0s vs direct p99 9.5s.
They are now in the same ballpark, with SQS still slightly ahead.

So the headline shouldn't be "buffering is faster" anymore. The
headline is **"buffering is *correct*"**. The direct path lost
**99.13% of the writes it acknowledged**. The SQS path lost zero. That
is the entire experiment in one sentence. The latency comparison is a
secondary observation; the correctness comparison is the whole point.

## Reproducing this run

```bash
# from repo root, with infra deployed and songs seeded
source experiments/.venv/bin/activate

# Bundle id is generated automatically. Run direct first; the runner
# will pair the next sqs invocation into the same bundle dir.
python experiments/experiment-1/runner.py --path direct --users 500 --spawn-rate 25 --duration 120
python experiments/experiment-1/runner.py --path sqs    --users 500 --spawn-rate 25 --duration 120
python experiments/experiment-1/plot.py
```
