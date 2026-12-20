#!/usr/bin/env bash
# Latency WHILE squeezing: does docker-squeeze slow down the app it squeezes?
#
# The app (python, labelled squeeze.enabled=true) holds:
#   - a hot set (HOT_MB of heap) touched every second   -> must never get slower
#   - a periodic set (PERIODIC_MB of heap + FILE_MB of file cache) touched every
#     PERIOD seconds, like an app that syncs on a schedule: idle between tasks, then all used
# and prints how long each pass took. Each phase starts a fresh app and runs
# PHASE_MIN minutes: no squeezer, then each image in SQ_IMAGES.
#
#   BENCH_SWAP=3G bench/latency.sh       # Docker Desktop: heaps need swap
#   SQ_IMAGES="docker-squeeze:dev" PHASE_MIN=30 bench/latency.sh
#
# Results in ./bench-results/latency/latency-*.txt. Removes its containers (sq-lat-*) at the end.
set -u
export MSYS_NO_PATHCONV=1
OUT=${OUT:-./bench-results/latency}   # own folder: bench/run.sh wipes ./bench-results/*.txt
SQ_IMAGES=${SQ_IMAGES:-"ghcr.io/enzopenisson/docker-squeeze:0.3.0 docker-squeeze:dev"}
SQ_ARGS=${BENCH_SQUEEZE_ARGS:---interval 3 --reclaim-ratio 0.02}   # same as bench/run.sh
PHASE_MIN=${PHASE_MIN:-20}
HOT_MB=${HOT_MB:-50}; PERIODIC_MB=${PERIODIC_MB:-250}; FILE_MB=${FILE_MB:-100}; PERIOD=${PERIOD:-180}
mkdir -p "$OUT"
log() { echo "[$(date +%H:%M:%S)] $*" | tee -a "$OUT/latency-progress.txt"; }

cleanup() {
  docker rm -f sq-lat-app sq-lat-squeezer >/dev/null 2>&1
  if [ -n "${BENCH_SWAP:-}" ]; then
    docker run --rm --privileged --pid=host alpine nsenter -t 1 -m -- sh -c \
      'swapoff /var/lib/squeeze-lat.swap 2>/dev/null; rm -f /var/lib/squeeze-lat.swap; echo swaps left: $(tail -n +2 /proc/swaps | wc -l)' | tee -a "$OUT/latency-progress.txt"
  fi
}
trap cleanup EXIT

APP='
import os, sys, time
MB = 1 << 20
hot = bytearray(os.urandom(HOT * MB))
per = bytearray(os.urandom(PER * MB))
with open("/data.bin", "wb") as f:
    f.write(os.urandom(FILE * MB))
def touch(b):
    for i in range(0, len(b), 4096):
        b[i] = (b[i] + 1) & 255
def read_file():
    with open("/data.bin", "rb") as f:
        while f.read(MB):
            pass
read_file()
print("ready", flush=True)
start = time.time(); last = start
while True:
    t = time.perf_counter(); touch(hot)
    print("hot %.3f %.3f" % (time.time() - start, (time.perf_counter() - t) * 1000), flush=True)
    if time.time() - last >= PERIOD:
        last = time.time()
        t = time.perf_counter(); touch(per); read_file()
        print("periodic %.3f %.3f" % (time.time() - start, (time.perf_counter() - t) * 1000), flush=True)
    time.sleep(1)
'

phase() {  # $1 = name, $2 = squeezer image or "none"
  local name=$1 img=$2 f="$OUT/latency-$1.txt"
  log "phase $name: start app"
  docker rm -f sq-lat-app >/dev/null 2>&1
  docker run -d --name sq-lat-app --label squeeze.enabled=true \
    -e HOT=$HOT_MB -e PER=$PERIODIC_MB -e FILE=$FILE_MB -e PERIOD=$PERIOD python:3.12-alpine \
    python -c "import os; HOT,PER,FILE,PERIOD=(int(os.environ[k]) for k in ('HOT','PER','FILE','PERIOD'));$APP" >/dev/null
  until docker logs sq-lat-app 2>&1 | grep -q ready; do sleep 2; done
  if [ "$img" != none ]; then
    docker run -d --name sq-lat-squeezer --privileged --cgroupns=host --pid=host \
      -v /var/run/docker.sock:/var/run/docker.sock:ro -v /sys/fs/cgroup:/sys/fs/cgroup:rw \
      $img -v run $SQ_ARGS --no-record --metrics-port 9411 >/dev/null
  fi
  : > "$OUT/latency-$name-mem.txt"
  local end=$(( $(date +%s) + PHASE_MIN * 60 ))
  while [ "$(date +%s)" -lt "$end" ]; do
    echo "$(date +%s) $(docker exec sq-lat-app cat /sys/fs/cgroup/memory.current)" >> "$OUT/latency-$name-mem.txt"
    sleep 30
  done
  docker logs sq-lat-app 2>/dev/null | grep -E '^(hot|periodic) ' > "$f"
  if [ "$img" != none ]; then
    docker exec sq-lat-squeezer python -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:9411/metrics').read().decode())" \
      | grep -v '^#' > "$OUT/latency-$name-metrics.txt"
    docker logs sq-lat-squeezer > "$OUT/latency-$name-squeezer.log" 2>&1
    docker rm -f sq-lat-squeezer >/dev/null
  fi
  docker rm -f sq-lat-app >/dev/null
}

log "pull images"
for i in python:3.12-alpine alpine; do docker pull -q $i >/dev/null; done
if [ -n "${BENCH_SWAP:-}" ]; then
  log "temporary $BENCH_SWAP swapfile"
  docker run --rm --privileged --pid=host alpine nsenter -t 1 -m -- sh -c \
    "fallocate -l $BENCH_SWAP /var/lib/squeeze-lat.swap && chmod 600 /var/lib/squeeze-lat.swap && mkswap /var/lib/squeeze-lat.swap >/dev/null && swapon /var/lib/squeeze-lat.swap && tail -n +2 /proc/swaps" | tee -a "$OUT/latency-progress.txt"
fi

[ "${BASELINE:-1}" = 1 ] && phase none none   # BASELINE=0 skips the no-squeezer phase
n=0
for img in $SQ_IMAGES; do n=$((n+1)); phase "sq$n" "$img"; echo "sq$n = $img" >> "$OUT/latency-progress.txt"; done
log "done"
