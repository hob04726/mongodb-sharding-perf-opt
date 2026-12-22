#!/usr/bin/env bash
set -euo pipefail

MODE="${1:-run}"
YCSB_HOME="/root/exp/tools/ycsb-mongodb-binding-0.17.0"
CP="${YCSB_HOME}/lib/*:${YCSB_HOME}/conf"
RES_DIR="/root/exp/results"
mkdir -p "$RES_DIR"

RECORDS="${RECORDS:-450000}"
FIELD_COUNT="${FIELD_COUNT:-10}"
FIELD_LEN="${FIELD_LEN:-400}"
THREADS="${THREADS:-32}"
MAX_SEC="${MAX_SEC:-35}"
OPS="${OPS:-5000000}"
BATCH_SIZE="${BATCH_SIZE:-1}"
MONGO_URL="${MONGO_URL:-mongodb://127.0.0.1:27017/ycsb?w=1&journal=false&maxPoolSize=256}"
TAG="${TAG:-test}"

# Standard YCSB Workload A (50% Read + 50% Update) with textbook 80/20 Pareto hotspot
# 20% of 2.33GB storage (~466MB) exceeds 1-shard 256MB WT cache (~1.8x), forcing heavy eviction,
# while fitting cleanly across 2 shards (512MB combined WT cache) after Hashed Sharding!
WORKLOAD_FILE="/tmp/ycsb_workload_${TAG}.prop"
cat << EOF > "$WORKLOAD_FILE"
recordcount=${RECORDS}
operationcount=${OPS}
workload=site.ycsb.workloads.CoreWorkload
fieldcount=${FIELD_COUNT}
fieldlength=${FIELD_LEN}
readallfields=true
readproportion=0.5
updateproportion=0.5
insertproportion=0
scanproportion=0
requestdistribution=hotspot
hotspotdatafraction=0.20
hotspotopnfraction=0.80
insertorder=ordered
zeropadding=10
measurementtype=hdrhistogram
hdrhistogram.percentiles=50,95,99
EOF

if [ "$MODE" = "load" ]; then
  echo "[YCSB:LOAD:${TAG}] Loading ${RECORDS} docs (${FIELD_COUNT}x${FIELD_LEN}B) with ${THREADS} threads..."
  java -Xmx1024m -cp "$CP" site.ycsb.Client \
    -load -db site.ycsb.db.MongoDbClient -s \
    -threads "$THREADS" \
    -P "$WORKLOAD_FILE" \
    -p mongodb.url="mongodb://127.0.0.1:27017/ycsb?w=1&journal=false&maxPoolSize=128" \
    -p batchsize=500 \
    -p mongodb.upsert=false \
    -p status.interval=10 \
    2>&1 | tee "${RES_DIR}/ycsb_load_${TAG}.log"
else
  echo "[YCSB:RUN:${TAG}] threads=${THREADS} max_sec=${MAX_SEC}s batch=${BATCH_SIZE}"
  java -Xmx1024m -cp "$CP" site.ycsb.Client \
    -t -db site.ycsb.db.MongoDbClient -s \
    -threads "$THREADS" \
    -P "$WORKLOAD_FILE" \
    -p maxexecutiontime="$MAX_SEC" \
    -p mongodb.url="$MONGO_URL" \
    -p batchsize="$BATCH_SIZE" \
    -p mongodb.upsert=false \
    -p status.interval=10 \
    2>&1 | tee "${RES_DIR}/ycsb_run_${TAG}.log"
fi
