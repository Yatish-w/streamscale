"""
Experiment 2: Generate comparison charts from hot-song simulation results.

Single-bundle mode (default):
  Reads results/experiment-2/<latest-bundle>/{no-cache,cache}/summary.json
  and writes four PNGs into the same bundle directory:
    exp2_latency.png        — p50 / p99 / mean latency side-by-side
    exp2_rps.png            — achieved RPS comparison
    exp2_dynamo_rcus.png    — DynamoDB read capacity units consumed
    exp2_combined.png       — all three panels in one figure

Multi-tier mode (--multi):
  Scans ALL bundles, groups them by peak_users, and generates line charts
  showing how each metric scales across user tiers (200, 500, 1000, etc.):
    exp2_multi_latency.png   — p99 / p50 latency vs users
    exp2_multi_rps.png       — RPS vs users
    exp2_multi_rcus.png      — DynamoDB RCUs vs users
    exp2_multi_combined.png  — all three panels
  Charts are saved to results/experiment-2/ (repo-level directory).

Usage:
    python experiments/experiment-2/plot.py [--run-id <bundle-dir>]
    python experiments/experiment-2/plot.py --multi
"""

import argparse
import json
import os
import re
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

SCRIPT_DIR   = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT    = os.path.dirname(os.path.dirname(SCRIPT_DIR))
RESULTS_ROOT = os.path.join(REPO_ROOT, "results", "experiment-2")

COLORS = {"no-cache": "#C44E52", "cache": "#55A868"}
LABELS = {"no-cache": "No Cache (DynamoDB direct)", "cache": "With Redis Cache"}


# ── Bundle helpers ─────────────────────────────────────────────────────────

def list_bundles() -> list[str]:
    if not os.path.isdir(RESULTS_ROOT):
        return []
    return sorted(
        d for d in os.listdir(RESULTS_ROOT)
        if os.path.isdir(os.path.join(RESULTS_ROOT, d)) and not d.startswith(".")
    )


def latest_bundle() -> str | None:
    bundles = list_bundles()
    return bundles[-1] if bundles else None


def load_summary(bundle_dir: str, mode: str) -> dict | None:
    path = os.path.join(RESULTS_ROOT, bundle_dir, mode, "summary.json")
    if not os.path.exists(path):
        return None
    with open(path) as f:
        return json.load(f)


def infer_peak_users(bundle_dir: str, summary: dict) -> int | None:
    """Return peak_users from summary.json, or parse it from the bundle name."""
    if "peak_users" in summary:
        return int(summary["peak_users"])
    # Try to parse a trailing -NNNu suffix (e.g. 20260417-193319-200u)
    m = re.search(r"-(\d+)u$", bundle_dir)
    if m:
        return int(m.group(1))
    return None


# ── Single-bundle: print table ─────────────────────────────────────────────

