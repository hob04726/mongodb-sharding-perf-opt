#!/usr/bin/env bash
set -euo pipefail

ACTION="${1:-status}"
WT_CACHE_GB="${WT_CACHE_GB:-0.25}"
WT_ENGINE_CFG="${WT_ENGINE_CFG:-}"
WT_COMPRESSOR="${WT_COMPRESSOR:-snappy}"
WT_SYNCDELAY="${WT_SYNCDELAY:-60}"
WT_LOG_COMP="${WT_LOG_COMP:-snappy}"

BIN="/root/exp/bin"
DATA="/root/exp/data"
LOGS="/root/exp/logs"

stop_all() {
  echo "[Cluster] Stopping mongos and mongod processes..."
  pkill -9 -f "/root/exp/bin/mongos" 2>/dev/null || true
  pkill -f "/root/exp/bin/mongod" 2>/dev/null || true
  for i in $(seq 1 60); do
    if ! pgrep -f "/root/exp/bin/mongo[ds]" >/dev/null 2>&1; then
      break
    fi
    sleep 0.5
  done
  rm -f /tmp/mongodb-*.sock 2>/dev/null || true
  echo "[Cluster] All stopped."
}

start_nodes() {
  mkdir -p "$DATA"/{cfg,shard1,shard2} "$LOGS"

  echo "[Cluster] Starting configsvr (port 27018, cache=${WT_CACHE_GB}GB)..."
  "$BIN/mongod" \
    --configsvr --replSet cfgRS --port 27018 --bind_ip 127.0.0.1 \
    --dbpath "$DATA/cfg" --logpath "$LOGS/cfg.log" --fork \
    --wiredTigerCacheSizeGB "$WT_CACHE_GB"

  EXTRA_SHARD_ARGS=()
  if [ -n "$WT_ENGINE_CFG" ]; then
    EXTRA_SHARD_ARGS+=(--wiredTigerEngineConfigString "$WT_ENGINE_CFG")
  fi

  echo "[Cluster] Starting shard1 (port 27019, cache=${WT_CACHE_GB}GB, compressor=${WT_COMPRESSOR}, syncdelay=${WT_SYNCDELAY})..."
  "$BIN/mongod" \
    --shardsvr --replSet shard1RS --port 27019 --bind_ip 127.0.0.1 \
    --dbpath "$DATA/shard1" --logpath "$LOGS/shard1.log" --fork \
    --wiredTigerCacheSizeGB "$WT_CACHE_GB" \
    --wiredTigerCollectionBlockCompressor "$WT_COMPRESSOR" \
    --wiredTigerJournalCompressor "$WT_LOG_COMP" \
    --syncdelay "$WT_SYNCDELAY" \
    "${EXTRA_SHARD_ARGS[@]}"

  echo "[Cluster] Starting shard2 (port 27020, cache=${WT_CACHE_GB}GB, compressor=${WT_COMPRESSOR}, syncdelay=${WT_SYNCDELAY})..."
  "$BIN/mongod" \
    --shardsvr --replSet shard2RS --port 27020 --bind_ip 127.0.0.1 \
    --dbpath "$DATA/shard2" --logpath "$LOGS/shard2.log" --fork \
    --wiredTigerCacheSizeGB "$WT_CACHE_GB" \
    --wiredTigerCollectionBlockCompressor "$WT_COMPRESSOR" \
    --wiredTigerJournalCompressor "$WT_LOG_COMP" \
    --syncdelay "$WT_SYNCDELAY" \
    "${EXTRA_SHARD_ARGS[@]}"

  sleep 2
}

init_rs_if_needed() {
  echo "[Cluster] Initializing replica sets..."
  "$BIN/mongosh" --quiet --port 27018 --eval '
    try { rs.status(); } catch(e) {
      rs.initiate({_id: "cfgRS", configsvr: true, members: [{_id: 0, host: "127.0.0.1:27018"}]});
    }
  ' >/dev/null
  "$BIN/mongosh" --quiet --port 27019 --eval '
    try { rs.status(); } catch(e) {
      rs.initiate({_id: "shard1RS", members: [{_id: 0, host: "127.0.0.1:27019"}]});
    }
  ' >/dev/null
  "$BIN/mongosh" --quiet --port 27020 --eval '
    try { rs.status(); } catch(e) {
      rs.initiate({_id: "shard2RS", members: [{_id: 0, host: "127.0.0.1:27020"}]});
    }
  ' >/dev/null

  # Wait until all 3 RS elect PRIMARY
  for p in 27018 27019 27020; do
    for i in $(seq 1 30); do
      if "$BIN/mongosh" --quiet --port "$p" --eval 'quit(db.hello().isWritablePrimary ? 0 : 1)' >/dev/null 2>&1; then
        break
      fi
      sleep 1
    done
  done
  echo "[Cluster] All replica sets are PRIMARY."
}

start_mongos() {
  echo "[Cluster] Starting mongos (port 27017)..."
  "$BIN/mongos" \
    --configdb "cfgRS/127.0.0.1:27018" --port 27017 --bind_ip 127.0.0.1 \
    --logpath "$LOGS/mongos.log" --fork
  sleep 2

  "$BIN/mongosh" --quiet --port 27017 --eval '
    var shards = db.adminCommand({listShards: 1}).shards.map(s => s._id);
    if (!shards.includes("shard1RS")) sh.addShard("shard1RS/127.0.0.1:27019");
    if (!shards.includes("shard2RS")) sh.addShard("shard2RS/127.0.0.1:27020");
    sh.enableSharding("ycsb");
  '
  echo "[Cluster] mongos ready with shards."
}

case "$ACTION" in
  fresh)
    stop_all
    rm -rf "$DATA"/{cfg,shard1,shard2} "$LOGS"/*.log
    start_nodes
    init_rs_if_needed
    start_mongos
    ;;
  restart)
    stop_all
    start_nodes
    init_rs_if_needed
    start_mongos
    ;;
  stop)
    stop_all
    ;;
  shard_range)
    echo "[Cluster] Configuring BASELINE Range Sharding on ycsb.usertable {_id: 1} (no pre-split, single-shard hotspot)..."
    "$BIN/mongosh" --quiet --port 27017 --eval '
      db.getSiblingDB("ycsb").usertable.drop();
      sh.enableSharding("ycsb");
      sh.stopBalancer();
      sh.shardCollection("ycsb.usertable", {_id: 1});
      printjson(db.getSiblingDB("config").chunks.aggregate([
        {$group: {_id: "$shard", chunks: {$sum: 1}}}
      ]).toArray());
    '
    ;;
  shard_hashed)
    echo "[Cluster] Configuring OPTIMIZED Hashed Sharding on ycsb.usertable {_id: hashed} (32 pre-split chunks)..."
    "$BIN/mongosh" --quiet --port 27017 --eval '
      db.getSiblingDB("ycsb").usertable.drop();
      sh.enableSharding("ycsb");
      sh.stopBalancer();
      sh.shardCollection("ycsb.usertable", {_id: "hashed"}, false, {numInitialChunks: 32});
      printjson(db.getSiblingDB("config").chunks.aggregate([
        {$group: {_id: "$shard", chunks: {$sum: 1}}}
      ]).toArray());
    '
    ;;
  status)
    pgrep -af "/root/exp/bin/mongo" || echo "No mongo processes running"
    ;;
  *)
    echo "Usage: $0 {fresh|restart|stop|shard_range|shard_hashed|status}"
    exit 1
    ;;
esac
