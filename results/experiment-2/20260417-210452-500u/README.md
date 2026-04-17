# Experiment 2 — Cache Performance at 500 Users

This bundle runs the hot-song spike simulation at **500 peak users** — the
mid-load tier. At this concurrency DynamoDB becomes a clear bottleneck in
no-cache mode, and Redis delivers its most dramatic relative benefit: nearly
3× the throughput and a 54× improvement in median latency.

## What we tested

`GET /songs/:id` with a cache-aside pattern. Redis is checked first; DynamoDB
is only hit on a miss. Two back-to-back runs, identical load, only
`CACHE_ENABLED` changes between them.

**Load profile:**

| Phase     | Users | Duration | Purpose            |
|-----------|-------|----------|--------------------|
| Baseline  | 10    | 30 s     | Pre-spike warm traffic |
| Spike     | 500   | 90 s     | New-release surge  |
| Sustained | 500   | 60 s     | Peak hold          |

All requests target `song1 — Blinding Lights`.

## Headline numbers

| Metric                  | no-cache (DynamoDB direct) | cache (Redis)     |
|-------------------------|---------------------------|-------------------|
| Total requests          | 22,394                    | 66,275            |
| HTTP failures           | 0                         | 0                 |
| RPS (achieved)          | 124.5                     | **366.5**         |
| p50 latency             | 3,100 ms                  | **57 ms**         |
| p99 latency             | 10,000 ms                 | **3,000 ms**      |
| Mean latency            | 3,173 ms                  | **260 ms**        |
| DynamoDB RCUs consumed  | **9,359**                 | **39**            |
| ElastiCache hit rate    | n/a                       | **99.9%**         |
| Cache invalidation      | n/a                       | **PASS**          |

## Findings

### 1. DynamoDB saturation in no-cache mode

At 500 users the no-cache service achieves only 124.5 RPS — barely higher
than the 121.7 RPS at 200 users. Adding 2.5× the users moved the needle by
just 2.5%. The Fargate task was not CPU-bound; every goroutine was blocked
waiting for a DynamoDB `GetItem` response. Median latency grew from 1,000 ms
to 3,100 ms as requests queued behind each other.

### 2. Redis lifted throughput by 194% — nearly 3×

With caching, the service reached **366.5 RPS** — the same single Fargate
task, the same network, the same DynamoDB table. Redis absorbed all but 78
of the 66,275 requests, reducing the DynamoDB round-trip bottleneck to
near-zero. The freed goroutines could serve new requests immediately.

### 3. 99.6% fewer DynamoDB reads

| Mode     | Requests | DynamoDB RCUs | RCU / request |
|----------|----------|---------------|---------------|
| no-cache | 22,394   | 9,359         | 0.42          |
| cache    | 66,275   | 39            | 0.0006        |

The 39 RCUs in cache mode represent the 78 cold misses at 0.5 RCU each.
Every other read was served from Redis at zero DynamoDB cost.

### 4. Latency improved at every percentile

| Percentile | No-cache  | Cache   | Improvement |
|------------|-----------|---------|-------------|
| p50        | 3,100 ms  | 57 ms   | 54× faster  |
| p99        | 10,000 ms | 3,000 ms| 70% faster  |
| mean       | 3,173 ms  | 260 ms  | 12× faster  |

The p99 gap is smaller than the p50 gap because p99 captures the slow tail
of cache misses (first requests per user) and occasional network jitter.
The p50 improvement (54×) represents typical steady-state user experience.

### 5. Cache invalidation works correctly

```
pre-PUT  GET  -> X-Cache: MISS
PUT           -> HTTP 200
1st GET       -> X-Cache: MISS   title updated
2nd GET       -> X-Cache: HIT    title updated
```

## Charts

| File                  | Description                                    |
|-----------------------|------------------------------------------------|
| `exp2_combined.png`   | 3-panel dashboard: latency / RPS / RCUs        |
| `exp2_latency.png`    | p99 / mean / p50 latency side-by-side          |
| `exp2_rps.png`        | Achieved RPS comparison                        |
| `exp2_dynamo_rcus.png`| DynamoDB RCUs consumed                         |
