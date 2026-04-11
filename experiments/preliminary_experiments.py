"""
Preliminary Experiments for StreamScale
========================================
Foundational tests that validate the system is working correctly
and collect baseline metrics before the full experiment suite.

Experiments:
  1. Endpoint Latency Baseline - response times for each API endpoint
  2. Cache Hit/Miss Verification - Redis cache-aside pattern validation
  3. SQS End-to-End Flow - play event → SQS → DynamoDB verification
  4. Concurrent Request Smoke Test - small burst to confirm stability

Usage:
  python preliminary_experiments.py --base-url http://<ALB_DNS>
"""

import argparse
import json
import subprocess
import time
import statistics
import concurrent.futures
import requests
import sys
import os


def get_alb_dns():
    """Fetch ALB DNS from Terraform output."""
    infra_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "infrastructure")
    try:
        result = subprocess.run(
            ["terraform", "output", "-json", "alb_dns"],
            capture_output=True, text=True, cwd=infra_dir,
        )
        if result.returncode == 0:
            return "http://" + json.loads(result.stdout)
    except Exception:
        pass
    return None


BASE_URL = get_alb_dns() or "http://localhost"

SONG_IDS = [f"song{i}" for i in range(1, 21)]


def timed_request(method, url, **kwargs):
    """Execute a request and return (response, latency_ms)."""
    start = time.perf_counter()
    resp = method(url, **kwargs)
    latency = (time.perf_counter() - start) * 1000
    return resp, latency


def print_latency_stats(label, latencies):
    """Print a summary of latency measurements."""
    if not latencies:
        print(f"  {label}: no data")
        return
    print(f"  {label}:")
    print(f"    count  = {len(latencies)}")
    print(f"    min    = {min(latencies):.1f} ms")
    print(f"    max    = {max(latencies):.1f} ms")
    print(f"    mean   = {statistics.mean(latencies):.1f} ms")
    print(f"    median = {statistics.median(latencies):.1f} ms")
    if len(latencies) >= 2:
        print(f"    stdev  = {statistics.stdev(latencies):.1f} ms")
    print(f"    p95    = {sorted(latencies)[int(len(latencies) * 0.95)]:.1f} ms")


# ---------------------------------------------------------------------------
# Experiment 1: Endpoint Latency Baseline
# ---------------------------------------------------------------------------
def experiment_1_latency_baseline(base_url, rounds=20):
    """Measure baseline latency for each endpoint with sequential requests."""
    print("\n" + "=" * 60)
    print("EXPERIMENT 1: Endpoint Latency Baseline")
    print("=" * 60)
    print(f"Sending {rounds} sequential requests to each endpoint...\n")

    endpoints = {
        "GET /health (catalog)": ("GET", f"{base_url}/health"),
        "GET /songs/:id": ("GET", f"{base_url}/songs/song1"),
        "POST /play (SQS path)": ("POST", f"{base_url}/play"),
        "POST /play-direct": ("POST", f"{base_url}/play-direct"),
        "GET /play-count/:id": ("GET", f"{base_url}/play-count/song1"),
    }

    results = {}
    for label, (method, url) in endpoints.items():
        latencies = []
        kwargs = {}
        if method == "POST":
            kwargs["json"] = {"song_id": "song1", "user_id": "bench-user"}

        for _ in range(rounds):
            req_method = requests.get if method == "GET" else requests.post
            resp, lat = timed_request(req_method, url, **kwargs)
            if resp.status_code in (200, 201, 202):
                latencies.append(lat)

        results[label] = latencies
        print_latency_stats(label, latencies)
        print()

    return results


# ---------------------------------------------------------------------------
# Experiment 2: Cache Hit/Miss Verification
# ---------------------------------------------------------------------------
def experiment_2_cache_verification(base_url, rounds=10):
    """Verify Redis cache-aside pattern by checking X-Cache headers."""
    print("\n" + "=" * 60)
    print("EXPERIMENT 2: Cache Hit/Miss Verification")
    print("=" * 60)
    print(f"Fetching the same song {rounds} times to observe cache behavior...\n")

    song_id = "song1"
    url = f"{base_url}/songs/{song_id}"

    hits = 0
    misses = 0
    hit_latencies = []
    miss_latencies = []

    for i in range(rounds):
        resp, lat = timed_request(requests.get, url)
        cache_header = resp.headers.get("X-Cache", "UNKNOWN")

        if cache_header == "HIT":
            hits += 1
            hit_latencies.append(lat)
        elif cache_header == "MISS":
            misses += 1
            miss_latencies.append(lat)

        status = "HIT" if cache_header == "HIT" else "MISS"
        print(f"  Request {i + 1:2d}: X-Cache={status}  latency={lat:.1f} ms")

    print(f"\n  Summary:")
    print(f"    Cache HITs:   {hits}")
    print(f"    Cache MISSes: {misses}")

    if hit_latencies:
        print_latency_stats("Cache HIT latency", hit_latencies)
    if miss_latencies:
        print_latency_stats("Cache MISS latency", miss_latencies)

    if hit_latencies and miss_latencies:
        speedup = statistics.mean(miss_latencies) / statistics.mean(hit_latencies)
        print(f"\n  Cache speedup: {speedup:.2f}x faster on HIT vs MISS")

    return {
        "hits": hits,
        "misses": misses,
        "hit_latencies": hit_latencies,
        "miss_latencies": miss_latencies,
    }