def print_table(datasets: dict[str, dict]):
    print("\n" + "=" * 65)
    print("Experiment 2: Cache Performance -- Hot Song Simulation")
    print("=" * 65)

    rows = [
        ("RPS (achieved)",          lambda d: f"{d['locust'].get('rps', 0):.1f}"),
        ("p50 latency (ms)",        lambda d: f"{d['locust'].get('median_ms', 0):.0f}"),
        ("p99 latency (ms)",        lambda d: f"{d['locust'].get('p99_ms', 0):.0f}"),
        ("Mean latency (ms)",       lambda d: f"{d['locust'].get('average_ms', 0):.0f}"),
        ("DynamoDB RCUs consumed",  lambda d: f"{d['dynamo_rcus']:.1f}"),
        ("Locust cache hit rate",   lambda d: f"{d['cache_stats'].get('hit_rate', 0) * 100:.1f}%"),
        ("ElastiCache hit rate",    lambda d: f"{d['elasticache'].get('hit_rate', 0) * 100:.1f}%"
                                              if d.get('elasticache') else "n/a"),
        ("Total requests",          lambda d: f"{d['locust'].get('request_count', 0)}"),
        ("Errors",                  lambda d: f"{d['locust'].get('failure_count', 0)}"),
    ]

    col_w = 28
    header = f"  {'Metric':<30}" + "".join(f"  {LABELS[m]:>{col_w}}" for m in ["no-cache", "cache"] if m in datasets)
    print(header)
    print("  " + "-" * (len(header) - 2))

    for label, fn in rows:
        row = f"  {label:<30}"
        for mode in ["no-cache", "cache"]:
            if mode in datasets:
                try:
                    row += f"  {fn(datasets[mode]):>{col_w}}"
                except Exception:
                    row += f"  {'n/a':>{col_w}}"
        print(row)

    print("=" * 65)

    # Speedup callout
    if "no-cache" in datasets and "cache" in datasets:
        nc = datasets["no-cache"]
        ca = datasets["cache"]
        rcu_nc = nc["dynamo_rcus"]
        rcu_ca = ca["dynamo_rcus"]
        if rcu_nc > 0 and rcu_ca > 0:
            print(f"\n  RCU reduction   : {rcu_nc:.0f} -> {rcu_ca:.0f}  ({(1 - rcu_ca/rcu_nc)*100:.1f}% fewer reads)")
        p99_nc = nc["locust"].get("p99_ms", 0)
        p99_ca = ca["locust"].get("p99_ms", 0)
        if p99_nc > 0 and p99_ca > 0:
            print(f"  p99 improvement : {p99_nc:.0f} ms -> {p99_ca:.0f} ms  ({(1 - p99_ca/p99_nc)*100:.1f}% faster)")

    # Invalidation test result
    inv = datasets.get("cache", {}).get("invalidation_test", {})
    if inv:
        ok = inv.get("invalidated_correctly") and inv.get("rewarm_correctly")
        print(f"\n  Cache invalidation (PUT -> stale eviction): {'PASS OK' if ok else 'FAIL FAIL'}")
        print(f"    pre-PUT  X-Cache: {inv.get('pre_put', {}).get('x_cache', 'n/a')}")
        print(f"    1st GET  X-Cache: {inv.get('post_get1', {}).get('x_cache', 'n/a')}  title: {inv.get('post_get1', {}).get('title', 'n/a')[:50]!r}")
        print(f"    2nd GET  X-Cache: {inv.get('post_get2', {}).get('x_cache', 'n/a')}")

    print()


def _save(fig, out_dir: str, name: str):
    path = os.path.join(out_dir, name)
    fig.savefig(path, dpi=150, bbox_inches="tight")
    plt.close(fig)
    print(f"  Saved {name}")


# ── Single-bundle charts ───────────────────────────────────────────────────

def plot_combined(datasets: dict[str, dict], out_dir: str):
    modes     = [m for m in ["no-cache", "cache"] if m in datasets]
    x         = np.arange(len(modes))
    bar_w     = 0.5
    colors    = [COLORS[m] for m in modes]
    xlabels   = [LABELS[m] for m in modes]

    fig, axes = plt.subplots(1, 3, figsize=(15, 5))
    fig.suptitle("Experiment 2: Cache Performance -- Hot Song Simulation", fontsize=13)

    # Panel 1: Latency
    ax = axes[0]
    p99s   = [datasets[m]["locust"].get("p99_ms", 0)    for m in modes]
    p50s   = [datasets[m]["locust"].get("median_ms", 0) for m in modes]
    means  = [datasets[m]["locust"].get("average_ms", 0) for m in modes]
    w = 0.2
    ax.bar(x - w,   p99s,  width=w, color=colors, alpha=0.9, label="p99",  edgecolor="black")
    ax.bar(x,       means, width=w, color=colors, alpha=0.6, label="mean", edgecolor="black")
    ax.bar(x + w,   p50s,  width=w, color=colors, alpha=0.35,label="p50",  edgecolor="black")
    ax.set_xticks(x); ax.set_xticklabels(xlabels, fontsize=8)
    ax.set_ylabel("Latency (ms)")
    ax.set_title("Latency (p99 / mean / p50)")
    ax.legend(fontsize=8)
    ax.grid(axis="y", alpha=0.3)

    # Panel 2: RPS
    ax = axes[1]
    rps_vals = [datasets[m]["locust"].get("rps", 0) for m in modes]
    bars = ax.bar(x, rps_vals, color=colors, width=bar_w, edgecolor="black")
    ax.bar_label(bars, fmt="%.1f", padding=3)
    ax.set_xticks(x); ax.set_xticklabels(xlabels, fontsize=8)
    ax.set_ylabel("Requests / second")
    ax.set_title("Throughput (RPS)")
    ax.grid(axis="y", alpha=0.3)

    # Panel 3: DynamoDB RCUs
    ax = axes[2]
    rcus = [datasets[m]["dynamo_rcus"] for m in modes]
    bars = ax.bar(x, rcus, color=colors, width=bar_w, edgecolor="black")
    ax.bar_label(bars, fmt="%.0f RCU", padding=3)
    ax.set_xticks(x); ax.set_xticklabels(xlabels, fontsize=8)
    ax.set_ylabel("Read Capacity Units (sum)")
    ax.set_title("DynamoDB RCUs Consumed")
    ax.grid(axis="y", alpha=0.3)

    plt.tight_layout()
    _save(fig, out_dir, "exp2_combined.png")


