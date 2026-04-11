"""
Generate Experiment 1 comparison charts from runner.py output.

Reads summary.json from one direct-path run and one sqs-path run, then
emits four side-by-side bar charts:

  - expected vs actual play count   -> the headline accuracy result
  - accuracy %                       -> same story, normalized
  - p99 latency                      -> the cost the SQS path pays
  - failure rate                     -> sanity check on error budget

Usage:

    # Auto-pick the latest run under each path
    python plot.py

    # Or pin specific runs
    python plot.py --direct-run 20260411-130500 --sqs-run 20260411-131200

Charts land in results/experiment-1/ alongside the per-run summaries.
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


def latest_run(path: str) -> str | None:
    base = os.path.join(RESULTS_ROOT, path)
    if not os.path.isdir(base):
        return None
    runs = sorted(d for d in os.listdir(base) if os.path.isdir(os.path.join(base, d)))
    return runs[-1] if runs else None


def load_summary(path: str, run_id: str) -> dict:
    summary_path = os.path.join(RESULTS_ROOT, path, run_id, "summary.json")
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


def main():
    parser = argparse.ArgumentParser(description="Plot Experiment 1 comparison charts")
    parser.add_argument("--direct-run", default=None, help="Run id under results/experiment-1/direct/")
    parser.add_argument("--sqs-run", default=None, help="Run id under results/experiment-1/sqs/")
    args = parser.parse_args()

    direct_run = args.direct_run or latest_run("direct")
    sqs_run = args.sqs_run or latest_run("sqs")

    if not direct_run:
        print("ERROR: no direct run found under results/experiment-1/direct/", file=sys.stderr)
        sys.exit(1)
    if not sqs_run:
        print("ERROR: no sqs run found under results/experiment-1/sqs/", file=sys.stderr)
        sys.exit(1)

    print(f"direct run: {direct_run}")
    print(f"sqs run:    {sqs_run}")

    direct = load_summary("direct", direct_run)
    sqs = load_summary("sqs", sqs_run)

    os.makedirs(RESULTS_ROOT, exist_ok=True)

    plot_expected_vs_actual(direct, sqs, os.path.join(RESULTS_ROOT, "exp1_expected_vs_actual.png"))
    plot_accuracy(direct, sqs, os.path.join(RESULTS_ROOT, "exp1_accuracy.png"))
    plot_p99(direct, sqs, os.path.join(RESULTS_ROOT, "exp1_p99_latency.png"))
    plot_failure_rate(direct, sqs, os.path.join(RESULTS_ROOT, "exp1_failure_rate.png"))


if __name__ == "__main__":
    main()
