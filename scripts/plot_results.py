#!/usr/bin/env python3
"""
Generate high-resolution (300 DPI) publication-quality charts directly from
real experimental logs (YCSB, perf FlameGraph folded stacks, bpftrace, WiredTiger,
and Adaptive Micro-Batching client JSONs).
"""

import json
import os
import re
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

# Configure Chinese CJK font rendering cleanly on Windows/Linux
plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "Noto Sans CJK SC", "DejaVu Sans"]
plt.rcParams["axes.unicode_minus"] = False
plt.rcParams["figure.facecolor"] = "white"
plt.rcParams["axes.grid"] = True
plt.rcParams["grid.alpha"] = 0.3
plt.rcParams["grid.linestyle"] = "--"

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RES_DIR = os.path.join(BASE_DIR, "results")
FIG_DIR = os.path.join(RES_DIR, "figures")
os.makedirs(FIG_DIR, exist_ok=True)


def parse_ycsb(filename: str):
    path = os.path.join(RES_DIR, filename)
    d = {}
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            m = re.match(r"^\[([A-Z-]+)\],\s+([^,]+),\s+([0-9.eE+-]+)$", line.strip())
            if m:
                d[(m.group(1), m.group(2).strip())] = float(m.group(3))
    return {
        "ops": d.get(("OVERALL", "Throughput(ops/sec)"), 0.0),
        "read_ops": int(d.get(("READ", "Operations"), 0)),
        "update_ops": int(d.get(("UPDATE", "Operations"), 0)),
        "read_avg": d.get(("READ", "AverageLatency(us)"), 0.0) / 1000.0,
        "read_p95": d.get(("READ", "95thPercentileLatency(us)"), 0.0) / 1000.0,
        "read_p99": d.get(("READ", "99thPercentileLatency(us)"), 0.0) / 1000.0,
        "upd_avg": d.get(("UPDATE", "AverageLatency(us)"), 0.0) / 1000.0,
        "upd_p95": d.get(("UPDATE", "95thPercentileLatency(us)"), 0.0) / 1000.0,
        "upd_p99": d.get(("UPDATE", "99thPercentileLatency(us)"), 0.0) / 1000.0,
    }


def load_json(filename: str):
    with open(os.path.join(RES_DIR, filename), "r", encoding="utf-8") as f:
        return json.load(f)


def parse_bpftrace(filename: str):
    path = os.path.join(RES_DIR, filename)
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        txt = f.read()

    def grab_int(key):
        m = re.search(rf"@{key}:\s+(\d+)", txt)
        return int(m.group(1)) if m else 0

    def grab_hist(key):
        buckets = {}
        m = re.search(rf"@{key}:\s*\n((?:\[.*?\n)+)", txt)
        if m:
            for line in m.group(1).splitlines():
                bm = re.match(r"^(\[[^\]]+\))\s+(\d+)\s*\|", line.strip())
                if bm:
                    buckets[bm.group(1)] = int(bm.group(2))
        return buckets

    return {
        "io_bytes": grab_int("io_bytes"),
        "io_count": grab_int("io_count"),
        "futex_calls": grab_int("futex_calls"),
        "futex_total_us": grab_int("futex_total_us"),
        "fdatasync_calls": grab_int("fdatasync_calls"),
        "pread_calls": grab_int("pread_calls"),
        "biolatency": grab_hist("biolatency_us"),
    }


def parse_folded_categories(filename: str):
    path = os.path.join(RES_DIR, filename)
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        lines = [l.strip() for l in f if l.strip() and not l.startswith("ftdc;")]
    total = sum(int(l.rsplit(" ", 1)[1]) for l in lines)
    cats = [
        ("WiredTiger 缓存驱逐\n(__evict_thread_run)", ["__evict", "__wt_evict"]),
        ("WiredTiger 脏页重组\n(__wt_reconcile)", ["__wt_reconcile", "__wti_rec", "__rec_"]),
        ("B-Tree 缺页与查找\n(__wt_page_in / btcur)", ["__wt_page_in", "__wt_btcur", "__wt_bm_read", "__wt_block_read"]),
        ("内核文件系统与块 I/O\n(ext4 / vfs / pread)", ["ext4_", "vfs_read", "vfs_write", "blk_mq", "submit_bio", "ksys_pread", "ksys_pwrite"]),
        ("WiredTiger 块写盘\n(__wt_block_write)", ["__wt_block_write", "__wt_blkcache_write"]),
    ]
    out = {}
    for label, keys in cats:
        w = sum(int(l.rsplit(" ", 1)[1]) for l in lines if any(k in l for k in keys))
        out[label] = round(w / total * 100.0, 2) if total > 0 else 0.0
    return out


