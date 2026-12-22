#!/usr/bin/env python3
"""
Collect WiredTiger cache eviction metrics, per-shard opcounters, and chunk distribution
from shard1 (27019), shard2 (27020), and mongos (27017).
"""

import argparse
import json
import time
from pymongo import MongoClient


def get_shard_metrics(port: int):
    c = MongoClient(f"mongodb://127.0.0.1:{port}/", directConnection=True, serverSelectionTimeoutMS=5000)
    ss = c.admin.command("serverStatus")
    c.close()
    wt_cache = ss.get("wiredTiger", {}).get("cache", {})
    wt_log = ss.get("wiredTiger", {}).get("log", {})
    ops = ss.get("opcounters", {})
    return {
        "opcounters": {
            "insert": int(ops.get("insert", 0)),
            "query": int(ops.get("query", 0)),
            "update": int(ops.get("update", 0)),
            "getmore": int(ops.get("getmore", 0)),
            "command": int(ops.get("command", 0)),
        },
        "wt_cache": {
            "max_bytes": int(wt_cache.get("maximum bytes configured", 0)),
            "bytes_in_cache": int(wt_cache.get("bytes currently in the cache", 0)),
            "dirty_bytes": int(wt_cache.get("tracked dirty bytes in the cache", 0)),
            "app_thread_pages_evicted": int(wt_cache.get("pages evicted by application threads", 0)),
            "app_thread_evict_time_us": int(wt_cache.get("application threads page eviction time (usecs)", 0)),
            "worker_pages_evicted": int(wt_cache.get("unmodified pages evicted", 0))
            + int(wt_cache.get("modified pages evicted", 0))
            - int(wt_cache.get("pages evicted by application threads", 0)),
            "modified_pages_evicted": int(wt_cache.get("modified pages evicted", 0)),
            "unmodified_pages_evicted": int(wt_cache.get("unmodified pages evicted", 0)),
            "pages_read_into_cache": int(wt_cache.get("pages read into cache", 0)),
            "pages_written_from_cache": int(wt_cache.get("pages written from cache", 0)),
            "eviction_calls_to_get_page": int(wt_cache.get("eviction calls to get a page", 0)),
            "pages_queued_for_eviction": int(wt_cache.get("pages queued for eviction", 0)),
            "cache_overflow_or_full_wait": int(wt_cache.get("application threads page read from disk to cache time (usecs)", 0)),
        },
        "wt_log": {
            "log_sync_ops": int(wt_log.get("log sync operations", 0)),
            "log_bytes_written": int(wt_log.get("log bytes written", 0)),
            "log_flush_ops": int(wt_log.get("log flush operations", 0)),
        },
    }


def get_shard_chunk_dist(db_name: str = "ycsb", coll_name: str = "usertable"):
    c = MongoClient("mongodb://127.0.0.1:27017/", serverSelectionTimeoutMS=5000)
    stats = c[db_name].command("collStats", coll_name)
    shards_info = {}
    for sname, sdata in stats.get("shards", {}).items():
        shards_info[sname] = {
            "count": int(sdata.get("count", 0)),
            "size_mb": round(sdata.get("size", 0) / (1024 * 1024), 2),
            "storage_mb": round(sdata.get("storageSize", 0) / (1024 * 1024), 2),
            "index_mb": round(sdata.get("totalIndexSize", 0) / (1024 * 1024), 2),
            "nchunks": int(sdata.get("nchunks", 0)),
        }
    c.close()
    return {
        "sharded": bool(stats.get("sharded", False)),
        "total_count": int(stats.get("count", 0)),
        "total_size_mb": round(stats.get("size", 0) / (1024 * 1024), 2),
        "total_storage_mb": round(stats.get("storageSize", 0) / (1024 * 1024), 2),
        "shards": shards_info,
    }


def diff_dict(d1, d2):
    out = {}
    for k in d2:
        if isinstance(d2[k], dict):
            out[k] = diff_dict(d1.get(k, {}), d2[k])
        else:
            out[k] = d2[k] - d1.get(k, 0)
    return out


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--window", type=int, default=0, help="If >0, measure delta over N seconds")
    parser.add_argument("--out", default="", help="Write JSON output to path")
    args = parser.parse_args()

    if args.window > 0:
        s1_a = get_shard_metrics(27019)
        s2_a = get_shard_metrics(27020)
        t1 = time.time()
        time.sleep(args.window)
        s1_b = get_shard_metrics(27019)
        s2_b = get_shard_metrics(27020)
        t2 = time.time()
        result = {
            "window_sec": round(t2 - t1, 2),
            "delta_shard1": diff_dict(s1_a, s1_b),
            "delta_shard2": diff_dict(s2_a, s2_b),
            "end_snapshot_shard1": s1_b["wt_cache"],
            "end_snapshot_shard2": s2_b["wt_cache"],
            "distribution": get_shard_chunk_dist(),
        }
    else:
        result = {
            "ts": time.time(),
            "shard1": get_shard_metrics(27019),
            "shard2": get_shard_metrics(27020),
            "distribution": get_shard_chunk_dist(),
        }

    txt = json.dumps(result, indent=2)
    print(txt)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fp:
            fp.write(txt)


if __name__ == "__main__":
    main()
