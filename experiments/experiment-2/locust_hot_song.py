"""
Locust load profile for Experiment 2: Hot Song Simulation.

Simulates a "new release" traffic spike — all load hits a single song so we
can measure exactly how much Redis absorbs vs what reaches DynamoDB.

The runner (runner.py) controls the song and output path via env vars:
  SONG_ID        — song to hammer (default: song1)
  CACHE_MODE     — "cache" or "no-cache" (used for labelling only)
  EXP2_OUT_DIR   — directory to write cache_stats.json into

Shape:
  0–30 s   :  10 users   — pre-spike baseline
  30–120 s :  300 users  — sudden spike (50 users/s spawn rate → warm in ~6 s)
  120–180 s:  300 users  — sustained peak
  > 180 s  :  stop
"""

import json
import os
import statistics
import threading
import time

from locust import HttpUser, constant_pacing, events, task
from locust.shape import LoadTestShape

# ── Config from env ────────────────────────────────────────────────────────
SONG_ID    = os.environ.get("SONG_ID", "song1")
CACHE_MODE = os.environ.get("CACHE_MODE", "cache")
OUT_DIR    = os.environ.get("EXP2_OUT_DIR", ".")
PEAK_USERS = int(os.environ.get("PEAK_USERS", "300"))

# ── Request tracking ───────────────────────────────────────────────────────
_lock         = threading.Lock()
_latencies    = []
_cache_hits   = 0
_cache_misses = 0
_cache_off    = 0
_errors       = 0
_start_time   = None


@events.test_start.add_listener
def on_test_start(environment, **kw):
    global _start_time, _latencies, _cache_hits, _cache_misses, _cache_off, _errors
    _start_time   = time.time()
    _latencies    = []
    _cache_hits   = _cache_misses = _cache_off = _errors = 0
    print(
        f"\n[Experiment 2] Starting hot-song simulation"
        f" | song={SONG_ID} | mode={CACHE_MODE}\n"
    )


@events.request.add_listener
def on_request(request_type, name, response_time, response_length,
               response, context, exception, **kw):
    global _cache_hits, _cache_misses, _cache_off, _errors

    ok = exception is None and response is not None and response.status_code < 400
    with _lock:
        if ok:
            _latencies.append(response_time)
            header = response.headers.get("X-Cache", "")
            if header == "HIT":
                _cache_hits += 1
            elif header == "MISS":
                _cache_misses += 1
            elif header == "DISABLED":
                _cache_off += 1
        else:
            _errors += 1


@events.test_stop.add_listener
def on_test_stop(environment, **kw):
    total = len(_latencies) + _errors
    if total == 0:
        print("[Experiment 2] No requests recorded.")
        return

    sorted_lats = sorted(_latencies)
    n = len(sorted_lats)

    def pct(p):
        return round(sorted_lats[min(int(n * p / 100), n - 1)], 1) if n else None

    hit_rate = round(_cache_hits / max(_cache_hits + _cache_misses, 1), 4)

    stats = {
        "mode":          CACHE_MODE,
        "song_id":       SONG_ID,
        "total_requests": total,
        "successful":    len(_latencies),
        "errors":        _errors,
        "cache_hits":    _cache_hits,
        "cache_misses":  _cache_misses,
        "cache_disabled": _cache_off,
        "hit_rate":      hit_rate,
        "latency": {
            "mean_ms":   round(statistics.mean(_latencies), 1) if _latencies else None,
            "p50_ms":    pct(50),
            "p95_ms":    pct(95),
            "p99_ms":    pct(99),
            "max_ms":    round(max(_latencies), 1) if _latencies else None,
        },
        "run_duration_s": round(time.time() - _start_time, 1) if _start_time else None,
    }

    # Print summary
    print("\n[Experiment 2] Results:")
    print(f"  mode         : {CACHE_MODE}")
    print(f"  total reqs   : {total}  ({_errors} errors)")
    print(f"  cache hits   : {_cache_hits}  misses: {_cache_misses}  disabled: {_cache_off}")
    print(f"  hit rate     : {hit_rate * 100:.1f}%")
    print(f"  p50 latency  : {stats['latency']['p50_ms']} ms")
    print(f"  p99 latency  : {stats['latency']['p99_ms']} ms")

    os.makedirs(OUT_DIR, exist_ok=True)
    out_path = os.path.join(OUT_DIR, "cache_stats.json")
    with open(out_path, "w") as f:
        json.dump(stats, f, indent=2)
    print(f"\n[Experiment 2] Cache stats saved -> {out_path}\n")


# ── Load shape ─────────────────────────────────────────────────────────────
class HotSongSpikeShape(LoadTestShape):
    """
    Flat baseline → sudden spike → sustained peak → stop.
    Designed to mirror a real "new release" traffic surge.
    """
    # (target_users, spawn_rate, phase_end_s)
    # PEAK_USERS is set from the PEAK_USERS env var (default 300)
    _phases = [
        (10,         50, 30),    # baseline
        (PEAK_USERS, 50, 120),   # spike + ramp
        (PEAK_USERS, 50, 180),   # sustained peak
    ]

    def tick(self):
        t = self.get_run_time()
        for users, rate, end in self._phases:
            if t < end:
                return users, rate
        return None


# ── User behaviour ─────────────────────────────────────────────────────────
class HotSongUser(HttpUser):
    """
    All requests target the single hot song.
    constant_pacing(1) = each user fires ~1 req/s regardless of latency,
    which keeps the load predictable as we compare cache vs no-cache.
    """
    wait_time = constant_pacing(1)

    @task
    def get_hot_song(self):
        with self.client.get(
            f"/songs/{SONG_ID}",
            name="/songs/:id (hot)",
            catch_response=True,
        ) as resp:
            if resp.status_code not in (200,):
                resp.failure(f"status {resp.status_code}")