def plot_individual(datasets: dict[str, dict], out_dir: str):
    modes   = [m for m in ["no-cache", "cache"] if m in datasets]
    x       = np.arange(len(modes))
    colors  = [COLORS[m] for m in modes]
    xlabels = [LABELS[m] for m in modes]
    bar_w   = 0.4

    # Latency
    fig, ax = plt.subplots(figsize=(8, 5))
    p99s  = [datasets[m]["locust"].get("p99_ms", 0)    for m in modes]
    p50s  = [datasets[m]["locust"].get("median_ms", 0) for m in modes]
    means = [datasets[m]["locust"].get("average_ms", 0) for m in modes]
    w = 0.15
    ax.bar(x - w,  p99s,  width=w, color=colors, alpha=0.9, label="p99",  edgecolor="black")
    ax.bar(x,      means, width=w, color=colors, alpha=0.6, label="mean", edgecolor="black")
    ax.bar(x + w,  p50s,  width=w, color=colors, alpha=0.35,label="p50",  edgecolor="black")
    ax.set_xticks(x); ax.set_xticklabels(xlabels)
    ax.set_ylabel("Latency (ms)")
    ax.set_title("Experiment 2: Latency With vs Without Cache")
    ax.legend(); ax.grid(axis="y", alpha=0.3)
    plt.tight_layout()
    _save(fig, out_dir, "exp2_latency.png")

    # RPS
    fig, ax = plt.subplots(figsize=(7, 5))
    rps_vals = [datasets[m]["locust"].get("rps", 0) for m in modes]
    bars = ax.bar(x, rps_vals, color=colors, width=bar_w, edgecolor="black")
    ax.bar_label(bars, fmt="%.1f rps", padding=4)
    ax.set_xticks(x); ax.set_xticklabels(xlabels)
    ax.set_ylabel("Requests / second")
    ax.set_title("Experiment 2: Throughput With vs Without Cache")
    ax.grid(axis="y", alpha=0.3)
    plt.tight_layout()
    _save(fig, out_dir, "exp2_rps.png")

    # DynamoDB RCUs
    fig, ax = plt.subplots(figsize=(7, 5))
    rcus = [datasets[m]["dynamo_rcus"] for m in modes]
    bars = ax.bar(x, rcus, color=colors, width=bar_w, edgecolor="black")
    ax.bar_label(bars, fmt="%.0f RCU", padding=4)
    ax.set_xticks(x); ax.set_xticklabels(xlabels)
    ax.set_ylabel("Read Capacity Units (sum)")
    ax.set_title("Experiment 2: DynamoDB RCUs With vs Without Cache")
    ax.grid(axis="y", alpha=0.3)
    plt.tight_layout()
    _save(fig, out_dir, "exp2_dynamo_rcus.png")


# ── Multi-tier: load all bundles ───────────────────────────────────────────

def load_multi_tiers() -> list[dict]:
    """
    Return a list of tier dicts sorted by peak_users:
      {"users": int, "no-cache": summary_dict, "cache": summary_dict}
    Only includes tiers where at least one mode has a summary.json.
    """
    tiers: dict[int, dict] = {}

    for bundle in list_bundles():
        for mode in ["no-cache", "cache"]:
            s = load_summary(bundle, mode)
            if s is None:
                continue
            users = infer_peak_users(bundle, s)
            if users is None:
                continue
            if users not in tiers:
                tiers[users] = {"users": users}
            # Prefer the most recent bundle for each (users, mode) pair
            tiers[users][mode] = s

    return sorted(tiers.values(), key=lambda t: t["users"])


