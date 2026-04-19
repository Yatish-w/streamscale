"""
Experiment 1 runner: Play Count Accuracy Under Concurrent Writes.

For each path (direct or sqs), this script:

  1. Resets the test song's play_count in DynamoDB to 0.
  2. Drains anything left in the SQS queue (so an old run can't pollute
     this one).
  3. Launches Locust headless against the chosen endpoint with the
     configured users / spawn rate / duration.
  4. (sqs only) Polls the queue's ApproximateNumberOfMessages until it
     hits 0, with a 2 minute hard timeout.
  5. Reads the final play_count from DynamoDB and computes:
        accuracy_pct = actual / expected * 100
     where `expected` is the number of successful POSTs Locust reported.
  6. Saves a JSON summary plus raw Locust CSVs under
        results/experiment-1/<bundle-id>/<path>/

A "bundle" is one paired direct + sqs comparison. The bundle id is a
UTC timestamp. If you don't pass --run-id, the runner will:

  - reuse the latest bundle if it already has the *other* path but
    not this one (so a back-to-back direct + sqs invocation lands in
    the same folder), or
  - create a fresh bundle otherwise.

Usage:

    # Direct write path (the racy one) - creates a new bundle
    python runner.py --path direct --users 200 --spawn-rate 10 --duration 60

    # SQS-buffered path (the correct one) - lands in the same bundle
    python runner.py --path sqs    --users 200 --spawn-rate 10 --duration 60

    # Or pin a bundle id explicitly
    python runner.py --path direct --run-id 20260411-220330 ...

The ALB DNS and SQS queue URL are pulled from `terraform output -json`
so this works against any environment without hardcoded values.
"""

import argparse
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import time

import boto3


# --- Paths ---

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
EXPERIMENTS_DIR = os.path.dirname(SCRIPT_DIR)
REPO_ROOT = os.path.dirname(EXPERIMENTS_DIR)
INFRA_DIR = os.path.join(REPO_ROOT, "infrastructure")
RESULTS_ROOT = os.path.join(REPO_ROOT, "results", "experiment-1")

LOCUST_FILES = {
    "direct": os.path.join(SCRIPT_DIR, "locust_play_direct.py"),
    "sqs": os.path.join(SCRIPT_DIR, "locust_play_sqs.py"),
}

ENDPOINT_NAMES = {
    "direct": "POST /play-direct",
    "sqs": "POST /play",
}

REGION = os.environ.get("AWS_REGION", "us-east-1")
PLAY_COUNTS_TABLE = "play_counts"
PROCESSED_EVENTS_TABLE = "processed_events"
SONG_ID = os.environ.get("SONG_ID", "exp1-song")
DRAIN_TIMEOUT_SECONDS = 120
DRAIN_POLL_INTERVAL = 2


# --- Terraform output ---


def terraform_output(name: str) -> str:
    """Read a single terraform output by name."""
    out = subprocess.run(
        ["terraform", "output", "-raw", name],
        cwd=INFRA_DIR,
        capture_output=True,
        text=True,
        check=True,
    )
    return out.stdout.strip()


# --- DynamoDB helpers ---


def reset_play_count(ddb, song_id: str) -> None:
    """Force play_count back to 0 for this song so each run starts clean."""
    ddb.put_item(
        TableName=PLAY_COUNTS_TABLE,
        Item={
            "song_id": {"S": song_id},
            "play_count": {"N": "0"},
        },
    )


def clear_dedupe_table(ddb, song_id: str) -> int:
    """Delete all processed_events entries for this song_id.

    Returns the number of entries deleted. Needed so that
    count_dedupe_claims only reflects the current run.
    Uses BatchWriteItem (up to 25 deletes per call) for speed.
    """
    deleted = 0
    scan_kwargs = {
        "TableName": PROCESSED_EVENTS_TABLE,
        "FilterExpression": "song_id = :sid",
        "ExpressionAttributeValues": {":sid": {"S": song_id}},
        "ProjectionExpression": "event_id",
    }
    while True:
        resp = ddb.scan(**scan_kwargs)
        items = resp.get("Items", [])
        # Batch delete in chunks of 25 (DynamoDB limit)
        for i in range(0, len(items), 25):
            batch = items[i:i + 25]
            ddb.batch_write_item(
                RequestItems={
                    PROCESSED_EVENTS_TABLE: [
                        {"DeleteRequest": {"Key": {"event_id": item["event_id"]}}}
                        for item in batch
                    ]
                }
            )
            deleted += len(batch)
        if "LastEvaluatedKey" not in resp:
            break
        scan_kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
    return deleted


