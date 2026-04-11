"""
Generate charts from preliminary experiment results.

Usage:
  python plot_results.py
"""

import json
import os
import matplotlib.pyplot as plt
import matplotlib
matplotlib.use("Agg")

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(SCRIPT_DIR)
RESULTS_DIR = os.path.join(REPO_ROOT, "results", "preliminary")
RESULTS_FILE = os.path.join(RESULTS_DIR, "preliminary_results.json")


def load_results():
    with open(RESULTS_FILE) as f:
        return json.load(f)


def plot_exp1_latency_baseline(data):
    """Bar chart of mean latency per endpoint with error bars."""
    endpoints = list(data.keys())
    means = [__import__("statistics").mean(data[e]) for e in endpoints]
    stdevs = [
        __import__("statistics").stdev(data[e]) if len(data[e]) >= 2 else 0
        for e in endpoints
    ]

    fig, ax = plt.subplots(figsize=(10, 5))
    bars = ax.barh(endpoints, means, xerr=stdevs, capsize=5, color="#4C72B0", edgecolor="black")
    ax.set_xlabel("Latency (ms)")
    ax.set_title("Experiment 1: Endpoint Latency Baseline (20 sequential requests)")
    ax.bar_label(bars, fmt="%.1f ms", padding=5)
    plt.tight_layout()
    plt.savefig(os.path.join(RESULTS_DIR, "exp1_latency_baseline.png"), dpi=150)
    plt.close()
    print("  Saved exp1_latency_baseline.png")


def plot_exp2_cache(data):
    """Side-by-side: hit/miss counts + latency comparison."""
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(10, 4))

    # Pie chart of hits vs misses
    labels = ["Cache HIT", "Cache MISS"]
    sizes = [data["hits"], data["misses"]]
    colors = ["#55A868", "#C44E52"]
    # Handle case where one is 0
    if sizes[1] == 0:
        ax1.bar(labels, sizes, color=colors, edgecolor="black")
        ax1.set_ylabel("Count")
    else:
        ax1.pie(sizes, labels=labels, colors=colors, autopct="%1.0f%%", startangle=90)
    ax1.set_title("Cache Hit/Miss Ratio")

    # Latency comparison
    latency_data = []
    latency_labels = []
    if data["hit_latencies"]:
        latency_data.append(data["hit_latencies"])
        latency_labels.append("Cache HIT")
    if data["miss_latencies"]:
        latency_data.append(data["miss_latencies"])
        latency_labels.append("Cache MISS")

    if latency_data:
        bp = ax2.boxplot(latency_data, labels=latency_labels, patch_artist=True)
        colors_box = ["#55A868", "#C44E52"]
        for patch, color in zip(bp["boxes"], colors_box):
            patch.set_facecolor(color)
        ax2.set_ylabel("Latency (ms)")
        ax2.set_title("Cache HIT vs MISS Latency")

    plt.suptitle("Experiment 2: Cache Verification", fontsize=13)
    plt.tight_layout()
    plt.savefig(os.path.join(RESULTS_DIR, "exp2_cache_verification.png"), dpi=150)
    plt.close()
    print("  Saved exp2_cache_verification.png")


def plot_exp3_sqs(data):
    """Bar chart: events sent vs processed + enqueue latency."""
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(10, 4))

    # Sent vs processed
    categories = ["Sent to SQS", "Processed by Consumer"]
    values = [data["events_sent"], data["events_processed"]]
    colors = ["#4C72B0", "#55A868"]
    bars = ax1.bar(categories, values, color=colors, edgecolor="black")
    ax1.set_ylabel("Count")
    ax1.set_title("SQS Event Delivery")
    ax1.bar_label(bars)
    ax1.set_ylim(0, max(values) * 1.3)

    # Enqueue latency
    lats = data["send_latencies"]
    ax2.plot(range(1, len(lats) + 1), lats, marker="o", color="#4C72B0")
    ax2.axhline(y=__import__("statistics").mean(lats), color="red", linestyle="--", label=f"mean={__import__('statistics').mean(lats):.1f} ms")
    ax2.set_xlabel("Request #")
    ax2.set_ylabel("Latency (ms)")
    ax2.set_title("SQS Enqueue Latency")
    ax2.legend()

    plt.suptitle("Experiment 3: SQS End-to-End Flow", fontsize=13)
    plt.tight_layout()
    plt.savefig(os.path.join(RESULTS_DIR, "exp3_sqs_e2e.png"), dpi=150)
    plt.close()
    print("  Saved exp3_sqs_e2e.png")


def plot_exp4_concurrency(data):
    """Histogram of concurrent request latencies."""
    fig, ax = plt.subplots(figsize=(8, 4))

    lats = data["latencies"]
    ax.hist(lats, bins=20, color="#4C72B0", edgecolor="black", alpha=0.8)
    mean_lat = __import__("statistics").mean(lats)
    ax.axvline(x=mean_lat, color="red", linestyle="--", label=f"mean={mean_lat:.1f} ms")
    ax.set_xlabel("Latency (ms)")
    ax.set_ylabel("Frequency")
    ax.set_title(
        f"Experiment 4: Concurrent Smoke Test\n"
        f"({data['total_requests']} requests, {data['throughput_rps']:.1f} req/s, {data['errors']} errors)"
    )
    ax.legend()
    plt.tight_layout()
    plt.savefig(os.path.join(RESULTS_DIR, "exp4_concurrency_smoke.png"), dpi=150)
    plt.close()
    print("  Saved exp4_concurrency_smoke.png")


def main():
    results = load_results()
    print("Generating charts...")

    if "exp1" in results:
        plot_exp1_latency_baseline(results["exp1"])
    if "exp2" in results:
        plot_exp2_cache(results["exp2"])
    if "exp3" in results:
        plot_exp3_sqs(results["exp3"])
    if "exp4" in results:
        plot_exp4_concurrency(results["exp4"])

    print(f"\nAll charts saved to {RESULTS_DIR}/")


if __name__ == "__main__":
    main()
