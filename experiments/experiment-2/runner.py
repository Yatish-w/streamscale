"""
Experiment 2 Runner: Cache Performance During a Hot Song Simulation
====================================================================
Runs the hot-song Locust load test in one of two modes:

  no-cache  — CACHE_ENABLED=false on the ECS service; all reads hit DynamoDB
  cache     — CACHE_ENABLED=true  (default); Redis absorbs the hot song

For each mode the runner:
  1. Records a CloudWatch start marker
  2. Runs Locust headless (HotSongSpikeShape — 3 min total)
  3. Records a CloudWatch end marker
  4. Fetches DynamoDB ConsumedReadCapacityUnits from CloudWatch
  5. Fetches ElastiCache CacheHits / CacheMisses from CloudWatch (cache mode)
  6. Runs the cache-invalidation verification (cache mode only)
  7. Saves results/experiment-2/<run-id>/<mode>/summary.json

Run the no-cache pass first, then the cache pass so they land in the same
bundle directory automatically (same pairing logic as Experiment 1).

Usage:
    # Step 1 — deploy with cache disabled and run baseline
    cd infrastructure && terraform apply -var="cache_enabled=false" && cd ..
    python experiments/experiment-2/runner.py --mode no-cache

    # Step 2 — re-enable cache, redeploy, run cache pass
    cd infrastructure && terraform apply -var="cache_enabled=true" && cd ..
    python experiments/experiment-2/runner.py --mode cache

    # Step 3 — compare
    python experiments/experiment-2/plot.py

The ALB DNS is pulled from `terraform output -raw alb_dns` automatically.
Override with --base-url if needed.
"""

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import time
from pathlib import Path

# Resolve locust from the same Python environment running this script
_LOCUST = str(Path(sys.executable).parent / "locust")
if sys.platform == "win32":
    _LOCUST = str(Path(sys.executable).parent / "locust.exe")

import boto3
import requests as req_lib

# ── Paths ──────────────────────────────────────────────────────────────────
SCRIPT_DIR    = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT     = os.path.dirname(os.path.dirname(SCRIPT_DIR))
INFRA_DIR     = os.path.join(REPO_ROOT, "infrastructure")
RESULTS_ROOT  = os.path.join(REPO_ROOT, "results", "experiment-2")
LOCUST_FILE   = os.path.join(SCRIPT_DIR, "locust_hot_song.py")

REGION             = os.environ.get("AWS_REGION", "us-east-1")
SONGS_TABLE        = "songs"
ELASTICACHE_ID     = "streamscale-redis"
SONG_ID            = os.environ.get("SONG_ID", "song1")
ECS_CLUSTER        = "streamscale"
ECS_SERVICE        = "catalog-service"
LOCUST_DURATION_S  = 180   # must match shape total in locust_hot_song.py
CW_PADDING_S       = 60    # extra seconds on the END of the CloudWatch window only


# ── Terraform helpers ──────────────────────────────────────────────────────

def terraform_output(name: str) -> str:
    out = subprocess.run(
        ["terraform", "output", "-raw", name],
        cwd=INFRA_DIR, capture_output=True, text=True, check=True,
    )
    return out.stdout.strip()


# ── ECS stable wait ───────────────────────────────────────────────────────

def wait_for_ecs_stable(skip: bool = False) -> None:
    """
    Block until ALL catalog-service tasks are running the current task
    definition (i.e. the rolling deployment triggered by Terraform is done).
    Uses the boto3 services_stable waiter — polls every 10 s, up to 5 min.
    """
    if skip:
        print("[0/4] Skipping ECS wait (--no-ecs-wait)")
        return
    print(f"[0/4] Waiting for ECS service '{ECS_SERVICE}' to be stable …", flush=True)
    ecs = boto3.client("ecs", region_name=REGION)
    waiter = ecs.get_waiter("services_stable")
    waiter.wait(
        cluster=ECS_CLUSTER,
        services=[ECS_SERVICE],
        WaiterConfig={"Delay": 10, "MaxAttempts": 30},  # up to 5 min
    )
    print(f"       ECS service stable — all tasks on latest revision.", flush=True)


# ── Bundle id (same pairing logic as Experiment 1) ────────────────────────

def list_bundles() -> list[str]:
    if not os.path.isdir(RESULTS_ROOT):
        return []
    return sorted(
        d for d in os.listdir(RESULTS_ROOT)
        if os.path.isdir(os.path.join(RESULTS_ROOT, d)) and not d.startswith(".")
    )