# ==============================================================================
# Fig 1: Baseline Concurrency Inflection Curve + Before/After P99 Sweep
# ==============================================================================
def plot_fig1():
    threads = [4, 8, 16, 32, 64, 128]
    base = [parse_ycsb(f"ycsb_run_baseline_t{t}.log") for t in threads]
    opt = [parse_ycsb(f"ycsb_run_opt_t{t}.log") for t in threads]
    s1_32 = parse_ycsb("ycsb_run_stage1_t32.log")
    s1_64 = parse_ycsb("ycsb_run_stage1_t64.log")

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.5, 5.2), dpi=300)
    x = np.arange(len(threads))

    # Left: Dual-axis Baseline Inflection Curve
    ops_b = [r["ops"] for r in base]
    rp99_b = [r["read_p99"] for r in base]
    up99_b = [r["upd_p99"] for r in base]

    bars = ax1.bar(x, ops_b, width=0.48, color="#4C78A8", alpha=0.82, label="吞吐量 (OPS)")
    ax1.set_xticks(x)
    ax1.set_xticklabels([str(t) for t in threads])
    ax1.set_xlabel("并发客户端线程数 (Threads)", fontsize=11, fontweight="bold")
    ax1.set_ylabel("吞吐量 (OPS)", fontsize=11, fontweight="bold", color="#2B5B84")
    ax1.set_ylim(0, 260)
    for rect, val in zip(bars, ops_b):
        ax1.text(rect.get_x() + rect.get_width() / 2, val + 4, f"{val:.1f}", ha="center", va="bottom", fontsize=8.5, color="#1F4E78", fontweight="bold")

    ax1_r = ax1.twinx()
    ax1_r.grid(False)
    l1 = ax1_r.plot(x, rp99_b, "o-", color="#E45756", linewidth=2.3, markersize=6.5, label="READ P99 延迟 (ms)")
    l2 = ax1_r.plot(x, up99_b, "s--", color="#F58518", linewidth=2.0, markersize=5.8, label="UPDATE P99 延迟 (ms)")
    ax1_r.set_ylabel("P99 尾延迟 (ms)", fontsize=11, fontweight="bold", color="#C0392B")
    ax1_r.set_ylim(0, 5600)

    ax1.set_title("(a) 基线 (Baseline) 并发梯度压测拐点曲线", fontsize=12, fontweight="bold", pad=10)
    h1, lab1 = ax1.get_legend_handles_labels()
    h2, lab2 = ax1_r.get_legend_handles_labels()
    ax1.legend(h1 + h2, lab1 + lab2, loc="upper left", fontsize=8.8, frameon=True)

    # Right: Baseline vs Hashed Sharding + WT Tuned READ P99 across concurrencies
    rp99_o = [r["read_p99"] for r in opt]
    ax2.plot(x, rp99_b, "o-", color="#E45756", lw=2.3, ms=6.5, label="Baseline (范围分片 + 默认 WT + 8MB 预读)")
    ax2.plot(x, rp99_o, "D-", color="#54A24B", lw=2.3, ms=6.5, label="优化后全梯度 (Hashed 预分片 + WT/块层调优)")
    # Highlight Stage 1 dedicated benchmark at T=32, 64
    ax2.scatter([3, 4], [s1_32["read_p99"], s1_64["read_p99"]], color="#2E86AB", s=75, zorder=5, marker="^", label="Stage 1 专项对照 (Hashed 预分片 30s)")

    ax2.set_xticks(x)
    ax2.set_xticklabels([str(t) for t in threads])
    ax2.set_xlabel("并发客户端线程数 (Threads)", fontsize=11, fontweight="bold")
    ax2.set_ylabel("READ P99 尾延迟 (ms)", fontsize=11, fontweight="bold")
    ax2.set_title("(b) 标准 YCSB Workload A 优化前后 P99 尾延迟对照", fontsize=12, fontweight="bold", pad=10)
    ax2.legend(loc="upper left", fontsize=8.8, frameon=True)

    plt.tight_layout()
    plt.savefig(os.path.join(FIG_DIR, "fig1_concurrency_inflection.png"), dpi=300)
    plt.close()


