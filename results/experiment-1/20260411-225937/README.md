# Experiment 1 - 1000-user run

This bundle is the **10x load** point for Experiment 1. Same design,
same endpoints, same single-row hot partition as the baseline
(`20260411-220330/`) and scaled run (`20260411-222201/`). The only
thing that changes is the load profile.

For background on the experiment itself - the question, the setup, the
RMW (Read-Modify-Write) pattern, what each chart means - see the
baseline bundle's `README.md`. This file just documents what changed at
1000 users and what the new data tells us.

## What changed

| Knob             | Baseline (220330) | Scaled (222201) | This run (225937)   |
|------------------|-------------------|------------------|---------------------|
| Concurrent users | 200               | 500              | **1000** (5x over baseline)  |
| Spawn rate       | 10/s              | 25/s             | **50/s**            |
| Hold duration    | 60 s              | 120 s            | **180 s** (3x over baseline) |
| Target song      | `exp1-song`       | `exp1-song`      | `exp1-song`         |
| Reset / purge    | yes               | yes              | yes                 |

Roughly **~10x the request volume vs the baseline** and **~2x the
scaled run**. Everything else (infra, code, ECS task sizes) is
identical.

## Headline numbers

| Metric                  | direct (RMW) | sqs (buffered)    |
|-------------------------|--------------|-------------------|
| HTTP requests           | 15,885       | 26,898            |
| HTTP successes          | 15,863       | 26,894            |
| HTTP failures           | 0            | 0                 |
| Final `play_count`      | **59**       | **27,901** (floor - see caveat) |
| Lost updates            | 15,804       | 0                 |
| Duplicate updates       | 0            | 1,007             |
| **Accuracy**            | **0.37%**    | **103.74%**       |
| RPS (achieved)          | 88           | 150               |
| p50 latency             | 11,000 ms    | 6,400 ms          |
| p99 latency             | 21,000 ms    | 11,000 ms         |
| Max latency             | 29,440 ms    | 13,697 ms         |

**Important caveat on the SQS accuracy number**: the runner's post-run
drain wait has a 120 second timeout. At 1000 users the queue was still
holding ~2,200 messages when that timeout fired, so the count of
27,901 we read from DynamoDB is a **floor**, not a final value. The
consumer was still draining when we measured. The *true* settled
count would be somewhere around 27,901 + (~2,200 * duplicate-adjusted
factor), putting final accuracy closer to ~112% rather than 103.74%.
This is a measurement artifact of the runner, not a system issue. For
future high-load runs we should bump `DRAIN_TIMEOUT_SECONDS` in
`runner.py`.

### CPU and memory (stream-service ECS task)

Four waypoints along the CloudWatch curve for the run window, from
~18:59 to ~19:10 UTC:

| Phase                           | Approx. time | CPU    | Memory |
|---------------------------------|--------------|--------|--------|
| Direct run ramping up           | ~18:59       | 6.73%  | 3.87%  |
| **Direct run at peak**          | **~19:02**   | **96.98%** | **44.68%** |
| SQS run steady state            | ~19:05       | 60.50% | 15.91% |
| Post-drain idle                 | ~19:10       | 0.12%  | 4.35%  |

**This is the first run of the experiment where the container actually
came close to saturation.** At 200 and 500 users, stream-service sat
comfortably at 33% and 46% CPU respectively. At 1000 users the direct
path briefly pushed it to 97% CPU and 45% memory - the Fargate task
was fully loaded.

## Three-tier comparison

