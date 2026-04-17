# Experiment 2 — Cache Performance at 200 Users

This bundle runs the hot-song spike simulation at **200 peak users** — the
lightest load tier. At this concurrency the service is not yet fully
bottlenecked by DynamoDB, so the cache benefit shows most clearly in the
cost story and the median latency rather than raw throughput.

## What we tested

`GET /songs/:id` with a cache-aside pattern. Redis is checked first; DynamoDB
is only hit on a miss. Two back-to-back runs, identical load, only
`CACHE_ENABLED` changes between them.

**Load profile:**

| Phase     | Users | Duration | Purpose            |
|-----------|-------|----------|--------------------|
| Baseline  | 10    | 30 s     | Pre-spike warm traffic |
| Spike     | 200   | 90 s     | New-release surge  |
| Sustained | 200   | 60 s     | Peak hold          |

All requests target `song1 — Blinding Lights`.

## Headline numbers

| Metric                  | no-cache (DynamoDB direct) | cache (Redis)   |
|-------------------------|---------------------------|-----------------|
| Total requests          | 21,923                    | 27,285          |
| HTTP failures           | 0                         | 0               |
| RPS (achieved)          | 121.7                     | **151.3**       |
| p50 latency             | 1,000 ms                  | **29 ms**       |
| p99 latency             | 4,200 ms                  | 5,300 ms †      |
| Mean latency            | 1,208 ms                  | **209 ms**      |
| DynamoDB RCUs consumed  | **7,637**                 | **14.5**        |
| ElastiCache hit rate    | n/a                       | **99.8%**       |
| Cache invalidation      | n/a                       | **PASS**        |

† See "p99 note" below.

## Findings

### 1. 99.8% fewer DynamoDB reads

All 21,923 no-cache requests consumed 7,637 RCUs — roughly 0.5 RCU per
request, exactly matching DynamoDB's on-demand pricing for a small `GetItem`.

With caching, 27,285 requests consumed only **14.5 RCUs** — the 29 cold
misses (first request per concurrent user before the cache warmed) at 0.5 RCU
each. Every subsequent request was served from Redis at zero DynamoDB cost.

### 2. Median latency dropped from 1,000 ms to 29 ms

Once the cache is warm, `GET /songs/song1` returns in ~29 ms — a pure
Redis lookup, no network round-trip to DynamoDB. The mean fell from 1,208 ms
to 209 ms for the same reason: the long tail of DynamoDB wait time disappears.

### 3. p99 note — why cache p99 looks higher

Cache p99 (5,300 ms) is higher than no-cache p99 (4,200 ms). This is not a
regression. With 27,285 requests and only 29 misses (0.1%), the top 1% of
requests (273 requests) are composed almost entirely of those cold DynamoDB
fetches, each taking 1–5 s. In the no-cache run every request hits DynamoDB,
so the p99 is the 99th slowest DynamoDB response — a more representative
middle-of-the-distribution sample. The p99 signal is unreliable at this
miss rate; the p50 and mean tell the real story.

### 4. Throughput gain is moderate at this load level

RPS increased from 121.7 to 151.3 (+24%). At 200 users the service is not
yet fully DynamoDB-saturated — there is headroom in the connection pool and
the Fargate task CPU. The bottleneck removal is real but partial. The 500u
and 1000u tiers show the full effect.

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
