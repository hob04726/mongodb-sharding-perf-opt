#!/usr/bin/env bash
set -euo pipefail

TAG="${1:-baseline}"
DUR="${2:-25}"

RES_DIR="/root/exp/results"
FG_DIR="/root/exp/tools/FlameGraph"
mkdir -p "$RES_DIR"

PID1=$(pgrep -f "port 27019" | head -n 1 || true)
PID2=$(pgrep -f "port 27020" | head -n 1 || true)

if [ -z "$PID1" ] || [ -z "$PID2" ]; then
  echo "ERROR: shard1 ($PID1) or shard2 ($PID2) PID not found!"
  exit 1
fi

echo "[Trace:$TAG] Targeting shard1 PID=$PID1, shard2 PID=$PID2 for ${DUR}s (system-wide perf -a filtered to shards)"

# 1. Prepare clean bpftrace script (Linux 7.0 + bpftrace 0.25)
cat << EOF > "/tmp/trace_${TAG}.bt"
BEGIN {
  printf("=== eBPF Kernel Trace [%s] shard1=%d shard2=%d (%ds) ===\n", "$TAG", $PID1, $PID2, $DUR);
}

tracepoint:block:block_rq_issue {
  @io_start[args.dev, args.sector] = nsecs;
}

tracepoint:block:block_rq_complete /@io_start[args.dev, args.sector]/ {
  \$lat_us = (nsecs - @io_start[args.dev, args.sector]) / 1000;
  @biolatency_us = hist(\$lat_us);
  @io_count = count();
  @io_bytes = sum(args.nr_sector * 512);
  delete(@io_start[args.dev, args.sector]);
}

tracepoint:syscalls:sys_enter_futex /pid == $PID1 || pid == $PID2/ {
  @futex_start[tid] = nsecs;
}

tracepoint:syscalls:sys_exit_futex /@futex_start[tid]/ {
  \$us = (nsecs - @futex_start[tid]) / 1000;
  @futex_wait_us = hist(\$us);
  @futex_total_us = sum(\$us);
  @futex_calls = count();
  delete(@futex_start[tid]);
}

tracepoint:syscalls:sys_enter_fdatasync /pid == $PID1 || pid == $PID2/ {
  @fsync_start[tid] = nsecs;
}

tracepoint:syscalls:sys_exit_fdatasync /@fsync_start[tid]/ {
  \$us = (nsecs - @fsync_start[tid]) / 1000;
  @fdatasync_us = hist(\$us);
  @fdatasync_calls = count();
  delete(@fsync_start[tid]);
}

tracepoint:syscalls:sys_enter_pwrite64 /pid == $PID1 || pid == $PID2/ {
  @pw_start[tid] = nsecs;
}

tracepoint:syscalls:sys_exit_pwrite64 /@pw_start[tid]/ {
  \$us = (nsecs - @pw_start[tid]) / 1000;
  @pwrite_us = hist(\$us);
  @pwrite_calls = count();
  delete(@pw_start[tid]);
}

tracepoint:syscalls:sys_enter_pread64 /pid == $PID1 || pid == $PID2/ {
  @pr_start[tid] = nsecs;
}

tracepoint:syscalls:sys_exit_pread64 /@pr_start[tid]/ {
  \$us = (nsecs - @pr_start[tid]) / 1000;
  @pread_us = hist(\$us);
  @pread_calls = count();
  delete(@pr_start[tid]);
}

interval:s:$DUR {
  clear(@io_start);
  clear(@futex_start);
  clear(@fsync_start);
  clear(@pw_start);
  clear(@pr_start);
  exit();
}
EOF

# Start bpftrace first (give it 3s to JIT-compile probes so its window aligns with perf)
bpftrace -q "/tmp/trace_${TAG}.bt" > "${RES_DIR}/bpftrace_${TAG}.txt" 2>/dev/null &
BPF_PID=$!
sleep 3

# Start WiredTiger serverStatus delta collector
python3 /root/exp/scripts/collect_wt_stats.py --window "$DUR" --out "${RES_DIR}/wt_${TAG}.json" >/dev/null 2>&1 &
WT_PID=$!

# Run system-wide perf at 499Hz (avoids transient thread open failures on busy mongod)
perf record -F 499 -a -g -o "${RES_DIR}/perf_${TAG}.data" -- sleep "$DUR"

wait "$WT_PID" || true
wait "$BPF_PID" || true

# Filter perf script strictly to shard1 & shard2 PIDs (excludes java/perf/swapper noise)
echo "[Trace:$TAG] Generating FlameGraph SVG & perf top report for PIDs ${PID1},${PID2}..."
perf script -i "${RES_DIR}/perf_${TAG}.data" --pid="${PID1},${PID2}" \
  | "${FG_DIR}/stackcollapse-perf.pl" \
  | "${FG_DIR}/flamegraph.pl" --title "MongoDB Shards CPU FlameGraph (${TAG})" --width 1400 \
  > "${RES_DIR}/flame_${TAG}.svg"

perf report -i "${RES_DIR}/perf_${TAG}.data" --pid="${PID1},${PID2}" --stdio --no-children -n --percent-limit 0.4 \
  > "${RES_DIR}/perf_top_${TAG}.txt" 2>/dev/null || true

rm -f "${RES_DIR}/perf_${TAG}.data" "/tmp/trace_${TAG}.bt"
echo "[Trace:$TAG] Done! Outputs in ${RES_DIR}/"
