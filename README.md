# mongodb-sharding-perf-opt

基于动态追踪（`perf` 火焰图 + `eBPF/bpftrace`）的 **MongoDB 8.0.4 四节点原生分片集群** 部署、压测与三层性能优化实验仓库（大连理工大学《分布式数据库》课程项目）。

## 实验环境

- **云主机**：阿里云 `ecs.e-c1m2.large`（2 vCPU Intel Xeon Platinum / 3.5 GiB RAM + 4 GiB Swap / 40 GiB ESSD Entry）
- **操作系统与内核**：Ubuntu 26.04.1 LTS，`Linux 7.0.0-38-generic`（启用 BTF 与 tracefs）
- **数据库**：MongoDB Community `8.0.4`（原生四节点：`mongos:27017`、`configsvr:27018`、`shard1:27019`、`shard2:27020`）
- **工具链**：YCSB `0.17.0`（升级 `mongo-java-driver-3.12.14.jar`）、`perf 7.0.14` + FlameGraph、`bpftrace 0.25.0`、Python 3.12 + `pymongo 4.16.0`

## 目录结构

```text
.
├── scripts/
│   ├── deploy_cluster.sh          # 四节点原生分片集群一键启停、副本集初始化与分片切换
│   ├── run_ycsb_bench.sh          # YCSB 0.17.0 Workload A (80/20 热点) 装载与并发压测脚本
│   ├── run_traced_bench.sh        # 空闲态预挂 perf + bpftrace + WiredTiger 同步采样流水线
│   ├── trace_perf_ebpf.sh         # 独立 perf / bpftrace 采集封装
│   ├── collect_wt_stats.py        # WiredTiger 缓存驱逐增量与分片分布采集脚本
│   ├── adaptive_batch_client.py   # 自适应微批客户端（unordered bulk_write + $in 投影批读）
│   ├── parse_ycsb_logs.py         # YCSB 日志解析汇总（输出 CSV / JSON）
│   ├── plot_results.py            # 基于原始实验日志生成 300 DPI 实验图表
│   └── render_flamegraphs.py      # 交互式 SVG 火焰图转高分辨率 PNG
├── results/
│   ├── figures/                   # 论文图表、火焰图 PNG 与实机运行截屏
│   ├── flame_*_active.svg         # 可交互浏览器打开的 CPU 火焰图原文件
│   ├── bpftrace_*.txt             # bpftrace 块 I/O、fdatasync、futex 原始直方图日志
│   ├── wt_*.json                  # WiredTiger 缓存与分片分布采样快照/增量
│   ├── ycsb_*.log / ycsb_summary.*# YCSB 装载与各并发梯度原始压测日志
│   └── py_*.json                  # Stage 3 单条 vs 微批对照压测结果
├── report.tex                     # LaTeX 论文源码（ElegantPaper 模板）
├── reference.bib                  # BibLaTeX 参考文献
├── elegantpaper.cls               # ElegantPaper 类文件
└── report.pdf                     # 编译完成的课程研究报告 PDF
```

## 快速复现流程

### 1. 部署四节点分片集群与基线压测

```bash
# 拉起四节点集群并配置基线 Range 分片
./scripts/deploy_cluster.sh fresh
./scripts/deploy_cluster.sh shard_range

# 装载 45 万条 4 KB 宽文档（batchsize=500）
THREADS=12 RECORDS=450000 TAG=baseline_450k ./scripts/run_ycsb_bench.sh load

# 并发梯度压测（4 ~ 128 线程）
for t in 4 8 16 32 64 128; do
  THREADS=$t MAX_SEC=25 TAG=baseline_t${t} ./scripts/run_ycsb_bench.sh run
done
```

### 2. 同步内核动态追踪（`perf` + `bpftrace`）

```bash
./scripts/run_traced_bench.sh baseline 64 35
```

### 3. 三层递进式优化

```bash
# Stage 1: Hashed 哈希分片与 32 Chunk 预分裂
./scripts/deploy_cluster.sh shard_hashed
THREADS=12 RECORDS=450000 TAG=stage1_hashed_450k ./scripts/run_ycsb_bench.sh load

# Stage 2: 块层 16 KB 预读 + none 调度器 + WiredTiger 异步驱逐参数注入
echo 16 > /sys/block/vda/queue/read_ahead_kb
echo none > /sys/block/vda/queue/scheduler
WT_CACHE_GB=0.6 WT_SYNCDELAY=180 WT_LOG_COMP=none ./scripts/deploy_cluster.sh restart
for p in 27019 27020; do
  /root/exp/bin/mongosh --quiet --port "$p" --eval 'db.adminCommand({
    setParameter: 1,
    wiredTigerEngineRuntimeConfig: "eviction=(threads_min=3,threads_max=6),eviction_dirty_target=3,eviction_dirty_trigger=25,eviction_target=75,eviction_trigger=95"
  })'
done

# Stage 3: 自适应微批客户端对照验证
python3 scripts/adaptive_batch_client.py --mode single --threads 8 --records 450000 --duration 15
python3 scripts/adaptive_batch_client.py --mode batch  --threads 8 --batch-size 16 --max-wait-ms 10 --records 450000 --duration 15
```

## 核心实验结果汇总

| 阶段 | 主要配置 | 吞吐 (OPS) | P99 延迟 (ms) | 关键底层指标 |
| :--- | :--- | :---: | :---: | :--- |
| **Baseline** | Range 单分片 + 默认 WT (0.25G) + 8MB 预读 | 192.4 | 1,579.0 | 驱逐占比 23.24%，I/O 放大 131.4 KiB/op，≥32ms 拥塞 1,190 次 |
| **Stage 1** | Hashed 32 Chunks 预分片（T=32 / T=64） | 194.1 / 197.6 | 326.4 / 926.2 | 双分片 48.8%:51.2% 均衡，读 P99 降 52.1% / 41.3% |
| **Stage 2** | 16KB 预读 / `none` + WT 0.6G / 异步驱逐（轻量化单条） | 373.5 | 88.4 | 应用同步淘汰与 ≥32ms 云盘拥塞均清零，物理 I/O 降 57.3% |
| **Stage 3a** | 自适应微批 `batch=16, max_wait=10ms`（T=8） | **2,039.0** | **126.9** | 同客户端 5.7x，驱逐占比降至 10.13%，I/O 放大降至 2.8 KiB/op |
| **Stage 3b** | 自适应微批 `batch=25, max_wait=15ms`（T=16） | **2,131.8** | 554.6 | 吞吐较基线提升 1,008% |

## 论文编译

需安装 TeX Live（`xelatex` + `biber`）：

```bash
xelatex report.tex
biber report
xelatex report.tex
xelatex report.tex
```