# ── Multi-tier charts ──────────────────────────────────────────────────────

def plot_multi_combined(tiers: list[dict], out_dir: str):
    user_levels = [t["users"] for t in tiers]
    x = np.arange(len(user_levels))

    fig, axes = plt.subplots(1, 3, figsize=(16, 5))
    fig.suptitle("Experiment 2: Cache Performance Across Load Tiers", fontsize=13)

    for mode in ["no-cache", "cache"]:
        color = COLORS[mode]
        label = LABELS[mode]
        mask  = [mode in t for t in tiers]
        xi    = [xi for xi, ok in zip(x, mask) if ok]
        ts    = [t for t, ok in zip(tiers, mask) if ok]
        xl    = [user_levels[i] for i in xi]

        # Panel 1: p99 latency
        p99s = [t[mode]["locust"].get("p99_ms", 0) for t in ts]
        p50s = [t[mode]["locust"].get("median_ms", 0) for t in ts]
        axes[0].plot(xl, p99s, "o-", color=color, label=f"{label} p99", linewidth=2)
        axes[0].plot(xl, p50s, "s--", color=color, label=f"{label} p50", linewidth=1.5, alpha=0.7)

        # Panel 2: RPS
        rps_vals = [t[mode]["locust"].get("rps", 0) for t in ts]
        axes[1].plot(xl, rps_vals, "o-", color=color, label=label, linewidth=2)
        for xi_val, rps_val in zip(xl, rps_vals):
            axes[1].annotate(f"{rps_val:.0f}", (xi_val, rps_val),
                             textcoords="offset points", xytext=(0, 6), ha="center", fontsize=8)

        # Panel 3: DynamoDB RCUs
        rcus = [t[mode]["dynamo_rcus"] for t in ts]
        axes[2].plot(xl, rcus, "o-", color=color, label=label, linewidth=2)
        for xi_val, rcu_val in zip(xl, rcus):
            axes[2].annotate(f"{rcu_val:.0f}", (xi_val, rcu_val),
                             textcoords="offset points", xytext=(0, 6), ha="center", fontsize=8)

    axes[0].set_xlabel("Peak Users"); axes[0].set_ylabel("Latency (ms)")
    axes[0].set_title("Latency (p99 / p50) vs Load")
    axes[0].set_xticks(user_levels); axes[0].legend(fontsize=7); axes[0].grid(alpha=0.3)

    axes[1].set_xlabel("Peak Users"); axes[1].set_ylabel("Requests / second")
    axes[1].set_title("Throughput (RPS) vs Load")
    axes[1].set_xticks(user_levels); axes[1].legend(fontsize=8); axes[1].grid(alpha=0.3)

    axes[2].set_xlabel("Peak Users"); axes[2].set_ylabel("Read Capacity Units (sum)")
    axes[2].set_title("DynamoDB RCUs vs Load")
    axes[2].set_xticks(user_levels); axes[2].legend(fontsize=8); axes[2].grid(alpha=0.3)

    plt.tight_layout()
    _save(fig, out_dir, "exp2_multi_combined.png")