# ==============================================================================
# Fig 2: Distributed Shard Load Balancing (Data & Live Request Distribution)
# ==============================================================================
def plot_fig2():
    wt_b = load_json("wt_baseline.json")
    wt_o = load_json("wt_optimized.json")

    b_docs = [
        wt_b["distribution"]["shards"].get("shard1RS", {}).get("count", 0) / 10000.0,
        wt_b["distribution"]["shards"].get("shard2RS", {}).get("count", 0) / 10000.0,
    ]
    o_docs = [
        wt_o["distribution"]["shards"].get("shard1RS", {}).get("count", 0) / 10000.0,
        wt_o["distribution"]["shards"].get("shard2RS", {}).get("count", 0) / 10000.0,
    ]

    b_ops = [
        wt_b["delta_shard1"]["opcounters"]["query"] + wt_b["delta_shard1"]["opcounters"]["update"],
        wt_b["delta_shard2"]["opcounters"]["query"] + wt_b["delta_shard2"]["opcounters"]["update"],
    ]
    o_ops = [
        wt_o["delta_shard1"]["opcounters"]["query"] + wt_o["delta_shard1"]["opcounters"]["update"],
        wt_o["delta_shard2"]["opcounters"]["query"] + wt_o["delta_shard2"]["opcounters"]["update"],
    ]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(12.2, 4.8), dpi=300)
    x = np.arange(2)
    w = 0.34

    # Data count per shard
    r1 = ax1.bar(x - w / 2, [b_docs[0], o_docs[0]], width=w, color="#4C78A8", label="Shard 1 (端口 27019)")
    r2 = ax1.bar(x + w / 2, [b_docs[1], o_docs[1]], width=w, color="#F58518", label="Shard 2 (端口 27020)")
    ax1.set_xticks(x)
    ax1.set_xticklabels(["Baseline\n(Range 范围分片)", "Optimized\n(Hashed 预分片 32 Chunks)"], fontsize=10.5, fontweight="bold")
    ax1.set_ylabel("存储文档数 (万条)", fontsize=11, fontweight="bold")
    ax1.set_ylim(0, 54)
    ax1.set_title("(a) 集群数据分片分布对比 (总计 45 万条)", fontsize=12, fontweight="bold", pad=10)
    doc_totals = [sum(b_docs), sum(o_docs)]
    for i, rect in enumerate(r1):
        h = rect.get_height()
        pct = h / doc_totals[i] * 100.0
        ax1.text(rect.get_x() + rect.get_width() / 2, h + 1.0, f"{h:.2f}万\n({pct:.1f}%)", ha="center", va="bottom", fontsize=9, fontweight="bold")
    for i, rect in enumerate(r2):
        h = rect.get_height()
        pct = h / doc_totals[i] * 100.0
        ax1.text(rect.get_x() + rect.get_width() / 2, h + 1.0, f"{h:.2f}万\n({pct:.1f}%)", ha="center", va="bottom", fontsize=9, fontweight="bold")
    ax1.legend(loc="upper right", fontsize=9.5)

    # Live ops per shard during 35s T=64 window
    r3 = ax2.bar(x - w / 2, [b_ops[0], o_ops[0]], width=w, color="#4C78A8", label="Shard 1 承接读写请求")
    r4 = ax2.bar(x + w / 2, [b_ops[1], o_ops[1]], width=w, color="#F58518", label="Shard 2 承接读写请求")
    ax2.set_xticks(x)
    ax2.set_xticklabels(["Baseline\n(T=64 实时流量)", "Optimized\n(T=64 实时流量)"], fontsize=10.5, fontweight="bold")
    ax2.set_ylabel("追踪窗口内承接读写操作数 (次)", fontsize=11, fontweight="bold")
    ax2.set_ylim(0, 8600)
    ax2.set_title("(b) 高压并发期双分片实时流量负载均衡对比", fontsize=12, fontweight="bold", pad=10)
    totals = [sum(b_ops), sum(o_ops)]
    for i, rect in enumerate(r3):
        h = rect.get_height()
        ax2.text(rect.get_x() + rect.get_width() / 2, h + 160, f"{h:,}\n({h/totals[i]*100:.1f}%)", ha="center", va="bottom", fontsize=9, fontweight="bold")
    for i, rect in enumerate(r4):
        h = rect.get_height()
        ax2.text(rect.get_x() + rect.get_width() / 2, h + 160, f"{h:,}\n({h/totals[i]*100:.1f}%)", ha="center", va="bottom", fontsize=9, fontweight="bold")
    ax2.legend(loc="upper right", fontsize=9.5)

    plt.tight_layout()
    plt.savefig(os.path.join(FIG_DIR, "fig2_shard_balance.png"), dpi=300)
    plt.close()