def resolve_bundle_id(mode: str, explicit: str | None, users: int = 300) -> str:
    if explicit:
        return explicit
    suffix = f"-{users}u"
    other = "cache" if mode == "no-cache" else "no-cache"
    for b in reversed(list_bundles()):
        if not b.endswith(suffix):
            continue  # only pair bundles with matching user count
        bundle_path = os.path.join(RESULTS_ROOT, b)
        this_exists  = os.path.isdir(os.path.join(bundle_path, mode))
        other_exists = os.path.isdir(os.path.join(bundle_path, other))
        if other_exists and not this_exists:
            return b
    return dt.datetime.utcnow().strftime("%Y%m%d-%H%M%S") + suffix


# ── Locust ─────────────────────────────────────────────────────────────────

def run_locust(host: str, out_dir: str, song_id: str, mode: str, users: int = 300) -> None:
    env = os.environ.copy()
    env["SONG_ID"]       = song_id
    env["CACHE_MODE"]    = mode
    env["EXP2_OUT_DIR"]  = out_dir
    env["PEAK_USERS"]    = str(users)

    cmd = [
        _LOCUST,
        "-f", LOCUST_FILE,
        "--headless",
        "-H", host,
        "--csv", os.path.join(out_dir, "locust"),
        "--only-summary",
    ]
    print(f"  $ {' '.join(cmd)}", flush=True)
    result = subprocess.run(cmd, env=env)
    # Locust exit code 2 can mean a non-fatal event-handler error while the
    # test itself completed (e.g. a Windows encoding issue in a print statement).
    # Treat it as success if cache_stats.json was written; fail hard otherwise.
    if result.returncode not in (0, 2):
        raise subprocess.CalledProcessError(result.returncode, cmd)
    if result.returncode == 2:
        stats_path = os.path.join(out_dir, "cache_stats.json")
        if not os.path.exists(stats_path):
            raise subprocess.CalledProcessError(result.returncode, cmd)


# ── CloudWatch helpers ─────────────────────────────────────────────────────