def read_play_count(ddb, song_id: str) -> int:
    out = ddb.get_item(
        TableName=PLAY_COUNTS_TABLE,
        Key={"song_id": {"S": song_id}},
    )
    item = out.get("Item")
    if not item:
        return 0
    return int(item["play_count"]["N"])


def count_dedupe_claims(ddb, song_id: str) -> int:
    """Count unique event_ids in the processed_events table for this song.

    Only meaningful for the SQS path when consumer-side dedupe is enabled.
    Uses a paginated Scan with a song_id filter.
    """
    count = 0
    scan_kwargs = {
        "TableName": PROCESSED_EVENTS_TABLE,
        "FilterExpression": "song_id = :sid",
        "ExpressionAttributeValues": {":sid": {"S": song_id}},
        "Select": "COUNT",
    }
    while True:
        resp = ddb.scan(**scan_kwargs)
        count += resp["Count"]
        if "LastEvaluatedKey" not in resp:
            break
        scan_kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
    return count


# --- SQS helpers ---


def queue_depth(sqs, queue_url: str) -> int:
    out = sqs.get_queue_attributes(
        QueueUrl=queue_url,
        AttributeNames=["ApproximateNumberOfMessages", "ApproximateNumberOfMessagesNotVisible"],
    )
    visible = int(out["Attributes"]["ApproximateNumberOfMessages"])
    in_flight = int(out["Attributes"]["ApproximateNumberOfMessagesNotVisible"])
    return visible + in_flight


def purge_queue(sqs, queue_url: str) -> None:
    """Best-effort purge. PurgeQueue has a 60s cooldown so fall back to
    a quick drain loop if it errors."""
    try:
        sqs.purge_queue(QueueUrl=queue_url)
        # Purge is async; give it a beat
        time.sleep(2)
    except sqs.exceptions.PurgeQueueInProgress:
        # Already purged within the last minute - just drain manually
        deadline = time.time() + 30
        while time.time() < deadline:
            resp = sqs.receive_message(
                QueueUrl=queue_url,
                MaxNumberOfMessages=10,
                WaitTimeSeconds=1,
            )
            msgs = resp.get("Messages", [])
            if not msgs:
                break
            sqs.delete_message_batch(
                QueueUrl=queue_url,
                Entries=[
                    {"Id": str(i), "ReceiptHandle": m["ReceiptHandle"]}
                    for i, m in enumerate(msgs)
                ],
            )


def wait_for_queue_drain(sqs, queue_url: str, timeout_s: int = DRAIN_TIMEOUT_SECONDS) -> bool:
    """Block until the queue depth hits zero or we hit the timeout.
    Returns True if the queue drained, False if we gave up."""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        depth = queue_depth(sqs, queue_url)
        print(f"  queue depth: {depth}", flush=True)
        if depth == 0:
            return True
        time.sleep(DRAIN_POLL_INTERVAL)
    return False


# --- Locust ---


def run_locust(
    locust_file: str,
    host: str,
    users: int,
    spawn_rate: int,
    duration_s: int,
    csv_prefix: str,
    song_id: str,
) -> None:
    """Run locust headless. CSV files land at <csv_prefix>_stats.csv etc."""
    env = os.environ.copy()
    env["SONG_ID"] = song_id

    cmd = [
        "locust",
        "-f", locust_file,
        "--headless",
        "-u", str(users),
        "-r", str(spawn_rate),
        "-t", f"{duration_s}s",
        "-H", host,
        "--csv", csv_prefix,
        "--only-summary",
    ]
    print(f"  $ {' '.join(cmd)}", flush=True)
    subprocess.run(cmd, env=env, check=True)


