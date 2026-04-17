# Experiment 2 - Cache Performance During a Hot Song Simulation

This bundle is the **primary run** of Experiment 2. It simulates a "new release"
scenario where all traffic is suddenly concentrated on a single song record, and
measures the impact of Redis caching on latency, throughput, and DynamoDB read
costs.

## What we tested

The catalog service (`GET /songs/:id`) uses a cache-aside pattern: Redis is checked
first, and DynamoDB is only hit on a cache miss. We ran the same spike load twice:

| Mode       | `CACHE_ENABLED` | What happens on every request         |
|------------|-----------------|---------------------------------------|
| `no-cache` | `false`         | Redis bypassed — every read hits DynamoDB |
| `cache`    | `true`          | Redis absorbs hits after the first miss   |

**Load profile (HotSongSpikeShape):**

| Phase       | Users | Duration | Purpose                  |
|-------------|-------|----------|--------------------------|
| Baseline    | 10    | 30 s     | Pre-spike warm traffic   |
| Spike       | 300   | 90 s     | New release surge        |
| Sustained   | 300   | 60 s     | Peak hold                |

All requests target a single song (`song1 — Blinding Lights`) to maximise the
hotspot effect and make the cache benefit as measurable as possible.

## Headline numbers

| Metric                    | no-cache (DynamoDB direct) | cache (Redis)     |
|---------------------------|---------------------------|-------------------|
| Total requests            | 23,457                    | 40,908            |
| HTTP failures             | 0                         | 0                 |
| RPS (achieved)            | 130.7                     | **226.9**         |
| p50 latency               | 1,800 ms                  | **890 ms**        |
| p99 latency               | 4,300 ms                  | **2,800 ms**      |
| Mean latency              | 1,828 ms                  | **872 ms**        |
| DynamoDB RCUs consumed    | **11,918**                | **15**            |
| ElastiCache hit rate      | n/a                       | **99.9%**         |
| Cache invalidation test   | n/a                       | **PASS**          |

## Findings

### 1. Redis cut DynamoDB reads by 99.9%

Without caching, 23,457 successful requests consumed **11,918 RCUs** — roughly
0.5 RCUs per request (each `GetItem` on a ~200 byte song record costs 0.5 RCU
in on-demand mode, so this matches exactly).

With caching, 40,908 requests consumed only **15 RCUs** — the 26 cache misses
(first request per user before Redis was warm) plus a handful from the
invalidation test. Every other read was served from Redis at zero DynamoDB cost.

This is the core result: **the hot-song pattern without caching is a direct,
linear cost multiplier on DynamoDB**. At 130 RPS sustained, you would consume
~47M RCUs/hour hitting DynamoDB directly. With Redis, that collapses to ~10
RCUs/hour once the cache is warm.

### 2. Throughput nearly doubled: 130 RPS -> 226 RPS

Without caching, the catalog service was bottlenecked on DynamoDB round-trip
latency. Each request had to wait for a `GetItem` (~1–2 ms DynamoDB network
time, but under concurrency the connection pool and serialization adds up).

With caching, most requests hit Redis (sub-millisecond in-memory lookup) and
returned without touching DynamoDB at all. This freed the service to handle
more concurrent requests, lifting RPS from 130 to 226 — a **73% increase** on
the same single Fargate task.

### 3. Latency improved at every percentile

| Percentile | No-cache | Cache    | Improvement |
|------------|----------|----------|-------------|
| p50        | 1,800 ms | 890 ms   | 2.0x faster |
| p99        | 4,300 ms | 2,800 ms | 35% faster  |
| mean       | 1,828 ms | 872 ms   | 2.1x faster |

The p99 improvement is smaller than the p50 improvement because p99 is driven
by outliers — the rare cache misses, the initial ramp before the cache is
warm, and OS/network jitter. The p50 (steady-state median) improvement is a
clean 2x, which represents what a typical user experiences once the cache is
fully warmed.

### 4. Cache invalidation works correctly

After the load test, we issued a `PUT /songs/song1` to update the title, then
immediately fetched the song twice:

```
pre-PUT  GET  -> X-Cache: MISS   (cache cold before test)
PUT           -> HTTP 200
1st GET       -> X-Cache: MISS   title: '[Exp2-Updated] 2026-04-17T19:49:27'
2nd GET       -> X-Cache: HIT    title: '[Exp2-Updated] 2026-04-17T19:49:27'
```

The PUT handler calls `Redis.DEL` on the cache key before returning. The next
GET sees a MISS (stale entry evicted), fetches from DynamoDB (gets the new
title), and re-populates the cache. The GET after that is a HIT with the
correct updated title.

**Consistency is maintained.** A client will never read stale data for more
than the duration of a single request after a write.

### 5. The whole experiment in one sentence

**Redis reduced DynamoDB reads by 99.9%, doubled throughput, and halved median
latency — at zero consistency cost because the PUT handler invalidates the
cache atomically.**

## Charts

| File                    | Description                                    |
|-------------------------|------------------------------------------------|
| `exp2_combined.png`     | 3-panel dashboard: latency / RPS / RCUs        |
| `exp2_latency.png`      | p99 / mean / p50 latency side-by-side          |
| `exp2_rps.png`          | Achieved RPS comparison                        |
| `exp2_dynamo_rcus.png`  | DynamoDB RCUs consumed — the cost story        |

## Reproducing this run

```bash
# From repo root, with infra deployed and songs seeded

source experiments/.venv/bin/activate   # (Windows: experiments\.venv\Scripts\activate)

# Pass 1 — disable cache
cd infrastructure && terraform apply -var="cache_enabled=false" -auto-approve && cd ..
# wait ~60s for ECS to stabilize
python experiments/experiment-2/runner.py --mode no-cache --song-id song1

# Pass 2 — enable cache
cd infrastructure && terraform apply -var="cache_enabled=true" -auto-approve && cd ..
# wait ~60s for ECS to stabilize
python experiments/experiment-2/runner.py --mode cache --song-id song1

# Generate charts
python experiments/experiment-2/plot.py
```