# ---------------------------------------------------------------------------
# Experiment 3: SQS End-to-End Flow
# ---------------------------------------------------------------------------
def experiment_3_sqs_e2e(base_url, num_events=10, wait_seconds=15):
    """Send play events via SQS path and verify DynamoDB gets updated."""
    print("\n" + "=" * 60)
    print("EXPERIMENT 3: SQS End-to-End Flow Verification")
    print("=" * 60)

    song_id = "song5"

    # Get initial play count
    resp = requests.get(f"{base_url}/play-count/{song_id}")
    initial_count = resp.json().get("play_count", 0)
    print(f"  Initial play count for {song_id}: {initial_count}")

    # Send play events through SQS
    print(f"  Sending {num_events} play events via POST /play ...")
    send_latencies = []
    accepted = 0
    for i in range(num_events):
        resp, lat = timed_request(
            requests.post,
            f"{base_url}/play",
            json={"song_id": song_id, "user_id": f"e2e-user-{i}"},
        )
        send_latencies.append(lat)
        if resp.status_code == 202:
            accepted += 1

    print(f"  Accepted by SQS: {accepted}/{num_events}")
    print_latency_stats("SQS enqueue latency", send_latencies)

    # Wait for consumer to process
    print(f"\n  Waiting {wait_seconds}s for SQS consumer to process messages...")
    time.sleep(wait_seconds)

    # Check final play count
    resp = requests.get(f"{base_url}/play-count/{song_id}")
    final_count = resp.json().get("play_count", 0)
    processed = final_count - initial_count

    print(f"  Final play count for {song_id}: {final_count}")
    print(f"  Events processed: {processed}/{num_events}")

    if processed == num_events:
        print("  RESULT: ALL events processed successfully")
    elif processed > 0:
        print(f"  RESULT: PARTIAL - {processed}/{num_events} processed (consumer may still be catching up)")
    else:
        print("  RESULT: NONE processed - check SQS consumer logs")

    return {
        "song_id": song_id,
        "events_sent": num_events,
        "events_processed": processed,
        "initial_count": initial_count,
        "final_count": final_count,
        "send_latencies": send_latencies,
    }


# ---------------------------------------------------------------------------
# Experiment 4: Concurrent Request Smoke Test
# ---------------------------------------------------------------------------
def experiment_4_concurrency_smoke(base_url, num_workers=10, requests_per_worker=10):
    """Small burst of concurrent requests to verify stability."""
    print("\n" + "=" * 60)
    print("EXPERIMENT 4: Concurrent Request Smoke Test")
    print("=" * 60)
    total = num_workers * requests_per_worker
    print(f"  {num_workers} workers x {requests_per_worker} requests = {total} total\n")

    results_lock = __import__("threading").Lock()
    all_latencies = []
    errors = []
    status_counts = {}

    def worker(worker_id):
        local_latencies = []
        local_errors = []
        local_statuses = {}
        for i in range(requests_per_worker):
            song = SONG_IDS[i % len(SONG_IDS)]
            try:
                resp, lat = timed_request(requests.get, f"{base_url}/songs/{song}")
                local_latencies.append(lat)
                local_statuses[resp.status_code] = local_statuses.get(resp.status_code, 0) + 1
            except Exception as e:
                local_errors.append(str(e))

        with results_lock:
            all_latencies.extend(local_latencies)
            errors.extend(local_errors)
            for code, count in local_statuses.items():
                status_counts[code] = status_counts.get(code, 0) + count

    start = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(max_workers=num_workers) as pool:
        futures = [pool.submit(worker, i) for i in range(num_workers)]
        concurrent.futures.wait(futures)
    wall_time = (time.perf_counter() - start) * 1000

    print(f"  Wall clock time: {wall_time:.0f} ms")
    print(f"  Throughput: {len(all_latencies) / (wall_time / 1000):.1f} req/s")
    print(f"  Status codes: {dict(sorted(status_counts.items()))}")
    print(f"  Errors: {len(errors)}")
    print_latency_stats("GET /songs/:id (concurrent)", all_latencies)

    return {
        "total_requests": total,
        "successful": len(all_latencies),
        "errors": len(errors),
        "wall_time_ms": wall_time,
        "throughput_rps": len(all_latencies) / (wall_time / 1000),
        "latencies": all_latencies,
        "status_counts": status_counts,
    }


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(description="StreamScale Preliminary Experiments")
    parser.add_argument("--base-url", default=BASE_URL)
    parser.add_argument(
        "--experiments",
        default="1,2,3,4",
        help="Comma-separated list of experiments to run (default: 1,2,3,4)",
    )
    args = parser.parse_args()
    base = args.base_url.rstrip("/")
    to_run = set(args.experiments.split(","))

    print(f"StreamScale Preliminary Experiments")
    print(f"Target: {base}")
    print(f"Time:   {time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime())}")

    all_results = {}

    if "1" in to_run:
        all_results["exp1"] = experiment_1_latency_baseline(base)
    if "2" in to_run:
        all_results["exp2"] = experiment_2_cache_verification(base)
    if "3" in to_run:
        all_results["exp3"] = experiment_3_sqs_e2e(base)
    if "4" in to_run:
        all_results["exp4"] = experiment_4_concurrency_smoke(base)

    print("\n" + "=" * 60)
    print("ALL PRELIMINARY EXPERIMENTS COMPLETE")
    print("=" * 60)

    # Save raw results for plotting
    script_dir = os.path.dirname(os.path.abspath(__file__))
    repo_root = os.path.dirname(script_dir)
    results_dir = os.path.join(repo_root, "results", "preliminary")
    os.makedirs(results_dir, exist_ok=True)
    output_file = os.path.join(results_dir, "preliminary_results.json")

    # Convert latencies to serializable format
    serializable = {}
    for key, val in all_results.items():
        if isinstance(val, dict):
            serializable[key] = {
                k: v for k, v in val.items()
                if not callable(v)
            }
        else:
            serializable[key] = val

    with open(output_file, "w") as f:
        json.dump(serializable, f, indent=2, default=str)
    print(f"\nRaw results saved to {output_file}")


if __name__ == "__main__":
    main()
