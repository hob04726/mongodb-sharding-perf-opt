#!/usr/bin/env python3
"""
Parse YCSB stdout logs into a structured CSV/JSON summary table.
"""

import glob
import json
import os
import re
import sys
import csv


def parse_ycsb_log(path: str):
    data = {
        "file": os.path.basename(path),
        "throughput_ops": None,
        "runtime_ms": None,
        "read_ops": 0,
        "read_avg_ms": None,
        "read_p50_ms": None,
        "read_p95_ms": None,
        "read_p99_ms": None,
        "update_ops": 0,
        "update_avg_ms": None,
        "update_p50_ms": None,
        "update_p95_ms": None,
        "update_p99_ms": None,
        "insert_ops": 0,
        "insert_avg_ms": None,
        "insert_p50_ms": None,
        "insert_p95_ms": None,
        "insert_p99_ms": None,
    }
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            line = line.strip()
            m = re.match(r"^\[([A-Z-]+)\],\s+([^,]+),\s+([0-9.eE+-]+)$", line)
            if not m:
                continue
            sec, metric, val = m.group(1), m.group(2).strip(), float(m.group(3))
            if sec == "OVERALL":
                if metric == "Throughput(ops/sec)":
                    data["throughput_ops"] = round(val, 2)
                elif metric == "RunTime(ms)":
                    data["runtime_ms"] = round(val, 2)
            elif sec in ("READ", "UPDATE", "INSERT"):
                prefix = sec.lower()
                if metric == "Operations":
                    data[f"{prefix}_ops"] = int(val)
                elif metric == "AverageLatency(us)":
                    data[f"{prefix}_avg_ms"] = round(val / 1000.0, 3)
                elif metric == "50thPercentileLatency(us)":
                    data[f"{prefix}_p50_ms"] = round(val / 1000.0, 3)
                elif metric == "95thPercentileLatency(us)":
                    data[f"{prefix}_p95_ms"] = round(val / 1000.0, 3)
                elif metric == "99thPercentileLatency(us)":
                    data[f"{prefix}_p99_ms"] = round(val / 1000.0, 3)
    return data


def main():
    res_dir = sys.argv[1] if len(sys.argv) > 1 else "results"
    files = sorted(glob.glob(os.path.join(res_dir, "ycsb_run_*.log")))
    rows = [parse_ycsb_log(f) for f in files]
    out_csv = os.path.join(res_dir, "ycsb_summary.csv")
    if rows:
        with open(out_csv, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
    print(json.dumps(rows, indent=2))


if __name__ == "__main__":
    main()