# ==============================================================================
# Fig 3: eBPF (bpftrace) Block I/O Latency Distribution & I/O Amplification
# ==============================================================================
def plot_fig3():
    bpf_b = parse_bpftrace("bpftrace_baseline.txt")
    bpf_o = parse_bpftrace("bpftrace_optimized.txt")
    bpf_s3 = parse_bpftrace("bpftrace_opt_batch.txt")

    # Bucket order
    buckets = [
        "[32, 64)", "[64, 128)", "[128, 256)", "[256, 512)",
        "[512, 1K)", "[1K, 2K)", "[2K, 4K)", "[4K, 8K)",
        "[8K, 16K)", "[16K, 32K)", "[32K, 64K)", "[64K, 128K)",
    ]
    labels = [
        "32-64us", "64-128us", "128-256us", "256-512us",
        "0.5-1ms", "1-2ms", "2-4ms", "4-8ms",
        "8-16ms", "16-32ms", "32-64ms", "64-128ms",
    ]
    c_b = [bpf_b["biolatency"].get(k, 0) for k in buckets]
    c_o = [bpf_o["biolatency"].get(k, 0) for k in buckets]
    c_s3 = [bpf_s3["biolatency"].get(k, 0) for k in buckets]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(14.0, 5.2), dpi=300, gridspec_kw={"width_ratios": [1.45, 1]})
    x = np.arange(len(buckets))
    w = 0.27

    ax1.bar(x - w, c_b, width=w, color="#E45756", alpha=0.88, label="Baseline (8MB 预读 + 单分片)")
    ax1.bar(x, c_o, width=w, color="#4C78A8", alpha=0.88, label="Stage 2 (16KB 预读 + WT 调优)")
    ax1.bar(x + w, c_s3, width=w, color="#54A24B", alpha=0.88, label="Stage 3 (全栈优化 + 微批 1,968 OPS)")
    ax1.set_xticks(x)
    ax1.set_xticklabels(labels, rotation=32, ha="right", fontsize=8.8)
    ax1.set_ylabel("块设备 I/O 次数 (Count)", fontsize=11, fontweight="bold")
    ax1.set_title("(a) eBPF (bpftrace) 内核块设备 I/O 延迟分布对比 (@biolatency_us)", fontsize=11.5, fontweight="bold", pad=10)
    ax1.legend(loc="upper left", fontsize=8.8)

    # Right: Total Physical I/O MB & Per-Op I/O Amplification (KB/op)
    ycsb_b = parse_ycsb("ycsb_trace_baseline_stdout.log")
    ycsb_o = parse_ycsb("ycsb_trace_optimized_stdout.log")
    py_s3 = load_json("py_trace_opt_batch.json")

    ops_counts = [
        ycsb_b["read_ops"] + ycsb_b["update_ops"],
        ycsb_o["read_ops"] + ycsb_o["update_ops"],
        py_s3["total_ops"],
    ]
    io_mbs = [
        bpf_b["io_bytes"] / (1024 * 1024),
        bpf_o["io_bytes"] / (1024 * 1024),
        bpf_s3["io_bytes"] / (1024 * 1024),
    ]
    kb_per_op = [
        (bpf_b["io_bytes"] / 1024.0) / ops_counts[0],
        (bpf_o["io_bytes"] / 1024.0) / ops_counts[1],
        (bpf_s3["io_bytes"] / 1024.0) / ops_counts[2],
    ]

    x2 = np.arange(3)
    stage_labs = ["Baseline\n(6,865 ops)", "Stage 2 优化\n(7,255 ops)", "Stage 3 全栈\n(59,748 ops)"]
    b_mb = ax2.bar(x2 - 0.18, io_mbs, width=0.35, color="#4C78A8", label="窗口物理块 I/O 总量 (MB)")
    ax2.set_xticks(x2)
    ax2.set_xticklabels(stage_labs, fontsize=9.5, fontweight="bold")
    ax2.set_ylabel("物理磁盘 I/O 总量 (MB)", fontsize=10.5, fontweight="bold", color="#2B5B84")
    ax2.set_ylim(0, 1080)
    for rect, v in zip(b_mb, io_mbs):
        ax2.text(rect.get_x() + rect.get_width() / 2, v + 18, f"{v:.1f} MB", ha="center", va="bottom", fontsize=8.8, fontweight="bold", color="#1F4E78")

    ax2_r = ax2.twinx()
    ax2_r.grid(False)
    b_kb = ax2_r.bar(x2 + 0.18, kb_per_op, width=0.35, color="#E45756", alpha=0.88, label="单操作物理 I/O 放大 (KB/op)")
    ax2_r.set_ylabel("单次操作物理 I/O 放大 (KB/op)", fontsize=10.5, fontweight="bold", color="#C0392B")
    ax2_r.set_ylim(0, 165)
    for rect, v in zip(b_kb, kb_per_op):
        ax2_r.text(rect.get_x() + rect.get_width() / 2, v + 3, f"{v:.1f} KB", ha="center", va="bottom", fontsize=8.8, fontweight="bold", color="#C0392B")

    ax2.set_title("(b) 物理磁盘读写总量与单操作 I/O 放大对比 (缩减 47.4x)", fontsize=11.5, fontweight="bold", pad=10)
    h1, l1 = ax2.get_legend_handles_labels()
    h2, l2 = ax2_r.get_legend_handles_labels()
    ax2.legend(h1 + h2, l1 + l2, loc="upper right", fontsize=8.5)

    plt.tight_layout()
    plt.savefig(os.path.join(FIG_DIR, "fig3_ebpf_biolatency_io.png"), dpi=300)
    plt.close()


