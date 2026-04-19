"""
Generate Experiment 1 comparison charts from runner.py output.

Each "bundle" lives at results/experiment-1/<bundle-id>/ and contains:
    direct/summary.json + locust CSVs
    sqs/summary.json    + locust CSVs

This script picks the most recent bundle that has both direct/ and sqs/
populated, reads both summaries, and emits four side-by-side bar charts
into the bundle dir alongside the raw data:

  - expected vs actual play count   -> the headline accuracy result
  - accuracy %                       -> same story, normalized
  - p99 latency                      -> the cost the SQS path pays
  - failure rate                     -> sanity check on error budget

Usage:

    # Auto-pick the latest complete bundle
    python plot.py

    # Or pin a specific bundle
    python plot.py --bundle 20260411-220330
"""

import argparse
import json
import os
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt


SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
EXPERIMENTS_DIR = os.path.dirname(SCRIPT_DIR)
REPO_ROOT = os.path.dirname(EXPERIMENTS_DIR)
RESULTS_ROOT = os.path.join(REPO_ROOT, "results", "experiment-1")


def list_bundles() -> list[str]:
    if not os.path.isdir(RESULTS_ROOT):
        return []
    return sorted(
        d for d in os.listdir(RESULTS_ROOT)
        if os.path.isdir(os.path.join(RESULTS_ROOT, d)) and not d.startswith(".")
    )


def latest_complete_bundle() -> str | None:
    """Return the newest bundle id that has both direct/ and sqs/ summaries."""
    for b in reversed(list_bundles()):
        bp = os.path.join(RESULTS_ROOT, b)
        if (
            os.path.isfile(os.path.join(bp, "direct", "summary.json"))
            and os.path.isfile(os.path.join(bp, "sqs", "summary.json"))
        ):
            return b
    return None


def load_summary(bundle_id: str, path: str) -> dict:
    summary_path = os.path.join(RESULTS_ROOT, bundle_id, path, "summary.json")
    with open(summary_path) as f:
        return json.load(f)


def two_bar(ax, direct_val, sqs_val, ylabel, title, fmt="{:.0f}"):
    labels = ["direct (RMW)", "sqs (buffered)"]
    values = [direct_val, sqs_val]
    colors = ["#C44E52", "#4C72B0"]
    bars = ax.bar(labels, values, color=colors, edgecolor="black")
    ax.set_ylabel(ylabel)
    ax.set_title(title)
    for bar, val in zip(bars, values):
        ax.text(
            bar.get_x() + bar.get_width() / 2,
            bar.get_height(),
            fmt.format(val),
            ha="center",
            va="bottom",
            fontsize=10,
        )
    # Pad the top so labels don't get clipped
    top = max(values) if max(values) > 0 else 1
    ax.set_ylim(0, top * 1.15)


def plot_expected_vs_actual(direct: dict, sqs: dict, out_path: str) -> None:
    fig, ax = plt.subplots(figsize=(8, 5))
    x = [0, 1]
    width = 0.35

    expected = [direct["expected_successful"], sqs["expected_successful"]]
    actual = [direct["actual_play_count"], sqs["actual_play_count"]]

    ax.bar([i - width / 2 for i in x], expected, width, label="expected (Locust)", color="#999999", edgecolor="black")
    ax.bar([i + width / 2 for i in x], actual, width, label="actual (DynamoDB)", color="#4C72B0", edgecolor="black")

    ax.set_xticks(x)
    ax.set_xticklabels(["direct (RMW)", "sqs (buffered)"])
    ax.set_ylabel("play_count")
    ax.set_title("Experiment 1: expected vs actual play count")
    ax.legend()

    for i, (e, a) in enumerate(zip(expected, actual)):
        ax.text(i - width / 2, e, str(e), ha="center", va="bottom", fontsize=9)
        ax.text(i + width / 2, a, str(a), ha="center", va="bottom", fontsize=9)

    plt.tight_layout()
    plt.savefig(out_path, dpi=150)
    plt.close(fig)
    print(f"  saved {os.path.basename(out_path)}")


def plot_accuracy(direct: dict, sqs: dict, out_path: str) -> None:
    fig, ax = plt.subplots(figsize=(6, 5))
    two_bar(ax, direct["accuracy_pct"], sqs["accuracy_pct"], "accuracy (%)",
            "Experiment 1: count accuracy", fmt="{:.2f}%")
    ax.set_ylim(0, 110)
    plt.tight_layout()
    plt.savefig(out_path, dpi=150)
    plt.close(fig)
    print(f"  saved {os.path.basename(out_path)}")


