"""
Experiment 3 — run_all.py
Runs 6 Locust tests: 200, 500, 1000 users x Scale=1 and Scale=3
Results saved to ../../results/experiment3/
"""

import subprocess
import time
import os
import sys

ALB_HOST    = "http://streamscale-alb-810411034.us-east-1.elb.amazonaws.com"
CLUSTER     = "streamscale"
REGION      = "us-east-1"
SERVICES    = ["catalog-service", "stream-service"]
RESULTS_DIR = "../../results/experiment3"
LOCUST_FILE = "locust.py"
RUN_TIME    = "5m"
SPAWN_RATE  = 10   # faster spawn for larger user counts

USER_COUNTS  = [200, 500, 1000]
SCALE_COUNTS = [1, 3]

os.makedirs(RESULTS_DIR, exist_ok=True)


def run_cmd(cmd, description):
    print(f"\n>>> {description}")
    print(f"    {' '.join(cmd)}")
    result = subprocess.run(cmd, capture_output=False, text=True)
    if result.returncode != 0:
        print(f"ERROR: command failed with exit code {result.returncode}")
        sys.exit(1)


def scale_ecs(desired_count):
    print(f"\n{'='*60}")
    print(f"  Scaling ECS services to desired_count={desired_count}")
    print(f"{'='*60}")
    for service in SERVICES:
        run_cmd([
            "aws", "ecs", "update-service",
            "--cluster", CLUSTER,
            "--service", service,
            "--desired-count", str(desired_count),
            "--region", REGION
        ], f"Scaling {service} to {desired_count}")

    print(f"\n>>> Waiting for services to stabilize...")
    run_cmd([
        "aws", "ecs", "wait", "services-stable",
        "--cluster", CLUSTER,
        "--services"] + SERVICES + [
        "--region", REGION
    ], "Waiting for ECS stable")
    print(f"    Services stable at desired_count={desired_count}")


def run_locust(users, scale):
    csv_prefix = f"{RESULTS_DIR}/scale{scale}_users{users}"
    print(f"\n{'='*60}")
    print(f"  Running Locust: {users} users | Scale={scale}")
    print(f"  Output: {csv_prefix}_stats.csv")
    print(f"{'='*60}")

    run_cmd([
        "locust",
        "-f", LOCUST_FILE,
        "--headless",
        "--users", str(users),
        "--spawn-rate", str(SPAWN_RATE),
        "--run-time", RUN_TIME,
        "--host", ALB_HOST,
        "--csv", csv_prefix,
        "--csv-full-history"
    ], f"Locust run: {users} users, scale={scale}")

    print(f"    Done — sleeping 30s before next run...")
    time.sleep(30)   # let the system settle between runs


def main():
    print("\n" + "="*60)
    print("  Experiment 3 — Throughput Scaling")
    print(f"  User counts : {USER_COUNTS}")
    print(f"  Scale counts: {SCALE_COUNTS}")
    print(f"  Total runs  : {len(USER_COUNTS) * len(SCALE_COUNTS)}")
    print(f"  Results dir : {RESULTS_DIR}")
    print("="*60)

    for scale in SCALE_COUNTS:
        scale_ecs(scale)
        for users in USER_COUNTS:
            run_locust(users, scale)

    print("\n" + "="*60)
    print("  All 6 runs complete!")
    print(f"  Results saved to: {RESULTS_DIR}")
    print("="*60)


if __name__ == "__main__":
    main()