# ==============================================================================
# Fig 4: perf FlameGraph Hotspot Collapse Comparison
# ==============================================================================
def plot_fig4():
    c_base = parse_folded_categories("folded_baseline.txt")
    c_opt = parse_folded_categories("folded_optimized.txt")
    c_s3 = parse_folded_categories("folded_opt_batch.txt")

    keys = list(c_base.keys())
    v_b = [c_base[k] for k in keys]
    v_o = [c_opt[k] for k in keys]
    v_s3 = [c_s3[k] for k in keys]

    fig, ax = plt.subplots(figsize=(11.5, 5.4), dpi=300)
    y = np.arange(len(keys))
    h = 0.26

    r1 = ax.barh(y + h, v_b, height=h, color="#E45756", label="Baseline 优化前 (193.9 OPS)")
    r2 = ax.barh(y, v_o, height=h, color="#4C78A8", label="Stage 2 同负载优化后 (204.6 OPS)")
    r3 = ax.barh(y - h, v_s3, height=h, color="#54A24B", label="Stage 3 全栈优化+微批 (1,967.7 OPS)")

    ax.set_yticks(y)
    ax.set_yticklabels(keys, fontsize=10, fontweight="bold")
    ax.invert_yaxis()
    ax.set_xlabel("占数据分片活跃 CPU 采样比例 (%)", fontsize=11, fontweight="bold")
    ax.set_xlim(0, 29)
    ax.set_title("perf 火焰图存储引擎与内核热点函数占比对比", fontsize=13, fontweight="bold", pad=12)

    for i in range(len(keys)):
        ax.text(v_b[i] + 0.35, y[i] + h, f"{v_b[i]:.2f}%", va="center", fontsize=8.8, color="#C0392B", fontweight="bold")
        ax.text(v_o[i] + 0.35, y[i], f"{v_o[i]:.2f}%", va="center", fontsize=8.8, color="#2B5B84")
        rel = (v_s3[i] - v_b[i]) / v_b[i] * 100.0
        ax.text(v_s3[i] + 0.35, y[i] - h, f"{v_s3[i]:.2f}% ({rel:.1f}%)", va="center", fontsize=8.8, color="#2E7D32", fontweight="bold")

    ax.legend(loc="lower right", fontsize=9.5, frameon=True)
    plt.tight_layout()
    plt.savefig(os.path.join(FIG_DIR, "fig4_flamegraph_hotspots.png"), dpi=300)
    plt.close()