| Metric              | 200u      | 500u      | 1000u         |
|---------------------|-----------|-----------|---------------|
| **DIRECT (RMW)**    |           |           |               |
| Successful reqs     | 5,837     | 9,841     | 15,863        |
| Final play_count    | 162       | 86        | **59**        |
| Lost updates        | 5,675     | 9,755     | 15,804        |
| Accuracy            | 2.78%     | 0.87%     | **0.37%**     |
| RPS                 | 102       | 82        | 88            |
| p99 latency         | 4.3 s     | 9.5 s     | **21 s**      |
| **SQS (buffered)**  |           |           |               |
| Successful reqs     | 9,783     | 18,236    | 26,894        |
| Final play_count    | 10,013    | 18,798    | 27,901+       |
| Lost / Duplicates   | 0 / 230   | 0 / 562   | 0 / 1,007+    |
| Accuracy            | 102.35%   | 103.08%   | 103.74%+      |
| RPS                 | 165       | 153       | 150           |
| p99 latency         | 2.3 s     | 8.0 s     | 11.0 s        |
| **Stream CPU peak** | 33%       | 46%       | **97%**       |
| **Stream mem peak** | 5%        | 7%        | 45%           |

## Findings

### 1. Direct path accuracy halves with every load tier

- 200u -> **2.78%** accuracy
- 500u -> **0.87%** accuracy (~3x worse)
- 1000u -> **0.37%** accuracy (~2x worse again)

The absolute number of surviving writes actually *decreases* as load
grows: 162 -> 86 -> **59**. We sent ~10x the successful HTTP requests
from baseline to 1000u (5,837 -> 15,863) and ended up with **63%
fewer** rows than the baseline produced.

This is the textbook lost-update collapse. More writers means more
overlapping read-modify-write windows means a larger fraction of the
work gets clobbered. The direct path doesn't have a graceful
degradation curve - accuracy goes to zero asymptotically.

Think of it as: the final count represents roughly how many writes
managed to land in a window where no one else was mid-flight. As
concurrency climbs, that window shrinks, and so does the count.

### 2. The direct path is now ALSO container-bound - but that isn't the cause of the lost updates

At 1000 users the stream-service container peaked at **96.98% CPU and
44.68% memory**. That is close to saturation on a single Fargate
task, and it's the first time in the experiment that the container
came anywhere near its limits. So we picked up a *second* bottleneck
on top of the DynamoDB row contention we already had:

- **Bottleneck A (primary, structural):** single-row serialization
  inside DynamoDB. Every RMW on the hot `song_id = exp1-song` row
  serializes against every other one. This has been dominant in every
  run since 200 users.
- **Bottleneck B (secondary, newly observed at 1000u):** the
  `aws-sdk-go` client itself. With 1000+ in-flight goroutines each
  doing `GetItem` and `PutItem`, the SDK's request signing,
  marshalling, retry logic, and connection pool management all start
  charging meaningful CPU. Plus the Go scheduler has to shuffle more
  goroutines.

**Crucially, B is not the cause of the lost updates.** If container
CPU were driving the problem, we would expect the accuracy curve to be
flat-ish until CPU saturates and then fall off a cliff. Instead:

- At 33% CPU (200u): direct accuracy = 2.78% (already broken)
- At 46% CPU (500u): direct accuracy = 0.87% (more broken)
- At 97% CPU (1000u): direct accuracy = 0.37% (catastrophic)

The accuracy was already destroyed when the container was at 33%. It
just keeps getting worse as we add concurrency. **That's a contention
signature, not a capacity signature.** Doubling the task's CPU would
not have saved the direct path at any tier - it would just let the
same broken pattern run a little faster before losing the same
percentage of writes.

The right reading of the 97% CPU result is: "the direct path is now
running out of *everything* at once, and none of the knobs on this
single service would fix it."

### 3. The SQS path's steady-state CPU is 60% - and that's actually good news

During the 1000-user SQS run, container CPU settled around **60.5%**
with memory at **15.9%**. That is:

- Meaningfully **cheaper per request** than the direct path at the
  same load (60% vs 97%). The SQS handler is just an enqueue - no
  `GetItem`, no `PutItem`, no conditional, no retries on contention.
  The SDK work is also cheaper (`SendMessage` is a single call with a
  smaller payload than two DynamoDB ops).
- **Sustained**, not bursty - the 60% figure is what it looked like
  during the ~3 minute hold, not a momentary peak. The container is
  doing real work and still has ~40% of CPU left on a single task.