def plot_p99(direct: dict, sqs: dict, out_path: str) -> None:
    fig, ax = plt.subplots(figsize=(6, 5))
    two_bar(
        ax,
        direct.get("locust", {}).get("p99_ms", 0),
        sqs.get("locust", {}).get("p99_ms", 0),
        "p99 latency (ms)",
        "Experiment 1: p99 latency",
        fmt="{:.0f} ms",
    )
    plt.tight_layout()
    plt.savefig(out_path, dpi=150)
    plt.close(fig)
    print(f"  saved {os.path.basename(out_path)}")


def plot_failure_rate(direct: dict, sqs: dict, out_path: str) -> None:
    def fail_pct(s):
        loc = s.get("locust", {})
        total = loc.get("request_count", 0)
        fail = loc.get("failure_count", 0)
        return (fail / total * 100) if total else 0.0

    fig, ax = plt.subplots(figsize=(6, 5))
    two_bar(ax, fail_pct(direct), fail_pct(sqs), "failure rate (%)",
            "Experiment 1: HTTP failure rate", fmt="{:.2f}%")
    plt.tight_layout()
    plt.savefig(out_path, dpi=150)
    plt.close(fig)
    print(f"  saved {os.path.basename(out_path)}")


def plot_dedupe_reconciliation(direct: dict, sqs: dict, out_path: str) -> None:
    """3-bar chart: expected vs claimed (dedupe table) vs actual (play_count).

    Only generated when dedupe data exists in the SQS summary.
    Shows the gap between events claimed in the dedupe table and events
    actually counted, which represents data lost to timeout issues.
    """
    claimed = sqs.get("dedupe_claimed")
    if claimed is None:
        print("  (skipping dedupe chart - no dedupe data in this bundle)")
        return

    fig, ax = plt.subplots(figsize=(8, 5))

    labels = ["expected\n(Locust)", "claimed\n(dedupe table)", "actual\n(play_count)"]
    values = [sqs["expected_successful"], claimed, sqs["actual_play_count"]]
    colors = ["#999999", "#55A868", "#4C72B0"]

    bars = ax.bar(labels, values, color=colors, edgecolor="black")
    ax.set_ylabel("count")
    ax.set_title("Experiment 1: SQS dedupe reconciliation")

    for bar, val in zip(bars, values):
        ax.text(
            bar.get_x() + bar.get_width() / 2,
            bar.get_height(),
            str(val),
            ha="center",
            va="bottom",
            fontsize=10,
        )

    lost = sqs.get("dedupe_lost", 0)
    ax.text(0.95, 0.95, f"lost to timeout: {lost}",
            transform=ax.transAxes, ha="right", va="top",
            fontsize=11, color="#C44E52", fontweight="bold")

    top = max(values) if max(values) > 0 else 1
    ax.set_ylim(0, top * 1.15)

    plt.tight_layout()
    plt.savefig(out_path, dpi=150)
    plt.close(fig)
    print(f"  saved {os.path.basename(out_path)}")


def main():
    parser = argparse.ArgumentParser(description="Plot Experiment 1 comparison charts")
    parser.add_argument("--bundle", default=None,
                        help="Bundle id under results/experiment-1/. Defaults to latest complete bundle.")
    args = parser.parse_args()

    bundle_id = args.bundle or latest_complete_bundle()
    if not bundle_id:
        print("ERROR: no complete bundle (direct/ + sqs/) found under results/experiment-1/", file=sys.stderr)
        sys.exit(1)

    bundle_dir = os.path.join(RESULTS_ROOT, bundle_id)
    print(f"bundle: {bundle_id}")

    direct = load_summary(bundle_id, "direct")
    sqs = load_summary(bundle_id, "sqs")

    plot_expected_vs_actual(direct, sqs, os.path.join(bundle_dir, "exp1_expected_vs_actual.png"))
    plot_accuracy(direct, sqs, os.path.join(bundle_dir, "exp1_accuracy.png"))
    plot_p99(direct, sqs, os.path.join(bundle_dir, "exp1_p99_latency.png"))
    plot_failure_rate(direct, sqs, os.path.join(bundle_dir, "exp1_failure_rate.png"))
    plot_dedupe_reconciliation(direct, sqs, os.path.join(bundle_dir, "exp1_dedupe_reconciliation.png"))


if __name__ == "__main__":
    main()