# ==============================================================================
# Fig 5: Three-Layer Progressive Ablation Study (Throughput & P99 Latency)
# ==============================================================================
def plot_fig5():
    y_base = parse_ycsb("ycsb_run_baseline_t64.log")
    y_s1 = parse_ycsb("ycsb_run_stage1_t64.log")
    py_s2 = load_json("py_single_t16.json")
    py_s3_sweet = load_json("py_batch16_t8.json")
    py_s3_peak = load_json("py_stage3_b25.json")

    stages = [
        "Stage 0\nBaseline\n(范围分片+默认WT)",
        "Stage 1\n+ Hashed 预分片\n(50/50 负载均衡)",
        "Stage 2\n+ WT/块层调优\n(轻量化单条驱动)",
        "Stage 3a\n+ 自适应微批\n(B=16, T=8)",
        "Stage 3b\n+ 自适应微批\n(B=25, T=16)",
    ]
    ops = [
        y_base["ops"],
        y_s1["ops"],
        py_s2["throughput_ops"],
        py_s3_sweet["throughput_ops"],
        py_s3_peak["throughput_ops"],
    ]
    p99 = [
        y_base["read_p99"],
        y_s1["read_p99"],
        py_s2["p99_ms"],
        py_s3_sweet["p99_ms"],
        py_s3_peak["p99_ms"],
    ]
    colors = ["#E45756", "#F58518", "#4C78A8", "#54A24B", "#2E7D32"]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(14.0, 5.4), dpi=300)
    x = np.arange(len(stages))

    b1 = ax1.bar(x, ops, width=0.55, color=colors, edgecolor="#333333", linewidth=0.6)
    ax1.set_xticks(x)
    ax1.set_xticklabels(stages, fontsize=8.8, fontweight="bold")
    ax1.set_ylabel("吞吐量 (OPS)", fontsize=11, fontweight="bold")
    ax1.set_ylim(0, 2550)
    ax1.set_title("(a) 三层逐级消融实验：吞吐量 (OPS) 对比", fontsize=12, fontweight="bold", pad=10)
    for i, (rect, v) in enumerate(zip(b1, ops)):
        tag = f"{v:,.1f}" if i == 0 else f"{v:,.1f}\n(+{(v/ops[0]-1)*100:.0f}%)"
        ax1.text(rect.get_x() + rect.get_width() / 2, v + 45, tag, ha="center", va="bottom", fontsize=8.8, fontweight="bold")

    b2 = ax2.bar(x, p99, width=0.55, color=colors, edgecolor="#333333", linewidth=0.6)
    ax2.set_xticks(x)
    ax2.set_xticklabels(stages, fontsize=8.8, fontweight="bold")
    ax2.set_ylabel("P99 尾延迟 (ms)", fontsize=11, fontweight="bold")
    ax2.set_ylim(0, 1850)
    ax2.set_title("(b) 三层逐级消融实验：P99 尾延迟对比", fontsize=12, fontweight="bold", pad=10)
    for i, (rect, v) in enumerate(zip(b2, p99)):
        tag = f"{v:,.1f} ms" if i == 0 else f"{v:,.1f} ms\n({(v/p99[0]-1)*100:.1f}%)"
        ax2.text(rect.get_x() + rect.get_width() / 2, v + 32, tag, ha="center", va="bottom", fontsize=8.8, fontweight="bold")

    plt.tight_layout()
    plt.savefig(os.path.join(FIG_DIR, "fig5_ablation_study.png"), dpi=300)
    plt.close()


