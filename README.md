<p align="center">
  <img src="docs/assets/logo.svg" width="112" alt="docker-squeeze logo: a container pressed from both sides">
</p>

<h1 align="center">docker-squeeze</h1>

<p align="center">
  <b>Give your Docker containers only the memory they actually use, then find out what their memory limits should be.</b>
</p>

<p align="center">
  <a href="https://enzopenisson.github.io/docker-squeeze/">Website</a> ·
  <a href="#2-quick-start-nas-or-any-linux-server">Quick start</a> ·
  <a href="#3-benchmark-what-to-expect">Benchmark</a> ·
  <a href="https://github.com/enzopenisson/docker-squeeze/pkgs/container/docker-squeeze">Docker image</a>
</p>

<p align="center">
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/memory-timeline-dark.svg">
  <img src="docs/assets/memory-timeline-light.svg" width="640" alt="Line chart: total memory of 5 idle containers falls from 3,007 MB to 201 MB in 12 minutes">
</picture>
</p>

Containers hold on to memory they don't need: files they read once, startup data, caches nobody looks at again. The kernel only frees it when the whole machine runs short. docker-squeeze frees it a little at a time, one container at a time, and stops as soon as an app has to wait for memory. After a day it can tell you what `mem_limit` to set for each service, based on what it actually used.

It never sets a memory limit, so it can't cause an out-of-memory kill; the worst case is a short slowdown. It only touches containers you label `squeeze.enabled=true`. It runs as one container (pure Python, no dependencies), with images for amd64 and arm64.

The approach comes from Meta's Senpai / TMO, which frees memory based on how long programs wait for it. docker-squeeze applies it to Docker and Docker Compose.

---

## Contents

