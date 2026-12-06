#!/bin/sh
# Run the probe against real JVMs on this machine (needs a JDK; run as root to
# also see JVMs owned by other users). Starts two test JVMs (G1 with -Xmx128m,
# Parallel with default heap), runs the probe, prints a summary, stops them.
#
#   sudo sh tests/run_probe_live.sh
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
OUT="$HERE/out/live"; mkdir -p "$OUT"
javac -d "$OUT" "$HERE/jvm/Load.java"
java -Xmx128m -Xms128m -XX:+UseG1GC -cp "$OUT" Load >/dev/null 2>&1 & P1=$!
java -XX:+UseParallelGC -XX:+HeapDumpOnOutOfMemoryError -XX:HeapDumpPath=/var/tmp -cp "$OUT" Load >/dev/null 2>&1 & P2=$!
trap 'kill $P1 $P2 2>/dev/null || true' EXIT
sleep 4
python3 "$HERE/../roles/java_capacity_assess/files/java_capacity_probe.py" --sample-seconds 6 --samples 6 > "$OUT/probe.json"
python3 - "$OUT/probe.json" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
for j in d["jvms"]:
    print("pid %(pid)s %(label)s gc=%(gc_policy)s heap_max=%(heap_max_mb)s MB old_floor=%(old_floor_pct)s%% gc_window=%(gc_overhead_window_pct)s%%" % dict(
        (k, j.get(k)) for k in ("pid", "label", "gc_policy", "heap_max_mb", "old_floor_pct", "gc_overhead_window_pct")))
print("findings:", d["summary"])
PY
echo "Full output: $OUT/probe.json"