def _cw_sum(cw, namespace: str, metric: str, dimensions: list[dict],
            start: dt.datetime, end: dt.datetime) -> float:
    """Return the sum of a CloudWatch metric over [start, end]."""
    resp = cw.get_metric_statistics(
        Namespace=namespace,
        MetricName=metric,
        Dimensions=dimensions,
        StartTime=start,
        EndTime=end,
        Period=max(60, (int((end - start).total_seconds()) // 60 + 2) * 60),
        Statistics=["Sum"],
    )
    points = resp.get("Datapoints", [])
    return sum(p["Sum"] for p in points)


def fetch_dynamo_rcus(cw, start: dt.datetime, end: dt.datetime) -> float:
    """Total ConsumedReadCapacityUnits on the songs table.
    Note: on PAY_PER_REQUEST tables this metric only has TableName dimension."""
    return _cw_sum(
        cw,
        namespace="AWS/DynamoDB",
        metric="ConsumedReadCapacityUnits",
        dimensions=[
            {"Name": "TableName", "Value": SONGS_TABLE},
        ],
        start=start,
        end=end,
    )


def fetch_elasticache_stats(cw, start: dt.datetime, end: dt.datetime) -> dict:
    """CacheHits and CacheMisses from ElastiCache."""
    dims = [
        {"Name": "CacheClusterId", "Value": ELASTICACHE_ID},
        {"Name": "CacheNodeId",    "Value": "0001"},
    ]
    hits   = _cw_sum(cw, "AWS/ElastiCache", "CacheHits",   dims, start, end)
    misses = _cw_sum(cw, "AWS/ElastiCache", "CacheMisses", dims, start, end)
    total  = hits + misses
    return {
        "hits":     hits,
        "misses":   misses,
        "hit_rate": round(hits / total, 4) if total > 0 else 0.0,
    }


# ── Cache invalidation test ────────────────────────────────────────────────

def run_invalidation_test(host: str, song_id: str) -> dict:
    """
    After a cache-warm load test, verify that a PUT correctly invalidates
    the cached entry and the next GET reflects the update.

    Returns a dict with timestamps and what each GET returned.
    """
    url     = f"{host}/songs/{song_id}"
    updated = f"[Exp2-Updated] {dt.datetime.utcnow().isoformat()}"

    print("\n  [Invalidation test]")

    # 1. Confirm cache is warm
    r = req_lib.get(url, timeout=10)
    pre_title  = r.json().get("title", "")
    pre_header = r.headers.get("X-Cache", "")
    pre_ts     = dt.datetime.utcnow().isoformat() + "Z"
    print(f"    pre-PUT  GET -> X-Cache={pre_header}  title={pre_title!r}")

    # 2. Update the song
    put_payload = {
        "title":  updated,
        "artist": r.json().get("artist", ""),
        "album":  r.json().get("album", ""),
        "genre":  r.json().get("genre", ""),
    }
    put_r  = req_lib.put(url, json=put_payload, timeout=10)
    put_ts = dt.datetime.utcnow().isoformat() + "Z"
    print(f"    PUT      -> status={put_r.status_code}")

    # 3. Immediately fetch — should be MISS (invalidated) with new title
    r2      = req_lib.get(url, timeout=10)
    post1_h = r2.headers.get("X-Cache", "")
    post1_t = r2.json().get("title", "")
    post1_ts = dt.datetime.utcnow().isoformat() + "Z"
    print(f"    1st GET  -> X-Cache={post1_h}  title={post1_t!r}")

    # 4. Second fetch — should be HIT with new title (re-warmed)
    r3      = req_lib.get(url, timeout=10)
    post2_h = r3.headers.get("X-Cache", "")
    post2_t = r3.json().get("title", "")
    post2_ts = dt.datetime.utcnow().isoformat() + "Z"
    print(f"    2nd GET  -> X-Cache={post2_h}  title={post2_t!r}")

    invalidated_correctly = (post1_h == "MISS" and post1_t == updated)
    rewarm_correctly      = (post2_h == "HIT"  and post2_t == updated)

    print(f"    invalidation correct : {invalidated_correctly}")
    print(f"    re-warm correct      : {rewarm_correctly}")

    return {
        "pre_put":  {"x_cache": pre_header,  "title": pre_title,  "ts": pre_ts},
        "put":      {"status": put_r.status_code,                  "ts": put_ts},
        "post_get1":{"x_cache": post1_h,     "title": post1_t,    "ts": post1_ts},
        "post_get2":{"x_cache": post2_h,     "title": post2_t,    "ts": post2_ts},
        "invalidated_correctly": invalidated_correctly,
        "rewarm_correctly":      rewarm_correctly,
    }


# ── Locust CSV parsing (same approach as Experiment 1) ───────────────────

def parse_locust_stats(csv_prefix: str, endpoint_name: str) -> dict:
    import csv
    stats_file = csv_prefix + "_stats.csv"
    if not os.path.exists(stats_file):
        return {}
    with open(stats_file) as f:
        for row in csv.DictReader(f):
            if row.get("Name") == endpoint_name:
                return {
                    "request_count":  int(row["Request Count"]),
                    "failure_count":  int(row["Failure Count"]),
                    "median_ms":      float(row["Median Response Time"]),
                    "average_ms":     float(row["Average Response Time"]),
                    "p95_ms":         float(row.get("95%", 0) or 0),
                    "p99_ms":         float(row.get("99%", 0) or 0),
                    "max_ms":         float(row["Max Response Time"]),
                    "rps":            float(row["Requests/s"]),
                    "failures_per_s": float(row["Failures/s"]),
                }
    return {}


# ── Main ───────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Experiment 2 runner")
    parser.add_argument("--mode", choices=["no-cache", "cache"], required=True,
                        help="Which cache configuration to test")
    parser.add_argument("--song-id", default=SONG_ID,
                        help="Song ID to use as the hot song (must exist in DynamoDB)")
    parser.add_argument("--run-id", default=None,
                        help="Bundle directory name. Auto-pairs with the other mode if omitted.")
    parser.add_argument("--users", type=int, default=300,
                        help="Peak concurrent users for the spike (default: 300)")
    parser.add_argument("--base-url", default=None,
                        help="Override ALB DNS (otherwise read from terraform output)")
    parser.add_argument("--skip-locust", action="store_true",
                        help="Skip Locust run and use existing cache_stats.json (for re-running CloudWatch fetch)")
    parser.add_argument("--no-ecs-wait", action="store_true",
                        help="Skip the ECS services-stable waiter (not recommended for proper runs)")
    args = parser.parse_args()

    # ── Discover host ──────────────────────────────────────────────────────
    if args.base_url:
        host = args.base_url.rstrip("/")
    else:
        try:
            host = "http://" + terraform_output("alb_dns")
        except subprocess.CalledProcessError as e:
            print("ERROR: could not read alb_dns from terraform output", file=sys.stderr)
            print(e.stderr, file=sys.stderr)
            sys.exit(1)

    # ── Output directory ───────────────────────────────────────────────────
    bundle_id = resolve_bundle_id(args.mode, args.run_id, args.users)
    out_dir   = os.path.join(RESULTS_ROOT, bundle_id, args.mode)
    os.makedirs(out_dir, exist_ok=True)
    csv_prefix = os.path.join(out_dir, "locust")

    print(f"=== Experiment 2: {args.mode.upper()} mode ({args.users} users) ===")
    print(f"  host    : {host}")
    print(f"  song_id : {args.song_id}")
    print(f"  users   : {args.users}")
    print(f"  out_dir : {out_dir}")
    print()

    # ── Run Locust ─────────────────────────────────────────────────────────
    if args.skip_locust:
        print("[1/4] Skipping Locust (--skip-locust) -- using existing results")
        # Derive CloudWatch window from the cache_stats.json write time
        stats_path = os.path.join(out_dir, "cache_stats.json")
        if os.path.exists(stats_path):
            mtime = os.path.getmtime(stats_path)
            run_end = dt.datetime.utcfromtimestamp(mtime)
        else:
            run_end = dt.datetime.utcnow()
        cw_start = run_end - dt.timedelta(seconds=LOCUST_DURATION_S)
        cw_end   = run_end + dt.timedelta(seconds=CW_PADDING_S)
    else:
        wait_for_ecs_stable(skip=args.no_ecs_wait)
        # Record cw_start with NO backward padding — we only want metrics from
        # this run, not from any previous run that finished just before us.
        cw_start = dt.datetime.utcnow()
        print("[1/4] Running Locust (3 min spike simulation)")
        run_locust(host, out_dir, args.song_id, args.mode, args.users)
        cw_end = dt.datetime.utcnow() + dt.timedelta(seconds=CW_PADDING_S)

    # ── Load cache stats written by Locust's on_test_stop ─────────────────
    cache_stats_path = os.path.join(out_dir, "cache_stats.json")
    cache_stats = {}
    if os.path.exists(cache_stats_path):
        with open(cache_stats_path) as f:
            cache_stats = json.load(f)

    # ── Parse Locust CSV for latency / RPS ────────────────────────────────
    locust_stats = parse_locust_stats(csv_prefix, "/songs/:id (hot)")

    # ── CloudWatch metrics ─────────────────────────────────────────────────
    print("[2/4] Fetching CloudWatch metrics")
    cw  = boto3.client("cloudwatch", region_name=REGION)

    dynamo_rcus = fetch_dynamo_rcus(cw, cw_start, cw_end)
    print(f"  DynamoDB GetItem RCUs consumed : {dynamo_rcus:.1f}")

    elasticache_stats = {}
    if args.mode == "cache":
        elasticache_stats = fetch_elasticache_stats(cw, cw_start, cw_end)
        print(f"  ElastiCache hits  : {elasticache_stats['hits']:.0f}")
        print(f"  ElastiCache misses: {elasticache_stats['misses']:.0f}")
        print(f"  ElastiCache hit % : {elasticache_stats['hit_rate'] * 100:.1f}%")

    # ── Cache invalidation test (cache mode only) ──────────────────────────
    invalidation = {}
    if args.mode == "cache":
        print("[3/4] Running cache invalidation verification")
        invalidation = run_invalidation_test(host, args.song_id)
    else:
        print("[3/4] (skipping invalidation test — no-cache mode)")

    # ── Save summary ───────────────────────────────────────────────────────
    print("[4/4] Saving summary")
    summary = {
        "mode":               args.mode,
        "song_id":            args.song_id,
        "host":               host,
        "bundle_id":          bundle_id,
        "peak_users":         args.users,
        "cw_window":          {"start": cw_start.isoformat() + "Z",
                               "end":   cw_end.isoformat() + "Z"},
        "locust":             locust_stats,
        "cache_stats":        cache_stats,
        "dynamo_rcus":        round(dynamo_rcus, 1),
        "elasticache":        elasticache_stats,
        "invalidation_test":  invalidation,
    }

    summary_path = os.path.join(out_dir, "summary.json")
    with open(summary_path, "w") as f:
        json.dump(summary, f, indent=2)

    print()
    print("=" * 55)
    print(f"  mode         : {args.mode}")
    print(f"  RPS          : {locust_stats.get('rps', 0):.1f}")
    print(f"  p99 latency  : {locust_stats.get('p99_ms', 0):.0f} ms")
    print(f"  DynamoDB RCUs: {dynamo_rcus:.1f}")
    if elasticache_stats:
        print(f"  Cache hit rate: {elasticache_stats['hit_rate'] * 100:.1f}%")
    if invalidation:
        ok = invalidation.get("invalidated_correctly") and invalidation.get("rewarm_correctly")
        print(f"  Invalidation : {'PASS' if ok else 'FAIL'}")
    print("=" * 55)
    print(f"Results saved to {out_dir}")


if __name__ == "__main__":
    main()
