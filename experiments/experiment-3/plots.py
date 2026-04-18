"""
Experiment 3 — plots.py
Generates comparison plots for all 6 runs:
200, 500, 1000 users x Scale=1 and Scale=3
"""

import pandas as pd
import matplotlib.pyplot as plt
import matplotlib.ticker as ticker
import numpy as np
import os

plt.rcParams['figure.dpi'] = 150
plt.rcParams['font.size'] = 11

RESULTS_DIR = "../../results/experiment3"
OUT_DIR     = "../../results/experiment3"
os.makedirs(OUT_DIR, exist_ok=True)

USER_COUNTS  = [200, 500, 1000]
SCALE_COUNTS = [1, 3]
COLORS       = {1: 'steelblue', 3: 'darkorange'}
MARKERS      = {200: 'o', 500: 's', 1000: '^'}


# ── Loaders ───────────────────────────────────────────────────────────────────
def load_stats(scale, users):
    path = f"{RESULTS_DIR}/scale{scale}_users{users}_stats.csv"
    return pd.read_csv(path)

def load_history(scale, users):
    path = f"{RESULTS_DIR}/scale{scale}_users{users}_stats_history.csv"
    df = pd.read_csv(path)
    df['Timestamp'] = pd.to_datetime(df['Timestamp'], unit='s')
    df['elapsed'] = (df['Timestamp'] - df['Timestamp'].min()).dt.total_seconds()
    return df

def get_agg(df):
    return df[df['Name'] == 'Aggregated'].iloc[0]

def get_endpoint(df, name):
    row = df[df['Name'] == name]
    return None if row.empty else row.iloc[0]

# Load everything
stats   = {(s, u): load_stats(s, u)   for s in SCALE_COUNTS for u in USER_COUNTS}
history = {(s, u): load_history(s, u) for s in SCALE_COUNTS for u in USER_COUNTS}
aggs    = {(s, u): get_agg(stats[(s, u)]) for s in SCALE_COUNTS for u in USER_COUNTS}


# ─────────────────────────────────────────────────────────────────────────────
# FIGURE 1 — RPS over time (2 rows x 3 cols: scale x users)
# ─────────────────────────────────────────────────────────────────────────────
fig, axes = plt.subplots(2, 3, figsize=(16, 8), sharey=False)
fig.suptitle('Figure 1: RPS Over Time — Scale=1 vs Scale=3', fontweight='bold', fontsize=13)

for row, scale in enumerate(SCALE_COUNTS):
    for col, users in enumerate(USER_COUNTS):
        ax = axes[row][col]
        h = history[(scale, users)]
        h_agg = h[h['Name'] == 'Aggregated']
        ax.plot(h_agg['elapsed'], h_agg['Requests/s'],
                color=COLORS[scale], linewidth=1.8)
        ax.set_title(f'Scale={scale} | {users} Users')
        ax.set_xlabel('Elapsed (s)')
        ax.set_ylabel('RPS')
        ax.grid(alpha=0.4)

plt.tight_layout()
plt.savefig(f"{OUT_DIR}/exp3_fig1_rps_over_time.png", bbox_inches='tight')
plt.show()
print("Saved: exp3_fig1_rps_over_time.png")


# ─────────────────────────────────────────────────────────────────────────────
# FIGURE 2 — p99 latency over time (2 rows x 3 cols)
# ─────────────────────────────────────────────────────────────────────────────
fig, axes = plt.subplots(2, 3, figsize=(16, 8), sharey=False)
fig.suptitle('Figure 2: p99 Latency Over Time — Scale=1 vs Scale=3', fontweight='bold', fontsize=13)

for row, scale in enumerate(SCALE_COUNTS):
    for col, users in enumerate(USER_COUNTS):
        ax = axes[row][col]
        h = history[(scale, users)]
        h_agg = h[h['Name'] == 'Aggregated']
        ax.plot(h_agg['elapsed'], h_agg['99%'],
                color=COLORS[scale], linewidth=1.8)
        ax.set_title(f'Scale={scale} | {users} Users')
        ax.set_xlabel('Elapsed (s)')
        ax.set_ylabel('p99 Latency (ms)')
        ax.grid(alpha=0.4)

plt.tight_layout()
plt.savefig(f"{OUT_DIR}/exp3_fig2_p99_over_time.png", bbox_inches='tight')
plt.show()
print("Saved: exp3_fig2_p99_over_time.png")


# ─────────────────────────────────────────────────────────────────────────────
# FIGURE 3 — RPS vs User Count (Scale=1 vs Scale=3 on same plot)
# ─────────────────────────────────────────────────────────────────────────────
fig, ax = plt.subplots(figsize=(8, 5))
for scale in SCALE_COUNTS:
    rps_vals = [float(aggs[(scale, u)]['Requests/s']) for u in USER_COUNTS]
    ax.plot(USER_COUNTS, rps_vals, marker='o', label=f'Scale={scale}',
            color=COLORS[scale], linewidth=2, markersize=8)
    for u, v in zip(USER_COUNTS, rps_vals):
        ax.annotate(f'{v:.0f}', (u, v), textcoords='offset points',
                    xytext=(0, 8), ha='center', fontsize=9)

ax.set_title('Figure 3: Avg RPS vs User Count', fontweight='bold')
ax.set_xlabel('Concurrent Users')
ax.set_ylabel('Requests / Second')
ax.set_xticks(USER_COUNTS)
ax.legend()
ax.grid(alpha=0.4)
plt.tight_layout()
plt.savefig(f"{OUT_DIR}/exp3_fig3_rps_vs_users.png", bbox_inches='tight')
plt.show()
print("Saved: exp3_fig3_rps_vs_users.png")