def list_bundles() -> list[str]:
    """Return existing bundle directory names sorted oldest -> newest."""
    if not os.path.isdir(RESULTS_ROOT):
        return []
    return sorted(
        d for d in os.listdir(RESULTS_ROOT)
        if os.path.isdir(os.path.join(RESULTS_ROOT, d)) and not d.startswith(".")
    )


def resolve_bundle_id(path: str, explicit: str | None) -> str:
    """Pick a bundle id for this run.

    If --run-id was passed, honor it. Otherwise reuse the latest bundle
    that already has the *other* path (but not this one) so a back-to-
    back direct + sqs invocation pairs into the same folder. Otherwise
    create a fresh timestamped bundle.
    """
    if explicit:
        return explicit
    other = "sqs" if path == "direct" else "direct"
    for b in reversed(list_bundles()):
        bundle_path = os.path.join(RESULTS_ROOT, b)
        this_exists = os.path.isdir(os.path.join(bundle_path, path))
        other_exists = os.path.isdir(os.path.join(bundle_path, other))
        if other_exists and not this_exists:
            return b
        # Otherwise (complete bundle, or already has this path) keep looking
    return dt.datetime.utcnow().strftime("%Y%m%d-%H%M%S")


def parse_locust_stats(csv_prefix: str, endpoint_name: str) -> dict:
    """Pull the row for our endpoint out of <prefix>_stats.csv."""
    import csv

    stats_file = csv_prefix + "_stats.csv"
    if not os.path.exists(stats_file):
        return {}

    with open(stats_file) as f:
        reader = csv.DictReader(f)
        for row in reader:
            if row.get("Name") == endpoint_name:
                return {
                    "request_count": int(row["Request Count"]),
                    "failure_count": int(row["Failure Count"]),
                    "median_ms": float(row["Median Response Time"]),
                    "average_ms": float(row["Average Response Time"]),
                    "p95_ms": float(row.get("95%", 0) or 0),
                    "p99_ms": float(row.get("99%", 0) or 0),
                    "max_ms": float(row["Max Response Time"]),
                    "rps": float(row["Requests/s"]),
                    "failures_per_s": float(row["Failures/s"]),
                }
    return {}


# --- Main ---


