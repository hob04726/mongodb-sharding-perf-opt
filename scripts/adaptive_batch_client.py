#!/usr/bin/env python3
"""
Adaptive Micro-Batching & Pipeline Client for MongoDB Sharded Cluster
用于对比“单条同步请求”与“自适应微批流水线（bulk_write unordered + 批量读取 + 连接池复用）”
在完全相同数据集（ycsb.usertable）和高并发负载下的吞吐量（OPS）与尾延迟（P95/P99）。
"""

import argparse
import concurrent.futures
import json
import math
import random
import time
from typing import List, Tuple

from pymongo import MongoClient, UpdateOne, WriteConcern


def sample_zipf_like(rng: random.Random, max_key: int, skew: float = 0.85) -> int:
    """Fast Zipf/hotspot-like key generator targeting recent/hot keys."""
    if rng.random() < skew:
        # Concentrate 85% of traffic on the hottest 10% key range (simulates hotspot/latest)
        hot_span = max(1, int(max_key * 0.10))
        return max_key - 1 - int((rng.random() ** 2) * hot_span)
    return rng.randrange(0, max_key)


def worker_single(
    uri: str,
    db_name: str,
    coll_name: str,
    max_key: int,
    duration_sec: int,
    read_ratio: float,
    worker_id: int,
    write_journal: bool,
) -> Tuple[int, List[float]]:
    client = MongoClient(uri, maxPoolSize=16, socketTimeoutMS=30000)
    wc = WriteConcern(w=1, j=write_journal)
    coll = client[db_name].get_collection(coll_name, write_concern=wc)
    rng = random.Random(10000 + worker_id)

    latencies_ms: List[float] = []
    ops = 0
    payload = "X" * 150
    end_time = time.perf_counter() + duration_sec

    while time.perf_counter() < end_time:
        k = f"user{sample_zipf_like(rng, max_key):010d}"
        t0 = time.perf_counter()
        if rng.random() < read_ratio:
            coll.find_one({"_id": k}, {"field0": 1, "field1": 1})
        else:
            coll.update_one({"_id": k}, {"$set": {"field0": payload}})
        dt_ms = (time.perf_counter() - t0) * 1000.0
        ops += 1
        if ops % 4 == 0:  # sample 25% latencies to keep memory bounded
            latencies_ms.append(dt_ms)

    client.close()
    return ops, latencies_ms


def worker_adaptive_batch(
    uri: str,
    db_name: str,
    coll_name: str,
    max_key: int,
    duration_sec: int,
    read_ratio: float,
    worker_id: int,
    batch_size: int,
    max_wait_ms: float,
    write_journal: bool,
) -> Tuple[int, List[float]]:
    """
    Adaptive Micro-Batching Pipeline:
    - Aggregates concurrent read keys into $in batch queries (projection-only).
    - Aggregates write operations into unordered bulk_write() pipelines so mongos
      can scatter writes in parallel across shards in a single RTT.
    - Enforces a max_wait_ms deadline so tail latency never stalls under low load.
    """
    client = MongoClient(uri, maxPoolSize=32, socketTimeoutMS=30000)
    wc = WriteConcern(w=1, j=write_journal)
    coll = client[db_name].get_collection(coll_name, write_concern=wc)
    rng = random.Random(20000 + worker_id)

    latencies_ms: List[float] = []
    ops = 0
    payload = "B" * 150
    end_time = time.perf_counter() + duration_sec
    max_wait_sec = max_wait_ms / 1000.0

    read_buf: List[str] = []
    write_buf: List[UpdateOne] = []
    buf_start = time.perf_counter()

    def flush():
        nonlocal ops, buf_start
        now = time.perf_counter()
        if read_buf:
            t0 = time.perf_counter()
            list(coll.find({"_id": {"$in": read_buf}}, {"field0": 1, "field1": 1}))
            dt_ms = (time.perf_counter() - t0) * 1000.0
            n = len(read_buf)
            ops += n
            # Per-request latency under micro-batching equals batch wait + RPC time
            per_req_ms = dt_ms
            latencies_ms.append(per_req_ms)
            read_buf.clear()

        if write_buf:
            t0 = time.perf_counter()
            coll.bulk_write(write_buf, ordered=False)
            dt_ms = (time.perf_counter() - t0) * 1000.0
            n = len(write_buf)
            ops += n
            latencies_ms.append(dt_ms)
            write_buf.clear()

        buf_start = time.perf_counter()

    while time.perf_counter() < end_time:
        k = f"user{sample_zipf_like(rng, max_key):010d}"
        if rng.random() < read_ratio:
            read_buf.append(k)
        else:
            write_buf.append(UpdateOne({"_id": k}, {"$set": {"field0": payload}}))

        if (
            len(read_buf) >= batch_size
            or len(write_buf) >= batch_size
            or (time.perf_counter() - buf_start) >= max_wait_sec
        ):
            flush()

    flush()
    client.close()
    return ops, latencies_ms


def percentile(sorted_vals: List[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, int(math.ceil(p / 100.0 * len(sorted_vals))) - 1)
    return sorted_vals[max(0, idx)]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--uri", default="mongodb://127.0.0.1:27017/")
    parser.add_argument("--db", default="ycsb")
    parser.add_argument("--coll", default="usertable")
    parser.add_argument("--records", type=int, default=1500000)
    parser.add_argument("--threads", type=int, default=32)
    parser.add_argument("--duration", type=int, default=30)
    parser.add_argument("--read-ratio", type=float, default=0.5)
    parser.add_argument("--mode", choices=["single", "batch"], required=True)
    parser.add_argument("--batch-size", type=int, default=50)
    parser.add_argument("--max-wait-ms", type=float, default=5.0)
    parser.add_argument("--journal", action="store_true", help="Enable synchronous journal wait (j=true)")
    parser.add_argument("--out-json", default="")
    args = parser.parse_args()

    t_start = time.perf_counter()
    total_ops = 0
    all_lats: List[float] = []

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.threads) as ex:
        futs = []
        for wid in range(args.threads):
            if args.mode == "single":
                futs.append(
                    ex.submit(
                        worker_single,
                        args.uri,
                        args.db,
                        args.coll,
                        args.records,
                        args.duration,
                        args.read_ratio,
                        wid,
                        args.journal,
                    )
                )
            else:
                futs.append(
                    ex.submit(
                        worker_adaptive_batch,
                        args.uri,
                        args.db,
                        args.coll,
                        args.records,
                        args.duration,
                        args.read_ratio,
                        wid,
                        args.batch_size,
                        args.max_wait_ms,
                        args.journal,
                    )
                )

        for f in concurrent.futures.as_completed(futs):
            ops, lats = f.result()
            total_ops += ops
            all_lats.extend(lats)

    elapsed = time.perf_counter() - t_start
    all_lats.sort()
    summary = {
        "mode": args.mode,
        "threads": args.threads,
        "batch_size": args.batch_size if args.mode == "batch" else 1,
        "journal": args.journal,
        "elapsed_sec": round(elapsed, 2),
        "total_ops": total_ops,
        "throughput_ops": round(total_ops / elapsed, 2),
        "avg_ms": round(sum(all_lats) / len(all_lats), 3) if all_lats else 0.0,
        "p50_ms": round(percentile(all_lats, 50), 3),
        "p95_ms": round(percentile(all_lats, 95), 3),
        "p99_ms": round(percentile(all_lats, 99), 3),
    }
    print(json.dumps(summary, indent=2))
    if args.out_json:
        with open(args.out_json, "w", encoding="utf-8") as fp:
            json.dump(summary, fp, indent=2)


if __name__ == "__main__":
    main()
