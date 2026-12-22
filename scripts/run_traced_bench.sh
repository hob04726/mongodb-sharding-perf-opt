#!/usr/bin/env bash
set -euo pipefail

TAG="${1:-baseline}"
THREADS="${2:-64}"
BENCH_SEC="${3:-35}"
BATCH_SIZE="${4:-1}"

TRACE_DUR=$((BENCH_SEC + 8))
RES_DIR="/root/exp/results"
FG_DIR="/root/exp/tools/FlameGraph"
mkdir -p "$RES_DIR"

PID1=$(pgrep -f "port 27019" | head -n 1 || true)
PID2=$(pgrep -f "port 27020" | head -n 1 || true)

if [ -z "$PID1" ] || [ -z "$PID2" ]; then
  echo "ERROR: shard1 ($PID1) or shard2 ($PID2) PID not found!"
  exit 1
fi

echo "[TracedBench:$TAG] shard1=$PID1 shard2=$PID2 | threads=$THREADS bench=${BENCH_SEC}s trace=${TRACE_DUR}s batch=$BATCH_SIZE"

# Clean bpftrace script (no unused delete warnings)
cat << EOF > "/tmp/trace_${TAG}.bt"
BEGIN {
  printf("=== eBPF Kernel Trace [%s] shard1=%d shard2=%d (%ds) ===\n", "$TAG", $PID1, $PID2, $TRACE_DUR);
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

tracepoint:syscalls:sys_enter_pread64 /pid == $PID1 || pid == $PID2/ {
  @pr_start[tid] = nsecs;
}

tracepoint:syscalls:sys_exit_pread64 /@pr_start[tid]/ {
  \$us = (nsecs - @pr_start[tid]) / 1000;
  @pread_us = hist(\$us);
  @pread_calls = count();
  delete(@pr_start[tid]);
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

interval:s:$TRACE_DUR {
  clear(@io_start);
  clear(@futex_start);
  clear(@fsync_start);
  clear(@pr_start);
  clear(@pw_start);
  exit();
}
EOF

# Step 1: Start all tracers WHILE DISK IS IDLE so LLVM/perf/python load instantaneously!
echo "[$(date +%T)] Starting bpftrace, perf (499Hz), and WiredTiger collector..."
bpftrace -q "/tmp/trace_${TAG}.bt" > "${RES_DIR}/bpftrace_${TAG}.txt" 2>/dev/null &
BPF_PID=$!
sleep 3

python3 /root/exp/scripts/collect_wt_stats.py --window "$TRACE_DUR" --out "${RES_DIR}/wt_${TAG}.json" >/dev/null 2>&1 &
WT_PID=$!

perf record -F 499 -a -g -o "${RES_DIR}/perf_${TAG}.data" -- sleep "$TRACE_DUR" </dev/null >/dev/null 2>&1 &
PERF_PID=$!

# Give perf & snap1 2 seconds to settle before launching YCSB
sleep 2

# Step 2: Run YCSB cleanly inside the active trace window
echo "[$(date +%T)] Running YCSB (${BENCH_SEC}s, T=${THREADS}, batch=${BATCH_SIZE})..."
THREADS="$THREADS" MAX_SEC="$BENCH_SEC" BATCH_SIZE="$BATCH_SIZE" TAG="${TAG}_trace" \
  /root/exp/scripts/run_ycsb_bench.sh run > "${RES_DIR}/ycsb_trace_${TAG}_stdout.log" 2>&1

echo "[$(date +%T)] YCSB finished, waiting for tracers to flush..."
wait "$PERF_PID" || true
wait "$WT_PID" || true
wait "$BPF_PID" || true

# Step 3: Build FlameGraph filtered strictly to shard1 & shard2 (also exclude idle ftdc if desired, keep full shards!)
echo "[$(date +%T)] Generating FlameGraph SVG..."
perf script -i "${RES_DIR}/perf_${TAG}.data" --pid="${PID1},${PID2}" \
  | "${FG_DIR}/stackcollapse-perf.pl" \
  > "${RES_DIR}/folded_${TAG}.txt"

# Full shard FlameGraph
"${FG_DIR}/flamegraph.pl" --title "MongoDB Shards CPU FlameGraph (${TAG}, T=${THREADS})" --width 1400 \
  < "${RES_DIR}/folded_${TAG}.txt" \
  > "${RES_DIR}/flame_${TAG}.svg"

# Worker-only FlameGraph (excluding background ftdc monitoring thread for crystal-clear query/WT view)
grep -v "^ftdc;" "${RES_DIR}/folded_${TAG}.txt" \
  | "${FG_DIR}/flamegraph.pl" --title "MongoDB Shards Active Execution & WiredTiger FlameGraph (${TAG}, T=${THREADS})" --width 1400 \
  > "${RES_DIR}/flame_${TAG}_active.svg" || true

rm -f "${RES_DIR}/perf_${TAG}.data" "/tmp/trace_${TAG}.bt"
echo "[$(date +%T)] Trace complete for ${TAG}!"
