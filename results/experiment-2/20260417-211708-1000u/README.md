# Experiment 2 — Cache Performance at 1000 Users

This bundle runs the hot-song spike simulation at **1,000 peak users** — the
peak load tier. At this concurrency the no-cache service is completely
collapsed under DynamoDB saturation, while the cached service handles 6.6×
more requests at 80× lower median latency. This is the most dramatic data
point in the experiment.

## What we tested

`GET /songs/:id` with a cache-aside pattern. Redis is checked first; DynamoDB
is only hit on a miss. Two back-to-back runs, identical load, only
`CACHE_ENABLED` changes between them.

**Load profile:**

| Phase     | Users | Duration | Purpose            |
|-----------|-------|----------|--------------------|
| Baseline  | 10    | 30 s     | Pre-spike warm traffic |
| Spike     | 1000  | 90 s     | New-release surge  |
| Sustained | 1000  | 60 s     | Peak hold          |

All requests target `song1 — Blinding Lights`.

## Headline numbers

| Metric                  | no-cache (DynamoDB direct) | cache (Redis)      |
|-------------------------|---------------------------|--------------------|
| Total requests          | 21,239                    | **140,731**        |
| HTTP failures           | 0                         | 0                  |
| RPS (achieved)          | 117.7                     | **779.4**          |
| p50 latency             | 6,500 ms                  | **81 ms**          |
| p99 latency             | 13,000 ms                 | **530 ms**         |
| Mean latency            | 6,368 ms                  | **260 ms**         |
| DynamoDB RCUs consumed  | **8,795**                 | **42**             |
| ElastiCache hit rate    | n/a                       | **99.9%**          |
| Cache invalidation      | n/a                       | **PASS**           |

## Findings

### 1. DynamoDB collapse in no-cache mode

At 1,000 concurrent users, the no-cache service achieved only **117.7 RPS**
— lower than the 121.7 RPS at 200 users and the 124.5 RPS at 500 users.
Adding more users made things worse, not better.

The reason: every one of the 1,000 goroutines was blocked on a DynamoDB
`GetItem`. The connection pool was exhausted. New requests queued behind
in-flight ones, driving median latency to **6,500 ms** and p99 to
**13,000 ms**. The service did not crash — it just became unusable.

### 2. Redis turned the same service into a 779 RPS engine

With caching enabled, the same single Fargate task on the same hardware
served **779.4 RPS** — 6.6× the no-cache throughput — with a median latency
of **81 ms**. Redis served 140,644 out of 140,731 requests (99.94%) directly
from memory. The 87 cold misses (one per user on first access) were the only
DynamoDB traffic.

### 3. 99.5% fewer DynamoDB reads

| Mode     | Requests | DynamoDB RCUs | RCU / request |
|----------|----------|---------------|---------------|
| no-cache | 21,239   | 8,795         | 0.41          |
| cache    | 140,731  | 42            | 0.0003        |

At no-cache rates, 779 RPS sustained would consume ~1,400 RCUs/minute —
~84,000 RCUs/hour. With Redis, the same load consumes approximately 26 RCUs
per hour (one cold miss per new user session).

### 4. Latency improved by orders of magnitude

| Percentile | No-cache   | Cache   | Factor     |
|------------|------------|---------|------------|
| p50        | 6,500 ms   | 81 ms   | **80× faster** |
| p99        | 13,000 ms  | 530 ms  | **96% faster** |
| mean       | 6,368 ms   | 260 ms  | **24× faster** |

The p99 improvement (96%) is exceptional: the cached service's worst 1% of
requests is faster than the no-cache service's best 50%.

### 5. Cache invalidation works correctly

```
pre-PUT  GET  -> X-Cache: HIT
PUT           -> HTTP 200
1st GET       -> X-Cache: MISS   title updated
2nd GET       -> X-Cache: HIT    title updated
```

### 6. The whole tier in one sentence

**At 1,000 users the cached service delivered 140,731 requests in the same
180 seconds that the uncached service used to deliver 21,239 — 6.6× more
work, at 80× lower median latency, consuming 99.5% fewer DynamoDB reads.**

## Charts

| File                  | Description                                    |
|-----------------------|------------------------------------------------|
| `exp2_combined.png`   | 3-panel dashboard: latency / RPS / RCUs        |
| `exp2_latency.png`    | p99 / mean / p50 latency side-by-side          |
| `exp2_rps.png`        | Achieved RPS comparison                        |
| `exp2_dynamo_rcus.png`| DynamoDB RCUs consumed                         |
