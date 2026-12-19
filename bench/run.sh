#!/usr/bin/env bash
# Benchmark docker-squeeze on 5 popular server images (nginx, redis, postgres,
# mysql, mongo): memory and performance WITHOUT vs WITH squeezing.
#
#   bench/run.sh                        # results in ./bench-results/
#   BENCH_SWAP=3G bench/run.sh          # Docker Desktop: add a temporary swapfile in its VM
#
# Needs Docker on a cgroup v2 host (or Docker Desktop) and ~3 GB of free RAM.
# Starts containers named sq-* and a network "sqbench"; removes them at the end.
# BENCH_SWAP creates a swapfile in /var/lib of the Docker host's root namespace:
# meant for Docker Desktop's VM. On a real Linux host, leave it unset.
set -u
export MSYS_NO_PATHCONV=1           # Git Bash on Windows: don't rewrite /var/run/... paths
OUT=${OUT:-./bench-results}
SQ=${SQ_IMAGE:-ghcr.io/enzopenisson/docker-squeeze:latest}
MINUTES=${BENCH_MINUTES:-12}        # how long to squeeze
SQ_ARGS=${BENCH_SQUEEZE_ARGS:---interval 3 --reclaim-ratio 0.02}   # faster than the defaults
mkdir -p "$OUT"; rm -f "$OUT"/*.txt "$OUT"/*.log
NET=sqbench
L="--label squeeze.enabled=true"
log() { echo "[$(date +%H:%M:%S)] $*" | tee -a "$OUT/progress.txt"; }

status() {  # memory table for the 5 bench containers
  docker run --rm --privileged --cgroupns=host --pid=host \
    -v /var/run/docker.sock:/var/run/docker.sock:ro -v /sys/fs/cgroup:/sys/fs/cgroup:ro \
    $SQ status | grep -E "CONTAINER|sq-(nginx|redis|postgres|mysql|mongo)"
}

cleanup() {
  log "cleanup"
  docker rm -f sq-nginx sq-redis sq-postgres sq-mysql sq-mongo sq-squeezer >/dev/null 2>&1
  docker network rm $NET >/dev/null 2>&1
  if [ -n "${BENCH_SWAP:-}" ]; then
    docker run --rm --privileged --pid=host alpine nsenter -t 1 -m -- sh -c \
      'swapoff /var/lib/squeeze-bench.swap 2>/dev/null; rm -f /var/lib/squeeze-bench.swap; echo swaps left: $(tail -n +2 /proc/swaps | wc -l)' | tee -a "$OUT/progress.txt"
  fi
}
trap cleanup EXIT

log "pull images"
for i in nginx:alpine redis:7-alpine postgres:17-alpine mysql:8.4 mongo:7 httpd:alpine alpine mariadb:11 curlimages/curl $SQ; do docker pull -q $i >/dev/null; done

if [ -n "${BENCH_SWAP:-}" ]; then
  log "temporary $BENCH_SWAP swapfile"
  docker run --rm --privileged --pid=host alpine nsenter -t 1 -m -- sh -c \
    "fallocate -l $BENCH_SWAP /var/lib/squeeze-bench.swap && chmod 600 /var/lib/squeeze-bench.swap && mkswap /var/lib/squeeze-bench.swap >/dev/null && swapon /var/lib/squeeze-bench.swap && tail -n +2 /proc/swaps" | tee -a "$OUT/progress.txt"
fi

log "start containers"
docker network create $NET >/dev/null
docker run -d --name sq-nginx    --network $NET $L nginx:alpine >/dev/null
docker run -d --name sq-redis    --network $NET $L redis:7-alpine redis-server --enable-debug-command yes >/dev/null
docker run -d --name sq-postgres --network $NET $L -e POSTGRES_PASSWORD=pw postgres:17-alpine >/dev/null
docker run -d --name sq-mysql    --network $NET $L -e MYSQL_ROOT_PASSWORD=pw mysql:8.4 >/dev/null
docker run -d --name sq-mongo    --network $NET $L mongo:7 >/dev/null

log "wait for databases"
for i in $(seq 1 90); do docker exec sq-postgres pg_isready -U postgres >/dev/null 2>&1 && break; sleep 2; done
for i in $(seq 1 90); do docker exec sq-mysql mysql -uroot -ppw -h127.0.0.1 -e "select 1" >/dev/null 2>&1 && break; sleep 2; done
for i in $(seq 1 90); do docker exec sq-mongo mongosh --quiet --eval "db.runCommand({ping:1}).ok" >/dev/null 2>&1 && break; sleep 2; done

log "load data"
docker exec sq-nginx sh -c 'mkdir -p /usr/share/nginx/html/f && for i in $(seq 1 200); do head -c 1048576 /dev/urandom > /usr/share/nginx/html/f/$i.bin; done; cat /usr/share/nginx/html/f/* > /dev/null'
docker exec sq-redis redis-cli DEBUG POPULATE 500000 key 100 >/dev/null
docker exec -e PGPASSWORD=pw sq-postgres pgbench -i -s 30 -q -U postgres postgres >/dev/null 2>&1
docker exec sq-mysql mysql -uroot -ppw -h127.0.0.1 -e "CREATE DATABASE bench; CREATE TABLE bench.t (id INT PRIMARY KEY, v CHAR(100)); SET SESSION cte_max_recursion_depth=1000000; INSERT INTO bench.t WITH RECURSIVE s(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM s WHERE n<1000000) SELECT n, REPEAT('x',100) FROM s;" 2>/dev/null
docker exec sq-mongo mongosh --quiet bench --eval 'let b=[];for(let i=0;i<500000;i++){b.push({_id:i,v:"x".repeat(200)});if(b.length==10000){db.t.insertMany(b);b=[]}}' >/dev/null

log "settle 2 min"
sleep 120

bench() {  # $1 = label
  local f="$OUT/bench-$1.txt"; : > "$f"
  echo "## nginx (ab -n 20000 -c 10, index page)" >> "$f"
  docker run --rm --network $NET httpd:alpine ab -q -n 20000 -c 10 http://sq-nginx/ 2>/dev/null | grep -E "Requests per second|Time per request:.*\(mean\)|  50%|  99%|100%" >> "$f"
  echo "## nginx (200 x 1 MB files, sequential curl)" >> "$f"
  docker run --rm --network $NET curlimages/curl -s -o /dev/null -w '%{time_total}\n' "http://sq-nginx/f/[1-200].bin" | awk '{s+=$1} END {printf "200 files: %.1f ms\n", s*1000}' >> "$f"
  echo "## redis (redis-benchmark GET/SET)" >> "$f"
  docker run --rm --network $NET redis:7-alpine redis-benchmark -h sq-redis -t set,get -n 200000 -r 500000 -q 2>/dev/null | tr '\r' '\n' | grep -E "^(SET|GET):.*requests per second" >> "$f"
  echo "## postgres (pgbench -S -T 20 -c 4)" >> "$f"
  docker run --rm --network $NET -e PGPASSWORD=pw postgres:17-alpine pgbench -S -T 20 -c 4 -j 2 -h sq-postgres -U postgres postgres 2>/dev/null | grep -E "latency average|^tps" >> "$f"
  echo "## mysql (mariadb-slap, 20000 primary-key lookups, c=4)" >> "$f"
  docker run --rm --network $NET mariadb:11 mariadb-slap -h sq-mysql -uroot -ppw --skip-ssl --no-drop --create-schema=bench --concurrency=4 --iterations=1 --number-of-queries=40000 --delimiter=";" --query="SET @r = FLOOR(1 + RAND() * 1000000);SELECT v FROM t WHERE id = @r" 2>/dev/null | grep -E "Average number of seconds" >> "$f"
  echo "## mongo (20000 findOne by random _id)" >> "$f"
  docker run --rm --network $NET mongo:7 mongosh --quiet --host sq-mongo bench --eval 'const n=20000,t=Date.now();for(let i=0;i<n;i++){db.t.findOne({_id:Math.floor(Math.random()*500000)})};print("us/op: "+((Date.now()-t)*1000/n).toFixed(1))' >> "$f"
}

log "WITHOUT: memory"
status | tee "$OUT/mem-without.txt"
log "WITHOUT: benchmark"
bench without
log "memory after benchmark"
status | tee "$OUT/mem-without-after-bench.txt"

log "settle 2 min, then squeeze for $MINUTES min"
sleep 120
docker run -d --name sq-squeezer --privileged --cgroupns=host --pid=host \
  -v /var/run/docker.sock:/var/run/docker.sock:ro -v /sys/fs/cgroup:/sys/fs/cgroup:rw \
  $SQ -v run $SQ_ARGS --no-record >/dev/null
for m in $(seq 1 $MINUTES); do
  sleep 60
  { echo "--- minute $m"; status | grep sq-; } >> "$OUT/mem-timeline.txt"
  log "squeeze minute $m"
done
docker logs sq-squeezer > "$OUT/squeezer.log" 2>&1
docker rm -f sq-squeezer >/dev/null

log "WITH: memory"
status | tee "$OUT/mem-with.txt"
log "WITH: benchmark, 1st run (cold)"
bench with-cold
log "WITH: benchmark, 2nd run (warm)"
bench with-warm
status | tee "$OUT/mem-with-after-bench.txt"
log "done"