1. [Will it work on my machine?](#1-will-it-work-on-my-machine)
2. [Quick start (NAS or any Linux server)](#2-quick-start-nas-or-any-linux-server)
3. [Benchmark: what to expect](#3-benchmark-what-to-expect)
4. [Command cheat sheet](#4-command-cheat-sheet)
5. [Which containers to squeeze](#5-which-containers-to-squeeze)
6. [Settings](#6-settings)
7. [Troubleshooting](#7-troubleshooting)
8. [Stop or uninstall](#8-stop-or-uninstall)
9. [Other ways to install](#9-other-ways-to-install)
10. [How it works](#10-how-it-works)
11. [Caveats](#11-caveats)
12. [Development](#12-development)

---

## 1. Will it work on my machine?

You need Linux with cgroup v2 and kernel 5.19 or newer. Log in over SSH and run:

```bash
stat -fc %T /sys/fs/cgroup     # must print: cgroup2fs
uname -r                       # must be 5.19 or newer, e.g. 6.1.0
cat /proc/swaps                # shows your swap (see below)
```

| What you see | Meaning |
|---|---|
| `cgroup2fs` and kernel ≥ 5.19 | ✅ Works. |
| `tmpfs` | ❌ cgroup v1: not supported (most Synology DSM and QNAP QTS systems). |
| kernel below 5.19 | ❌ Too old: the kernel can't do on-demand memory freeing. |
| `cat /proc/swaps` shows lines under the header | ✅ Swap is on: both page cache and app memory (heaps) can be freed. |
| `cat /proc/swaps` shows only the header | ⚠️ No swap: only page cache can be freed. App memory stays where it is. |

Tested: NAS (kernel 6.18), Docker Desktop on Windows ([see below](#docker-desktop-windows--macos)). Should work (cgroup v2 and a recent kernel by default): Debian 12+, Ubuntu 22.04+, Fedora, RHEL 9, TrueNAS SCALE, Unraid 7.

`swapon --show` gives the same information, but on many systems only root can run it (`sudo swapon --show`).

---

## 2. Quick start (NAS or any Linux server)

Setting it up takes about 10 minutes. After that it runs on its own.

### Step 1: Look at your containers

```bash
sudo docker run --rm --privileged --cgroupns=host --pid=host \
  -v /var/run/docker.sock:/var/run/docker.sock:ro \
  -v /sys/fs/cgroup:/sys/fs/cgroup:ro \
  ghcr.io/enzopenisson/docker-squeeze:0.4.0 status
```

This only reads; it changes nothing. You should see a table like this one, from the [benchmark](#3-benchmark-what-to-expect) containers:

```
CONTAINER                       CURRENT     ANON     FILE   PSI10  RECLAIM    LABEL
sq-mongo                           380M     299M      77M   0.00%  yes        on
sq-mysql                           743M     558M     175M   0.00%  yes        on
sq-postgres                        781M     4.0M     753M   0.00%  yes        on
sq-redis                           103M      88M      14M   0.00%  yes        on
sq-nginx                           182M     2.6M     173M   0.00%  yes        on
```

| Column | Meaning |
|---|---|
| `CURRENT` | memory the container uses right now |
| `ANON` | app memory (heap). Can only shrink if you have swap. |
| `FILE` | page cache: files the container read. Cheap to free. |
| `PSI10` | % of time the container waited for memory over the last 10 s. `0.00%` = no strain. |
| `RECLAIM` | `yes` = docker-squeeze can work on this container |
| `LABEL` | `on` = opted in, `off` = opted out, `-` = no label |

A container with a random name such as `interesting_kirch` is the `status` check itself. You can ignore it.

### Step 2: Choose containers and add the label

Pick containers with a lot of `FILE` (or a lot of `ANON`, if you have swap) that requests don't constantly pass through. [Which containers to squeeze](#5-which-containers-to-squeeze) has examples.

Add the label to each chosen container's compose file, then redeploy that container:

```yaml
services:
  postgres:
    image: postgres:17-alpine
    # ...everything else unchanged...
    labels:
      squeeze.enabled: "true"
```

If the service already has a `labels:` block, add the line inside it. Docker reads labels only when it creates a container, so the container has to be redeployed (`docker compose up -d`, or "redeploy" / "update" in your NAS's Docker app).

For containers started with `docker run`, add `--label squeeze.enabled=true` and recreate them.

Check the labels, replacing the names with yours:

```bash
for c in postgres mysql mongo; do echo "$c: $(sudo docker inspect $c --format '{{index .Config.Labels "squeeze.enabled"}}')"; done
```

Each line must end with `true`.

### Step 3: Start docker-squeeze (dry run)

Use [`deploy/docker-compose.yml`](deploy/docker-compose.yml). Paste it into your NAS's Docker "Project" / compose screen, or on a server:

```bash
mkdir docker-squeeze && cd docker-squeeze
# copy deploy/docker-compose.yml from this repo into this folder, then:
sudo docker compose up -d
```

> ⚠️ Use the file in `deploy/`, not the one at the root of the repo. The root one builds from source code and doesn't start in dry-run.

Here is the file:

```yaml
services:
  docker-squeeze:
    image: ghcr.io/enzopenisson/docker-squeeze:0.4.0
    container_name: docker-squeeze
    restart: unless-stopped
    privileged: true          # it writes into other containers' memory settings
    cgroup: host              # sees the host's containers
    pid: host
    command: ["-v", "run", "--dry-run", "--metrics-port", "9411"]
    ports:
      - "127.0.0.1:9411:9411" # metrics; use "9411:9411" to reach them from your network
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock:ro
      - /sys/fs/cgroup:/sys/fs/cgroup:rw
      - squeeze-data:/var/lib/docker-squeeze
    labels:
      squeeze.enabled: "false"   # never squeeze itself

volumes:
  squeeze-data:
```

It runs privileged because it writes to other containers' memory settings. Read the file before deploying it.

Check that it started and found your containers:

```bash
sudo docker logs docker-squeeze 2>&1 | head -8
```

```
INFO swap: 3.0G, zswap off
INFO metrics on :9411/metrics
INFO docker-squeeze 0.1.0 started (labelled squeeze.enabled=true containers, interval 6s)
INFO sq-postgres: squeezing (target pressure 0.100%, ratio 0.200%/tick, floor 16M, DRY RUN)
INFO sq-postgres: [dry-run] would reclaim 1.9M (current 941M, pressure 0.0000%)
```

`would reclaim 1.9M` is 0.2% of the container's 941M: the default step. In dry-run the same line repeats, because nothing is actually freed. If the host has no swap, the first line is a `WARNING host has no swap` instead.

There should be one `squeezing (…)` line per labelled container. List them with:

```bash
sudo docker logs docker-squeeze 2>&1 | grep "squeezing ("
```

New labelled containers are picked up within 30 seconds, with no restart needed.

### Step 4: Go live

When the dry-run lines look right, remove `"--dry-run"` from `command:`:

```yaml
    command: ["-v", "run", "--metrics-port", "9411"]
```

and redeploy (`sudo docker compose up -d`). Then watch it:

```bash
sudo docker logs -f docker-squeeze 2>&1 | grep postgres    # Ctrl-C stops watching, not docker-squeeze
```

```
DEBUG sq-postgres: reclaim 13M -> freed 13M                                            <- taking unused memory
DEBUG sq-postgres: pressure 0.1130% >= target, backing off                             <- the app needed some: stop
DEBUG sq-postgres: holding off after backoff (9 ticks left, pressure 0.0000%)          <- wait before trying again
```

It's slow on purpose. Memory roughly halves every 35 minutes until each container reaches what it really uses, usually within 1–2 hours. After that you'll mostly see `backing off` and `holding off` lines, which means the container has settled.

### Step 5: See what you gained

After 1–2 hours, run the `status` command from step 1 again, plus:

```bash
free -m
```

Compare `CURRENT` with the first run. In `free -m`, `available` should be higher than before. The [benchmark](#3-benchmark-what-to-expect) shows the kind of numbers to expect.

> If your swap is zram (compressed memory, common on NAS systems), freed app memory moves into zram instead of disappearing. It still takes RAM, compressed to about a third of its size, so the machine gains less than the container's drop suggests. Freed page cache is a full gain.

### Step 6: Get memory-limit recommendations (after a day)

docker-squeeze records each container's memory once a minute. After at least 24 hours, run:

```bash
sudo docker exec docker-squeeze docker-squeeze advise
```

```
SERVICE                              p50     p95     max anon max    peak   reserve   limit  CONFIDENCE
-------------------------------------------------------------------------------------------------------
shop/db                             900M    900M    900M     630M    1.3G     1040m   1360m  medium
shop/web                            200M    200M    200M     140M    600M      240m    304m  medium

p50/p95/max = working set after squeezing; peak = highest memory.current incl. cache.
```

This output comes from the test suite's 30-hour simulation of a `shop` compose project whose `db` needs 900 MB and `web` 200 MB. `peak` shows how much they held before squeezing.

- `p50` / `p95` / `max`: what the service really used once squeezed (typical / busy / highest).
- `reserve`: suggested `mem_reservation`. `limit`: suggested `mem_limit`. Both have headroom built in.
- `CONFIDENCE`: `low` under 24 h of data, `medium` under 7 days, `high` after that. Wait for at least `medium`, and ideally let it see your busiest days.

To get YAML you can paste into a compose file:

```bash
sudo docker exec docker-squeeze docker-squeeze advise --compose-override -
```

```yaml
# Generated by docker-squeeze advise -- review before using.
services:
  db:
    # p95 working set 900M, max 900M, confidence: medium
    mem_reservation: 1040m
    mem_limit: 1360m
  web:
    # p95 working set 200M, max 200M, confidence: medium
    mem_reservation: 240m
    mem_limit: 304m
```

Copy the `mem_reservation` / `mem_limit` lines into each service. Setting these limits is optional and up to you; docker-squeeze never applies them itself.

---

## 3. Benchmark: what to expect

The benchmark runs the five most-pulled server images on Docker Hub, without and with docker-squeeze. The script is [`bench/run.sh`](bench/run.sh), so you can rerun it.

| | |
|---|---|
| Machine | Docker Desktop on Windows (WSL2 VM: kernel 6.18, 2 vCPUs, 6 GB RAM, 3 GB swapfile on SSD) |
| docker-squeeze | 0.4.0, run for 12 minutes with `--interval 3 --reclaim-ratio 0.02`. That's 20x faster than the defaults (10x larger steps, twice as often), so the test fits in 12 minutes instead of a few hours |
| Containers | idle while being squeezed, like most home-lab services between requests |
| Benchmarks | run from separate client containers, so the clients' memory doesn't count |

| Container | Image | Test data | Benchmark |
|---|---|---|---|
| nginx | `nginx:alpine` | 200 files of 1 MB | `ab` on the index page (20,000 requests), then downloading the 200 files |
| redis | `redis:7-alpine` | 500,000 keys | `redis-benchmark` SET and GET (200,000 each) |
| postgres | `postgres:17-alpine` | `pgbench` scale 30 (3M rows) | `pgbench -S`, read-only, 20 s, 4 clients |
| mysql | `mysql:8.4` | 1M rows | 20,000 primary-key lookups, 4 clients |
| mongo | `mongo:7` | 500,000 documents | 20,000 `findOne` by random `_id` |

### Memory

| Container | Without (after one benchmark run) | After 12 min of squeezing | After running the benchmarks again |
|---|---|---|---|
| nginx | 221M | 8M | 209M |
| redis | 135M | 16M | 123M |
| postgres | 1.1G | 69M | 611M |
| mysql | 886M | 49M | 191M |
| mongo | 639M | 59M | 264M |
| **Total** | **3,007M** | **201M (−93%)** | **1,398M (−54%)** |

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/memory-per-container-dark.svg">
  <img src="docs/assets/memory-per-container-light.svg" width="720" alt="Bar chart of the table above: memory per container without, squeezed, and after the benchmarks again">
</picture>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/memory-timeline-dark.svg">
  <img src="docs/assets/memory-timeline-light.svg" width="720" alt="Line chart: total memory of the 5 containers by minute: 3,007, 1,968, 1,315, 936, 659, 532, 442, 417, 358, 351, 253, 221, 201 MB">
</picture>

While the containers sat idle, 93% of their memory could be freed. nginx and redis went down to the floor (16 MB, `squeeze.min-memory`; nginx went a little below it, since the kernel frees in batches). postgres, mysql and mongo pushed back 22 times in all, because their background threads keep touching some memory. After each push-back docker-squeeze waits before trying again, so they were still slowly going down (49–69 MB) when the 12 minutes ended.

Running the benchmarks again brought each container back up to what that workload needs, but not all the way: mysql went back to 191M instead of 886M, mongo to 264M instead of 639M and postgres to 611M instead of 1.1G. They had allocated that memory and this workload never used it again.

### Speed

| Benchmark | Without | With: 1st run, right after squeezing | With: 2nd run |
|---|---|---|---|
| nginx index page | 7,696 req/s | 9,420 req/s | 9,017 req/s |
| nginx 200 × 1 MB files | 96 ms | 333 ms (3.5x slower) | 90 ms |
| redis SET | 72,072 req/s | 54,289 req/s (−25%) | 79,239 req/s |
| redis GET | 75,643 req/s | 74,571 req/s | 77,851 req/s |
| postgres | 36,138 tps | 31,381 tps (−13%) | 33,624 tps (−7%) |
| mysql 20,000 lookups | 0.95 s | 1.73 s (1.8x slower) | 1.01 s (+7%) |
| mongo `findOne` | 414 µs | 617 µs (+49%) | 447 µs (+8%) |

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/speed-dark.svg">
  <img src="docs/assets/speed-light.svg" width="720" alt="Bar chart of the table above: time taken relative to no docker-squeeze, 1st and 2nd run after squeezing">
</picture>

The first burst of requests after a squeeze was up to 3.5x slower, because the data had to come back from swap or disk. docker-squeeze can't prevent this: an idle container shows no memory pressure. On the second run, speed was back to normal or close to it: the nginx index page was faster than without (the same in both runs), postgres, mysql and mongo were 7–8% slower, which is about the run-to-run noise on this 2-CPU machine (the previous run of this benchmark gave −4% to +13%).

So squeeze services that can afford a slower first request after sitting idle, such as background jobs, dashboards, media managers and dev stacks. Give services that must always answer fast a `squeeze.min-memory` floor, or leave them out ([section 5](#5-which-containers-to-squeeze)). On a real host the first-run cost depends on your swap: zram (compressed RAM) brings data back faster than this benchmark's swapfile on disk.

### Latency while squeezing

The tests above measure before and after. [`bench/latency.sh`](bench/latency.sh) measures an app **while** it is being squeezed (same machine and settings). The app keeps a 50 MB hot set that it touches every second, plus 250 MB of heap and a 100 MB file that it reads every 3 minutes and leaves alone in between, like the sync apps' RSS sync.

| | No docker-squeeze (20 min) | 0.3.0 (20 min) | 0.4.0 (30 min) |
|---|---|---|---|
| Hot set, every second: median / p99 | 0.46 / 0.89 ms | 0.46 / 0.91 ms | 0.61 / 0.90 ms |
| Hot-set passes over 5 ms | 0 of 1,208 | 1 of 1,206 (10 ms) | 2 of 1,807 (31 ms, 9 ms) |
| Task every 3 min | 42–86 ms | 1,441 ms, then 53–70 ms | 1,463 ms, then 42–87 ms, then 823 ms and 1,250 ms, then 41 ms |

- The hot set stayed fast. Two passes went over 5 ms, one during the first big step at the start. The median went from 0.47 to 0.65 ms after 18 minutes and stayed there while docker-squeeze was waiting and freeing nothing. The p95 didn't change (0.84 ms). The cause isn't known.
- The first task after squeezing started was slow (about 1.5 s with both versions): what had been freed came back from swap. 0.4.0 then waited 15 minutes (300 steps), and the tasks ran at normal speed. When it tried again, two tasks were slow before it saw the memory coming back and waited 30 minutes.

To run them yourself (about 25 minutes for the benchmark, 1 hour for the latency test; needs Docker and about 3 GB of free RAM):

```bash
bench/run.sh                          # results in ./bench-results/
BENCH_SWAP=3G bench/run.sh            # Docker Desktop: add a temporary swapfile in its VM first
BENCH_MINUTES=60 BENCH_SQUEEZE_ARGS="--interval 6" bench/run.sh   # default speed, for an hour
BENCH_SWAP=3G bench/latency.sh        # latency while squeezing, results in ./bench-results/latency/
```

---

## 4. Command cheat sheet

Replace `postgres` with your container names.

| I want to… | Command |
|---|---|
| Check the machine is compatible | `stat -fc %T /sys/fs/cgroup; uname -r; cat /proc/swaps` |
| See all containers' memory | the `status` command from [step 1](#step-1-look-at-your-containers) |
| Check a container's label | `sudo docker inspect postgres --format '{{index .Config.Labels "squeeze.enabled"}}'` |
| See which containers are squeezed | `sudo docker logs docker-squeeze 2>&1 \| grep "squeezing ("` |
| Watch it work live | `sudo docker logs -f docker-squeeze` |
| Watch one container | `sudo docker logs -f docker-squeeze 2>&1 \| grep postgres` |
| See only back-offs | `sudo docker logs docker-squeeze 2>&1 \| grep "backing off"` |
| See the machine's memory | `free -m` |
| Get limit recommendations | `sudo docker exec docker-squeeze docker-squeeze advise` |
| …as compose YAML | `sudo docker exec docker-squeeze docker-squeeze advise --compose-override -` |
| …from the last 3 days only | `sudo docker exec docker-squeeze docker-squeeze advise --days 3` |
| Read the metrics | `curl -s localhost:9411/metrics \| grep squeeze_` |
| Version | `sudo docker exec docker-squeeze docker-squeeze --version` |
| Pause it | `sudo docker stop docker-squeeze` |
| Resume | `sudo docker start docker-squeeze` |
| Stop squeezing one container | remove its label and redeploy it |
| Update to a newer version | change the image tag (e.g. `:0.4.0`) and redeploy |

---

## 5. Which containers to squeeze

Good candidates are idle most of the time, or read lots of files:

| Kind | Examples | Why |
|---|---|---|
| Background / scheduled apps | sync-app, sync-app, sync-app, sync-app, sync-app | idle between syncs, large .NET heaps |
| Headless browsers, scrapers | browser-app, browser-app, browserless | large page cache of browser files |
| Media servers when idle | media-server, Plex, Immich | big caches from scans and thumbnails |
| Dashboards, admin UIs | Grafana, Portainer, Home Assistant add-ons | used now and then |
| Dev / test stacks | anything you start and forget | |

Leave out containers that every request goes through. A short pause there is felt by every device on your network:

| Kind | Examples |
|---|---|
| DNS | dns-server, Pi-hole, Unbound |
| Reverse proxies | reverse-proxy, Traefik, Caddy |
| VPN / tunnels / remote access | vpn-client, WireGuard, Tailscale, tunnel, cloudflared |
| Databases behind busy apps | PostgreSQL, MySQL, Redis (or use the gentle settings below) |
| Tiny containers | anything under ~30 MB: nothing to gain |

To squeeze a sensitive container anyway, make it gentle:

```yaml
    labels:
      squeeze.enabled: "true"
      squeeze.min-memory: "100M"        # never go below 100 MB
      squeeze.target-pressure: "0.02"   # back off 5x sooner than the default
```

---

## 6. Settings

### Per container (labels)

Set on the container you want to squeeze. They override the defaults below.

| Label | Default | What it does |
|---|---|---|
| `squeeze.enabled` | – | `true` = squeeze this container. `false` = never (useful with `--all`). |
| `squeeze.min-memory` | `16M` | never go below this |
| `squeeze.target-pressure` | `0.1` | % of time the app may wait for memory before docker-squeeze backs off. Lower = gentler. |
| `squeeze.reclaim-ratio` | `0.002` | share of memory taken per step (0.2%). `0.01` = 5x faster, but more likely to cause short pauses. |
| `squeeze.hold-off` | `10` | steps to wait after a back-off before trying again. `0` = don't wait. |
| `squeeze.refault-target` | `0.5` | back off when this share of the memory freed recently comes back (the app needed it after all). `0` = ignore refaults. |
| `squeeze.refault-window` | `300` | how many steps of history that share is computed over (300 × 6 s = 30 minutes). Make it longer than the app's slowest periodic task. |
| `squeeze.max-hold-off` | `1800` | after memory came back, docker-squeeze waits one `refault-window` (30 minutes), and twice as long each time it happens again in a row (1 h, 2 h…), up to this (1800 × 6 s = 3 hours). It goes back to `squeeze.hold-off` after a full window of squeezing with nothing coming back. |
| `squeeze.max-step` | `256M` | largest amount freed in one step |
| `squeeze.dry-run` | `false` | `true` = only log for this container |

### Global (`command:` options)

Add these to `command:` in the docker-squeeze compose file, after `"run"`:

| Option | Default | What it does |
|---|---|---|
| `--dry-run` | off | log what would be freed, change nothing |
| `--all` | off | squeeze every container, except those labelled `squeeze.enabled=false` |
| `--interval` | `6` | seconds between steps |
| `--target-pressure` | `0.1` | default for the label above |
| `--reclaim-ratio` | `0.002` | default for the label above |
| `--hold-off` | `10` | default for the label above |
| `--refault-target` | `0.5` | default for the label above |
| `--refault-window` | `300` | default for the label above |
| `--max-hold-off` | `1800` | default for the label above |
| `--max-step` | `256M` | default for the label above |
| `--min-memory` | `16M` | default for the label above |
| `--metrics-port` | off | serve Prometheus metrics on this port |
| `--no-record` | off | don't record samples (then `advise` has no data) |
| `--sample-every` | `60` | seconds between recorded samples |
| `--retention-days` | `30` | how long samples are kept |
| `--db` | `/var/lib/docker-squeeze/samples.db` | where samples are kept |

`-v` (more detailed logs) goes before `run`: `["-v", "run", ...]`.

### Metrics

With `--metrics-port 9411`, `http://<host>:9411/metrics` serves these values for each container, labelled `container` and `service`: `squeeze_memory_current_bytes`, `squeeze_memory_start_bytes`, `squeeze_reclaimed_bytes_total`, `squeeze_pressure_ratio`, `squeeze_backoffs_total`, `squeeze_refaulted_bytes_total`, `squeeze_refault_ratio`, `squeeze_hold_off_intervals` (steps left before it squeezes again), `squeeze_refault_backoffs_in_a_row`. If `squeeze_reclaimed_bytes_total` keeps growing while `squeeze_memory_current_bytes` doesn't go down, the container is reloading what was freed.

---

## 7. Troubleshooting

| Problem | Fix |
|---|---|
| Log says `not a cgroup v2 hierarchy with the memory controller` | The machine uses cgroup v1 (or `/sys/fs/cgroup` isn't mounted). Check with `stat -fc %T /sys/fs/cgroup`. Not supported. |
| `status` shows `NO (kernel < 5.19)` | Kernel too old for `memory.reclaim`. Update the OS, or it can't run here. |
| `status` shows `cgroup not found` | Usually cgroup v1, or the `-v /sys/fs/cgroup:/sys/fs/cgroup` mount is missing. |
| Log says `host has no swap` | Only page cache will be freed. Add swap or zram to free app memory too. |
| No `squeezing (…)` line for a container | The label is missing or the container wasn't recreated: check it with `docker inspect` ([cheat sheet](#4-command-cheat-sheet)), then redeploy that container. |
| A container appears twice in `squeezing (…)` lines | Normal after a redeploy: it got a new ID. The old one no longer exists. |
| Deploy fails with `build` / Dockerfile errors | You pasted the repo-root `docker-compose.yml`. Use [`deploy/docker-compose.yml`](deploy/docker-compose.yml). |
| `bash: swapon: command not found` | Use `cat /proc/swaps`, or `sudo swapon --show`. |
| `FileNotFoundError` on the Docker socket | The `-v /var/run/docker.sock:/var/run/docker.sock:ro` mount is missing. On Windows Git Bash, run `export MSYS_NO_PATHCONV=1` first. |
| An app feels slow | `sudo docker logs docker-squeeze 2>&1 \| grep <name>`. Lots of `backing off`? Give it `squeeze.min-memory` or a lower `squeeze.target-pressure`, or remove its label. |
| Memory goes back up after a while | Normal: the app is using it again. docker-squeeze follows what the app needs and never caps it. |
| `advise` says `no data` | Let it run longer (samples every 60 s; aim for ≥ 24 h), and don't use `--no-record`. |

---

## 8. Stop or uninstall

```bash
sudo docker stop docker-squeeze                 # pause
sudo docker compose down                        # remove (from the folder with its compose file)
sudo docker compose down -v                     # remove + delete recorded samples
```

On a NAS, delete the Project in its Docker app.

Nothing needs undoing in your other containers. docker-squeeze never sets limits; it only asked the kernel to free unused memory. Once it stops, containers grow back as they need to. The `squeeze.enabled` labels can stay: without docker-squeeze they do nothing.

---

## 9. Other ways to install

### Linux host, as a systemd service (no container)

```bash
git clone https://github.com/enzopenisson/docker-squeeze && cd docker-squeeze
sudo python3 -m venv /opt/docker-squeeze
sudo /opt/docker-squeeze/bin/pip install .
sudo ln -sf /opt/docker-squeeze/bin/docker-squeeze /usr/local/bin/docker-squeeze

sudo docker-squeeze status                      # same table as step 1
sudo docker-squeeze -v run --dry-run            # try it, Ctrl-C to stop

sudo cp docker-squeeze.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now docker-squeeze
journalctl -u docker-squeeze -f                 # logs
sudo docker-squeeze advise                      # recommendations, after a day
```

The service runs for real (no dry-run). Edit `ExecStart` in `docker-squeeze.service` to change options. No install is needed to just try it: `sudo python3 -m docker_squeeze status` from the project folder.

Uninstall:

```bash
sudo systemctl disable --now docker-squeeze
sudo rm /etc/systemd/system/docker-squeeze.service /usr/local/bin/docker-squeeze
sudo rm -rf /opt/docker-squeeze /var/lib/docker-squeeze
```

### Build the image from source

```bash
git clone https://github.com/enzopenisson/docker-squeeze && cd docker-squeeze
docker compose up -d --build                    # uses the repo-root docker-compose.yml (runs for real)
docker compose run --rm --no-deps docker-squeeze status
```

### Docker Desktop (Windows / macOS)

docker-squeeze can't run on Windows or macOS directly. Docker Desktop runs containers in a Linux VM with a recent kernel, though, so it works there as a container:

```powershell
docker compose -f deploy/docker-compose.yml up -d
docker logs docker-squeeze
```

- Memory freed stays inside the VM. Windows/macOS only get it back if the VM gives it back (on WSL2: `autoMemoryReclaim=gradual` under `[experimental]` in `%USERPROFILE%\.wslconfig`).
- The VM usually has no swap, so only page cache is freed. Enable swap in Docker Desktop → Settings → Resources (Hyper-V / macOS), or with `swap=` in `.wslconfig` (WSL2) followed by `wsl --shutdown`.

---

## 10. How it works

### The parts

```
                         ┌──────────────────────────────────────────────────────────┐
                         │                    docker-squeeze run                    │
                         │                                                          │
  /var/run/docker.sock   │  ┌────────────┐  list + inspect  ┌───────────────────┐   │
 ───────────────────────────►│ Discovery  │─────────────────►│ one controller    │   │
  (Docker Engine API)    │  │ every 30 s │  containers with │ per container     │   │
                         │  └────────────┘  squeeze.enabled │ (control loop,    │   │
                         │                                  │  every 6 s)       │   │
                         │                                  └───┬──────────┬────┘   │
                         │                                      │          │        │
                         └──────────────────────────────────────┼──────────┼────────┘
                                   read pressure + usage │      │          │ every 60 s
                                   write memory.reclaim  ▼      │          ▼
  ┌────────────────────────────────────────────────────────────┐│  ┌─────────────────────┐
  │ Linux kernel, cgroup v2:  /sys/fs/cgroup/.../<container>/  ││  │ SQLite samples.db   │
  │                                                            ││  │ /var/lib/docker-    │
  │   memory.pressure   PSI: µs the tasks waited for memory    ││  │ squeeze/            │
  │   memory.current    bytes charged to the container         ││  └──────────┬──────────┘
  │   memory.stat       anon (heap) vs file (page cache)       ││             │
  │   memory.reclaim    "evict N bytes, coldest first" (≥5.19) ││             ▼
  └────────────────────────────────────────────────────────────┘│  ┌─────────────────────┐
                                                                │  │ docker-squeeze      │
                                         ┌──────────────────────┘  │ advise              │
                                         ▼                         │  ─► table           │
                              ┌──────────────────────┐             │  ─► compose override│
                              │ :9411/metrics        │             │  ─► docker run flags│
                              │ Prometheus text      │             └─────────────────────┘
                              └──────────────────────┘
```

### The loop

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/how-it-works-dark.svg">
  <img src="docs/assets/how-it-works-light.svg" width="720" alt="Diagram: every 6 seconds, measure how long the app waited for memory; if more than 0.1% of the time, back off for 60 s; otherwise free 0.2% of its memory">
</picture>

With the formula:

```
                every 6 s, for each opted-in container
   ┌───────────────────────────────────────────────────────────────┐
   │ read memory.pressure  ──►  pressure = stall time / 6 s        │
   │                                                               │
   │ pressure ≥ target (0.1%)?                                     │
   │   yes ─► BACK OFF: take nothing, start a hold-off of 10 steps │
   │                                                               │
   │ still holding off?                                            │
   │   yes ─► take nothing, count down (pressure is still watched) │
   │                                                               │
   │ otherwise ─► reclaim  current × 0.2% × (1 − pressure/target)  │
   │              (write N bytes to memory.reclaim)                │
   │                                                               │
   │ every 60 s: record memory.current / anon / file to SQLite     │
   └───────────────────────────────────────────────────────────────┘
```

What a container's memory looks like over time:

```
 memory
   │▇▇▇▇▇▇▆
   │       ▆▅▅▄
   │           ▄▃▃▂
   │               ▂▂▁▁                              ◄── unused memory taken away
   │                   ▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁   ◄── settles at what the app really uses
   └──────────────────────────────────────────────► time
     no pressure: full speed   │ pressure: back off, hold, probe again
```

1. **Find containers.** Every 30 s it asks Docker for containers labelled `squeeze.enabled=true`, and finds each one's cgroup (the kernel's per-container memory accounting).
2. **Measure waiting.** The kernel counts how long a container's processes waited for memory (`memory.pressure`, called PSI). While docker-squeeze only takes unused memory, that stays at zero.
3. **Free a little.** Writing a number to `memory.reclaim` asks the kernel to free that many bytes from the container, least recently used first. It's a one-time request, not a limit: the app can always take the memory back.
4. **Back off.** If the waiting time goes over the target (0.1% of the time), it stops and waits 10 steps (60 s) before trying again. It also backs off when half of what it freed in the last 30 minutes came back (`workingset_refault_*` in `memory.stat`): pages that return from zram or a warm disk cache can come back too fast to register as waiting, so the pressure signal alone would keep freeing the same memory. Then it waits 30 minutes, and each time that happens again the wait doubles, up to 3 hours, so an app that reloads everything on a timer is mostly left alone. Each container settles at what it really uses, and follows that as the load changes.
5. **Recommend limits.** Once a container has settled, its memory is a good measure of its real need. `advise` turns those samples into:
   - `mem_reservation = p95 × 1.15`
   - `mem_limit = max(highest usage, highest app memory) × 1.5`, and at least `reservation × 1.25`

| Module | Role |
|---|---|
| `docker_api.py` | Docker Engine API client over the unix socket |
| `cgroup.py` | finds each container's cgroup v2 directory and reads/writes its `memory.*` files |
| `controller.py` | the control loop (`compute_step()` is the formula) |
| `store.py` | SQLite samples, 30-day retention |
| `advisor.py` | samples → `mem_reservation` / `mem_limit` |
| `metrics.py` | Prometheus `/metrics` |
| `cli.py` | `run`, `status`, `advise` |

---

## 11. Caveats

- At the defaults it takes 1–2 hours to reach a container's real usage. `squeeze.reclaim-ratio: "0.01"` is faster but more likely to cause short pauses.
- An app can pause briefly. In the [benchmark](#3-benchmark-what-to-expect), the first burst of requests after squeezing an idle container was up to 3.5x slower, then back to normal. The default target (the app may wait for memory 0.1% of the time) is conservative, but large steps can also cause short latency spikes that the pressure measurement doesn't catch. For latency-sensitive services, use the gentle settings in [section 5](#5-which-containers-to-squeeze) or leave them out.
- Databases manage their own cache. PostgreSQL relies on page cache, so squeezing it means more disk reads. MySQL/InnoDB's buffer pool is app memory. Both work, but decide deliberately.
- Each app needs the same memory as before; docker-squeeze frees only what it wasn't using. What you gain is room for more containers, or a smaller machine.
- With zram or zswap, freed app memory is compressed in RAM rather than removed, so the machine gains less than the container's drop shows.
- Recommendations are only as good as the load they saw. Let it run through your busiest days, ideally a week.

---

## 12. Development

```bash
python -m unittest discover -s tests -v
```

The tests run on any OS (Windows and macOS included), against a simulated cgroup tree and a fake Docker API: a 30-hour end-to-end run, the control formula, and the hold-off. Tested on real kernels: Docker Desktop for Windows (WSL2, kernel 6.18) and a NAS (kernel 6.18). The [benchmark](#3-benchmark-what-to-expect) script is [`bench/run.sh`](bench/run.sh).

Pushing to `main` builds `ghcr.io/enzopenisson/docker-squeeze:latest`. Pushing a tag like `v0.4.0` also builds `:0.4.0` and `:0.4` (GitHub Actions, amd64 + arm64):

```bash
git tag -a v0.4.0 -m "docker-squeeze 0.4.0" && git push origin v0.4.0
```

## Website

The project page, [enzopenisson.github.io/docker-squeeze](https://enzopenisson.github.io/docker-squeeze/), is `docs/index.html`, deployed by GitHub Pages. The charts and logo are generated by `python docs/make_images.py`.

## License

MIT