# ==============================================================================
# Fig 6: Stage 3 Same-Client Strict Comparison (Single vs Adaptive Micro-Batch)
# ==============================================================================
def plot_fig6():
    threads = [4, 8, 16, 32]
    s_data = [load_json(f"py_single_t{t}.json") for t in threads]
    b_data = [load_json(f"py_batch16_t{t}.json") for t in threads]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.0, 5.0), dpi=300)
    x = np.arange(len(threads))
    w = 0.35

    s_ops = [d["throughput_ops"] for d in s_data]
    b_ops = [d["throughput_ops"] for d in b_data]

    r1 = ax1.bar(x - w / 2, s_ops, width=w, color="#4C78A8", label="单条同步模式 (batch=1)")
    r2 = ax1.bar(x + w / 2, b_ops, width=w, color="#54A24B", label="自适应微批流水线 (batch=16, max_wait=10ms)")
    ax1.set_xticks(x)
    ax1.set_xticklabels([f"{t} 线程" for t in threads], fontsize=10, fontweight="bold")
    ax1.set_ylabel("吞吐量 (OPS)", fontsize=11, fontweight="bold")
    ax1.set_ylim(0, 2850)
    ax1.set_title("(a) 同客户端严格对照：单条模式 vs 自适应微批吞吐量", fontsize=11.5, fontweight="bold", pad=10)
    for rect, v in zip(r1, s_ops):
        ax1.text(rect.get_x() + rect.get_width() / 2, v + 35, f"{v:.0f}", ha="center", va="bottom", fontsize=9, color="#1F4E78", fontweight="bold")
    for rect, v, sv in zip(r2, b_ops, s_ops):
        ax1.text(rect.get_x() + rect.get_width() / 2, v + 35, f"{v:.0f}\n({v/sv:.1f}x)", ha="center", va="bottom", fontsize=9, color="#2E7D32", fontweight="bold")
    ax1.legend(loc="upper left", fontsize=9)

    s_p99 = [d["p99_ms"] for d in s_data]
    b_p99 = [d["p99_ms"] for d in b_data]
    b_p50 = [d["p50_ms"] for d in b_data]

    ax2.plot(x, s_p99, "o-", color="#4C78A8", lw=2.2, ms=6.5, label="单条模式 P99 延迟 (ms)")
    ax2.plot(x, b_p99, "s-", color="#54A24B", lw=2.2, ms=6.5, label="微批模式 (B=16) 批次 P99 延迟 (ms)")
    ax2.plot(x, b_p50, "^--", color="#F58518", lw=2.0, ms=6.0, label="微批模式 (B=16) 批次 P50 延迟 (ms)")
    ax2.set_xticks(x)
    ax2.set_xticklabels([f"{t} 线程" for t in threads], fontsize=10, fontweight="bold")
    ax2.set_ylabel("延迟 (ms)", fontsize=11, fontweight="bold")
    ax2.set_title("(b) 单条模式 vs 自适应微批模式延迟随并发变化", fontsize=11.5, fontweight="bold", pad=10)
    ax2.legend(loc="upper left", fontsize=9)

    plt.tight_layout()
    plt.savefig(os.path.join(FIG_DIR, "fig6_stage3_microbatch_curve.png"), dpi=300)
    plt.close()


if __name__ == "__main__":
    plot_fig1()
    plot_fig2()
    plot_fig3()
    plot_fig4()
    plot_fig5()
    plot_fig6()
    print("ALL 6 HIGH-RES CHARTS GENERATED SUCCESSFULLY IN:", FIG_DIR)