def main():
    parser = argparse.ArgumentParser(description="Experiment 1 runner")
    parser.add_argument("--path", choices=["direct", "sqs"], required=True,
                        help="Which write path to exercise")
    parser.add_argument("--users", type=int, default=200)
    parser.add_argument("--spawn-rate", type=int, default=10)
    parser.add_argument("--duration", type=int, default=60,
                        help="Locust hold duration in seconds")
    parser.add_argument("--song-id", default=SONG_ID)
    parser.add_argument("--run-id", default=None,
                        help="Bundle directory name under results/experiment-1/. "
                             "Defaults to pairing with the latest unfinished bundle, or a fresh UTC timestamp.")
    parser.add_argument("--base-url", default=None,
                        help="Override ALB DNS (otherwise read from terraform output)")
    args = parser.parse_args()

    # Discover infra endpoints
    if args.base_url:
        host = args.base_url.rstrip("/")
    else:
        try:
            host = "http://" + terraform_output("alb_dns")
        except subprocess.CalledProcessError as e:
            print("ERROR: failed to read alb_dns from terraform output", file=sys.stderr)
            print(e.stderr, file=sys.stderr)
            sys.exit(1)

    try:
        queue_url = terraform_output("sqs_queue_url")
    except subprocess.CalledProcessError:
        queue_url = None  # only required for the sqs path

    if args.path == "sqs" and not queue_url:
        print("ERROR: sqs path needs sqs_queue_url terraform output", file=sys.stderr)
        sys.exit(1)

    # Set up output directory
    bundle_id = resolve_bundle_id(args.path, args.run_id)
    out_dir = os.path.join(RESULTS_ROOT, bundle_id, args.path)
    os.makedirs(out_dir, exist_ok=True)
    csv_prefix = os.path.join(out_dir, "locust")

    # AWS clients
    ddb = boto3.client("dynamodb", region_name=REGION)
    sqs = boto3.client("sqs", region_name=REGION) if queue_url else None

    print(f"=== Experiment 1: {args.path.upper()} path ===")
    print(f"  host:       {host}")
    print(f"  song_id:    {args.song_id}")
    print(f"  users:      {args.users}")
    print(f"  spawn rate: {args.spawn_rate}/s")
    print(f"  duration:   {args.duration}s")
    print(f"  out dir:    {out_dir}")
    print()

    # 1. Reset
    print("[1/5] Resetting play_count to 0")
    reset_play_count(ddb, args.song_id)
    try:
        n = clear_dedupe_table(ddb, args.song_id)
        if n > 0:
            print(f"  cleared {n} stale dedupe entries")
    except Exception as e:
        print(f"  (dedupe table clear skipped: {e})")

    # 2. Pre-drain SQS so leftover events don't inflate the count
    if sqs and queue_url:
        print("[2/5] Purging SQS queue")
        purge_queue(sqs, queue_url)
    else:
        print("[2/5] (skipping queue purge - direct path)")

    # 3. Run Locust
    print("[3/5] Running Locust")
    started_at = time.time()
    run_locust(
        locust_file=LOCUST_FILES[args.path],
        host=host,
        users=args.users,
        spawn_rate=args.spawn_rate,
        duration_s=args.duration,
        csv_prefix=csv_prefix,
        song_id=args.song_id,
    )
    locust_finished_at = time.time()

    # 4. For SQS path, wait for the queue to drain so the count is final
    drained = True
    drain_seconds = 0.0
    if args.path == "sqs":
        print("[4/5] Waiting for SQS queue to drain")
        drain_start = time.time()
        drained = wait_for_queue_drain(sqs, queue_url)
        drain_seconds = time.time() - drain_start
        if not drained:
            print(f"  WARNING: queue did not drain within {DRAIN_TIMEOUT_SECONDS}s")
    else:
        print("[4/5] (skipping queue drain - direct path)")

    # 5. Read final count and compute accuracy
    print("[5/5] Reading final play_count")
    actual = read_play_count(ddb, args.song_id)

    locust_stats = parse_locust_stats(csv_prefix, ENDPOINT_NAMES[args.path])
    expected_successful = locust_stats.get("request_count", 0) - locust_stats.get("failure_count", 0)

    accuracy_pct = (actual / expected_successful * 100) if expected_successful else 0.0
    lost = max(expected_successful - actual, 0)

    # Dedupe reconciliation: only for sqs path, only if dedupe table has data
    dedupe_claimed = None
    dedupe_lost = None
    if args.path == "sqs":
        try:
            claimed = count_dedupe_claims(ddb, args.song_id)
            if claimed > 0:
                dedupe_claimed = claimed
                dedupe_lost = max(claimed - actual, 0)
        except Exception as e:
            print(f"  WARNING: could not read dedupe table: {e}")

    summary = {
        "path": args.path,
        "song_id": args.song_id,
        "host": host,
        "users": args.users,
        "spawn_rate": args.spawn_rate,
        "duration_s": args.duration,
        "started_at": dt.datetime.utcfromtimestamp(started_at).isoformat() + "Z",
        "locust_finished_at": dt.datetime.utcfromtimestamp(locust_finished_at).isoformat() + "Z",
        "drain_seconds": round(drain_seconds, 2),
        "drained": drained,
        "expected_successful": expected_successful,
        "actual_play_count": actual,
        "lost_updates": lost,
        "accuracy_pct": round(accuracy_pct, 4),
        "dedupe_claimed": dedupe_claimed,
        "dedupe_lost": dedupe_lost,
        "locust": locust_stats,
    }

    summary_path = os.path.join(out_dir, "summary.json")
    with open(summary_path, "w") as f:
        json.dump(summary, f, indent=2)

    print()
    print("=" * 60)
    print(f"  expected: {expected_successful}")
    print(f"  actual:   {actual}")
    print(f"  lost:     {lost}")
    print(f"  accuracy: {accuracy_pct:.2f}%")
    print(f"  rps:      {locust_stats.get('rps', 0):.1f}")
    print(f"  p99 (ms): {locust_stats.get('p99_ms', 0):.1f}")
    if dedupe_claimed is not None:
        print(f"  dedupe claimed: {dedupe_claimed}")
        print(f"  dedupe lost:    {dedupe_lost}")
    print("=" * 60)
    print(f"Results saved to {out_dir}")


if __name__ == "__main__":
    main()