# ─────────────────────────────────────────────────────────────────────────────
# FIGURE 4 — p99 Latency vs User Count
# ─────────────────────────────────────────────────────────────────────────────
fig, ax = plt.subplots(figsize=(8, 5))
for scale in SCALE_COUNTS:
    p99_vals = [float(aggs[(scale, u)]['99%']) for u in USER_COUNTS]
    ax.plot(USER_COUNTS, p99_vals, marker='o', label=f'Scale={scale}',
            color=COLORS[scale], linewidth=2, markersize=8)
    for u, v in zip(USER_COUNTS, p99_vals):
        ax.annotate(f'{v:.0f}ms', (u, v), textcoords='offset points',
                    xytext=(0, 8), ha='center', fontsize=9)

ax.set_title('Figure 4: p99 Latency vs User Count', fontweight='bold')
ax.set_xlabel('Concurrent Users')
ax.set_ylabel('p99 Latency (ms)')
ax.set_xticks(USER_COUNTS)
ax.legend()
ax.grid(alpha=0.4)
plt.tight_layout()
plt.savefig(f"{OUT_DIR}/exp3_fig4_p99_vs_users.png", bbox_inches='tight')
plt.show()
print("Saved: exp3_fig4_p99_vs_users.png")


# ─────────────────────────────────────────────────────────────────────────────
# FIGURE 5 — Error Rate vs User Count
# ─────────────────────────────────────────────────────────────────────────────
fig, ax = plt.subplots(figsize=(8, 5))
for scale in SCALE_COUNTS:
    err_vals = [
        float(aggs[(scale, u)]['Failure Count']) /
        max(float(aggs[(scale, u)]['Request Count']), 1) * 100
        for u in USER_COUNTS
    ]
    ax.plot(USER_COUNTS, err_vals, marker='o', label=f'Scale={scale}',
            color=COLORS[scale], linewidth=2, markersize=8)
    for u, v in zip(USER_COUNTS, err_vals):
        ax.annotate(f'{v:.2f}%', (u, v), textcoords='offset points',
                    xytext=(0, 8), ha='center', fontsize=9)

ax.set_title('Figure 5: Error Rate vs User Count', fontweight='bold')
ax.set_xlabel('Concurrent Users')
ax.set_ylabel('Error Rate (%)')
ax.set_xticks(USER_COUNTS)
ax.legend()
ax.grid(alpha=0.4)
plt.tight_layout()
plt.savefig(f"{OUT_DIR}/exp3_fig5_error_vs_users.png", bbox_inches='tight')
plt.show()
print("Saved: exp3_fig5_error_vs_users.png")


# ─────────────────────────────────────────────────────────────────────────────
# FIGURE 6 — Latency percentiles grouped bar (per user count)
# ─────────────────────────────────────────────────────────────────────────────
percentiles = ['50%', '75%', '90%', '95%', '99%']
fig, axes = plt.subplots(1, 3, figsize=(16, 5))
fig.suptitle('Figure 6: Latency Percentiles — Scale=1 vs Scale=3', fontweight='bold', fontsize=13)

x = np.arange(len(percentiles))
w = 0.35

for ax, users in zip(axes, USER_COUNTS):
    for i, scale in enumerate(SCALE_COUNTS):
        r = get_agg(stats[(scale, users)])
        vals = [float(r[p]) for p in percentiles]
        offset = (i - 0.5) * w
        bars = ax.bar(x + offset, vals, w, label=f'Scale={scale}',
                      color=COLORS[scale], edgecolor='white')
    ax.set_title(f'{users} Users')
    ax.set_xticks(x)
    ax.set_xticklabels(percentiles)
    ax.set_ylabel('Latency (ms)')
    ax.set_xlabel('Percentile')
    ax.legend()
    ax.grid(axis='y', alpha=0.4)

plt.tight_layout()
plt.savefig(f"{OUT_DIR}/exp3_fig6_percentiles_grouped.png", bbox_inches='tight')
plt.show()
print("Saved: exp3_fig6_percentiles_grouped.png")


# ─────────────────────────────────────────────────────────────────────────────
# Summary table
# ─────────────────────────────────────────────────────────────────────────────
print("\n===== Experiment 3 — Full Summary =====")
print(f"{'':20} {'200 users':>12} {'':>12} {'500 users':>12} {'':>12} {'1000 users':>12} {'':>12}")
print(f"{'Metric':<20} {'Scale=1':>12} {'Scale=3':>12} {'Scale=1':>12} {'Scale=3':>12} {'Scale=1':>12} {'Scale=3':>12}")
print("-" * 92)

for label, key, fmt in [
    ('Total Requests',    'Request Count',  '{:.0f}'),
    ('Avg RPS',           'Requests/s',     '{:.1f}'),
    ('Median (ms)',       '50%',            '{:.0f}'),
    ('p99 (ms)',          '99%',            '{:.0f}'),
]:
    row = f"{label:<20}"
    for users in USER_COUNTS:
        for scale in SCALE_COUNTS:
            val = float(aggs[(scale, users)][key])
            row += f" {fmt.format(val):>12}"
    print(row)

# Error rate separately
row = f"{'Error Rate (%)' :<20}"
for users in USER_COUNTS:
    for scale in SCALE_COUNTS:
        a = aggs[(scale, users)]
        val = float(a['Failure Count']) / max(float(a['Request Count']), 1) * 100
        row += f" {'{:.2f}'.format(val):>12}"
print(row)
print("=" * 92)