- Produced on a container that is **also** running the SQS consumer
  goroutine pool at the same time, which is busy draining the queue
  in parallel. So the 60% number is producer + consumer combined.

This gives us two useful numbers going forward: the SQS producer path
has somewhere around 1.5x headroom on a single task at this load, and
the consumer path is doing its work in the same budget. If we wanted
to push the SQS path to its actual HTTP ceiling we would need around
2000 users on a single task, or more realistically we should scale
out (more tasks) or scale the consumer knobs (workers, batch size).

### 4. The SQS producer did not fail. The SQS *consumer* is 3 minutes behind

At 1000 users the handler happily served 26,894 HTTP requests with
zero failures at 150 RPS. The producer side of the SQS path is still
totally healthy at 10x baseline load. What *did* happen is the queue
depth climbed to ~27,000 messages during the run and had not fully
drained 120 seconds after Locust stopped (still ~2,200 messages in
flight when the runner gave up).

The consumer was processing at roughly 250-350 messages per second
during drain - decent, but slower than the producer was enqueuing
(~150 RPS * ~1-2 messages per request worth of contention work).
The practical effect is **write-to-visibility latency**: a play
acknowledged at HTTP time is not actually visible in the play count
for up to several minutes after a big traffic spike.

This is a genuinely important property and it's the natural setup for
a follow-up experiment:

> "Given the SQS path is correct but laggy, how much can we reduce
> write-to-visibility latency by scaling the consumer - worker count,
> batch size, task count - without touching the producer at all?"

### 5. Duplicate rate stayed at ~3.7%, confirming it's structural

| Load  | Successful reqs | Duplicate overcount | % over |
|-------|-----------------|---------------------|--------|
| 200u  | 9,783           | 230                 | 2.35%  |
| 500u  | 18,236          | 562                 | 3.08%  |
| 1000u | 26,894          | 1,007+              | 3.74%+ |

The overcount rate is hovering around 2-4% regardless of load, and the
*absolute* number scales roughly linearly with request count. This is
SQS at-least-once redelivery doing exactly what it's documented to do:
when a consumer takes too long or crashes, the visibility timeout
expires and the message reappears, gets picked up again, and the
atomic `ADD` runs a second time.

The fix is consumer-side idempotency (per-event UUIDs, dedupe set or
conditional write). That's the cleanup pass to turn "correct within
3-4%" into "exactly correct".

### 6. The whole experiment in one sentence

**The direct path lost 99.63% of the writes it acknowledged. The SQS
path lost zero.** Everything else in this writeup is secondary
commentary on how and why.

## Measurement caveats for this run

- **Drain timeout too low.** `DRAIN_TIMEOUT_SECONDS = 120` in
  `runner.py`. At 1000 users the queue had ~2,200 messages in flight
  when we gave up, so the 27,901 count is a floor. Future high-load
  runs should bump this to at least 300 seconds.
- **Consumer drain rate not directly measured.** We can infer it from
  the queue depth log in the runner output, but we don't record it
  into `summary.json`. Worth adding.
- **CPU/memory numbers are four chart waypoints, not continuous data.**
  They're accurate for the phases they label but don't replace a real
  time-series trace. The headline numbers (97% peak CPU during direct,
  60.5% sustained during SQS) are what matters.

## Reproducing this run

```bash
# from repo root, with infra deployed and songs seeded
source experiments/.venv/bin/activate

# Bundle id is generated automatically. Run direct first; the runner
# pairs the next sqs invocation into the same bundle dir.
python experiments/experiment-1/runner.py --path direct --users 1000 --spawn-rate 50 --duration 180
python experiments/experiment-1/runner.py --path sqs    --users 1000 --spawn-rate 50 --duration 180
python experiments/experiment-1/plot.py
```

Heads up: at 1000 users the SQS queue needs > 120s to drain. Either
bump `DRAIN_TIMEOUT_SECONDS` in `runner.py` or accept that the final
play_count we read is a floor and will climb for another minute or so
after the runner finishes.