def plot_multi_individual(tiers: list[dict], out_dir: str):
    user_levels = [t["users"] for t in tiers]

    # p99 latency
    fig, ax = plt.subplots(figsize=(8, 5))
    for mode in ["no-cache", "cache"]:
        ts   = [t for t in tiers if mode in t]
        xl   = [t["users"] for t in ts]
        p99s = [t[mode]["locust"].get("p99_ms", 0) for t in ts]
        p50s = [t[mode]["locust"].get("median_ms", 0) for t in ts]
        ax.plot(xl, p99s, "o-",  color=COLORS[mode], label=f"{LABELS[mode]} p99", linewidth=2)
        ax.plot(xl, p50s, "s--", color=COLORS[mode], label=f"{LABELS[mode]} p50", linewidth=1.5, alpha=0.7)
    ax.set_xlabel("Peak Users"); ax.set_ylabel("Latency (ms)")
    ax.set_title("Experiment 2: Latency vs Load Tier")
    ax.set_xticks(user_levels); ax.legend(); ax.grid(alpha=0.3)
    plt.tight_layout()
    _save(fig, out_dir, "exp2_multi_latency.png")

    # RPS
    fig, ax = plt.subplots(figsize=(8, 5))
    for mode in ["no-cache", "cache"]:
        ts       = [t for t in tiers if mode in t]
        xl       = [t["users"] for t in ts]
        rps_vals = [t[mode]["locust"].get("rps", 0) for t in ts]
        ax.plot(xl, rps_vals, "o-", color=COLORS[mode], label=LABELS[mode], linewidth=2, marker="o")
        for x_val, rps_val in zip(xl, rps_vals):
            ax.annotate(f"{rps_val:.0f}", (x_val, rps_val),
                        textcoords="offset points", xytext=(0, 8), ha="center", fontsize=9)
    ax.set_xlabel("Peak Users"); ax.set_ylabel("Requests / second")
    ax.set_title("Experiment 2: Throughput vs Load Tier")
    ax.set_xticks(user_levels); ax.legend(); ax.grid(alpha=0.3)
    plt.tight_layout()
    _save(fig, out_dir, "exp2_multi_rps.png")

    # DynamoDB RCUs
    fig, ax = plt.subplots(figsize=(8, 5))
    for mode in ["no-cache", "cache"]:
        ts   = [t for t in tiers if mode in t]
        xl   = [t["users"] for t in ts]
        rcus = [t[mode]["dynamo_rcus"] for t in ts]
        ax.plot(xl, rcus, "o-", color=COLORS[mode], label=LABELS[mode], linewidth=2, marker="o")
        for x_val, rcu_val in zip(xl, rcus):
            ax.annotate(f"{rcu_val:.0f}", (x_val, rcu_val),
                        textcoords="offset points", xytext=(0, 8), ha="center", fontsize=9)
    ax.set_xlabel("Peak Users"); ax.set_ylabel("Read Capacity Units (sum)")
    ax.set_title("Experiment 2: DynamoDB RCUs vs Load Tier")
    ax.set_xticks(user_levels); ax.legend(); ax.grid(alpha=0.3)
    plt.tight_layout()
    _save(fig, out_dir, "exp2_multi_rcus.png")


# ── Entry point ────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Plot Experiment 2 results")
    parser.add_argument("--run-id", default=None,
                        help="Bundle directory under results/experiment-2/ (default: latest)")
    parser.add_argument("--multi", action="store_true",
                        help="Generate multi-tier line charts across all load levels")
    args = parser.parse_args()

    if args.multi:
        tiers = load_multi_tiers()
        if not tiers:
            print("No multi-tier data found. Run runner.py --users 200 / 500 / 1000 first.")
            sys.exit(1)
        print(f"Found {len(tiers)} load tier(s): {[t['users'] for t in tiers]} users")
        out_dir = RESULTS_ROOT
        os.makedirs(out_dir, exist_ok=True)
        print("Generating multi-tier charts...")
        plot_multi_combined(tiers, out_dir)
        plot_multi_individual(tiers, out_dir)
        print(f"\nAll multi-tier charts saved to {out_dir}/")
        return

    # Single-bundle mode
    bundle_id = args.run_id or latest_bundle()
    if not bundle_id:
        print("No experiment-2 results found. Run runner.py first.")
        sys.exit(1)

    print(f"Loading bundle: {bundle_id}")
    datasets: dict[str, dict] = {}
    for mode in ["no-cache", "cache"]:
        data = load_summary(bundle_id, mode)
        if data is None:
            print(f"  [skip] {mode}/summary.json not found")
        else:
            datasets[mode] = data
            print(f"  [ok]   {mode}/summary.json loaded")

    if not datasets:
        print("No data to plot.")
        sys.exit(1)

    out_dir = os.path.join(RESULTS_ROOT, bundle_id)
    os.makedirs(out_dir, exist_ok=True)

    print_table(datasets)
    print("Generating charts...")
    plot_combined(datasets, out_dir)
    plot_individual(datasets, out_dir)
    print(f"\nAll charts saved to {out_dir}/")


if __name__ == "__main__":
    main()
