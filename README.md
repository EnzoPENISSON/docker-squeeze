# docker-squeeze

Squeeze Docker containers down to the memory they **actually use**, then tell you what their memory limits should be.

`docker stats` shows inflated numbers. A container that "uses 1.2 GB" often touches only 300 MB regularly. The rest is page cache and cold heap pages the kernel has no reason to free until the host runs short. docker-squeeze frees that memory gently and continuously, without OOM kills and without restarting anything. It also records what is left, so you can set `mem_limit` from real data instead of guessing.

It does for plain Docker and Docker Compose what Meta's Senpai / TMO does in their data centers, and what Kubernetes' VPA does for pod sizing.

Pure Python 3.8+, no dependencies.

## Contents

- [Architecture](#architecture)
- [How it works](#how-it-works)
- [Requirements](#requirements)
- [Install](#install)
  - [Prebuilt image (NAS, quickest)](#prebuilt-image-nas-quickest)
  - [A. Linux host, systemd service (recommended)](#a-linux-host-systemd-service-recommended)
  - [B. As a container (Linux)](#b-as-a-container-linux)
  - [C. Windows / macOS with Docker Desktop](#c-windows--macos-with-docker-desktop)
  - [Uninstall](#uninstall)
- [Usage](#usage)
- [Configuration](#configuration)
- [Caveats](#caveats)
- [Development and tests](#development-and-tests)

## Architecture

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

| Module | Role |
|---|---|
| `docker_api.py` | Docker Engine API client over the unix socket (stdlib only) |
| `cgroup.py` | finds each container's cgroup v2 directory (systemd driver, cgroupfs driver, `/proc/<pid>/cgroup`, glob fallback) and reads/writes its `memory.*` files |
| `controller.py` | the control loop: one `ContainerController` per container, `compute_step()` is the formula |
| `store.py` | SQLite samples, 30-day retention |
| `advisor.py` | samples → `mem_reservation` / `mem_limit`, compose override output |
| `metrics.py` | Prometheus `/metrics` endpoint |
| `cli.py` | `run`, `status`, `advise` |

## How it works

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
                                 │
                                 ▼
   docker-squeeze advise ─► p95 working set ─► mem_reservation / mem_limit
                                            ─► docker-compose.override.yml
```

What a container's memory looks like over time:

```
 memory
   │▇▇▇▇▇▇▆
   │       ▆▅▅▄
   │           ▄▃▃▂
   │               ▂▂▁▁                              ◄── cold memory taken away
   │                   ▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁▁   ◄── settles at the working set
   └──────────────────────────────────────────────► time
     no pressure: full speed   │ pressure: back off, hold, probe again
```

1. **Discovery.** It asks the Docker socket for running containers labelled `squeeze.enabled=true` (or all containers with `--all`) and finds each one's cgroup v2 directory.
2. **Pressure feedback (PSI).** The kernel counts how many microseconds a cgroup's tasks spent *waiting for memory* (`memory.pressure`). That number is zero while you only take cold memory. It rises as soon as you take pages the app still needs, because the app then has to fault them back in.
3. **Proactive reclaim.** Writing `N` to `memory.reclaim` asks the kernel to evict `N` bytes from that cgroup, coldest pages first. It is a one-time request, **not a limit**. The app can always get its memory back, so the worst case is a brief slowdown, never an OOM kill. docker-squeeze never sets `memory.high` or `memory.max`.
4. **Control loop.** Reclaim runs at full speed when there is no pressure and slows linearly as pressure approaches the target. At the target it backs off and **holds off** for 10 steps (60 s) before probing again, so it doesn't keep nibbling at the working set. Each container settles at its working set and follows it as load changes.
5. **Advisor.** Once a container has "converged" (pressure pushed back, or nothing more was reclaimable), its `memory.current` is a good estimate of its working set. `advise` turns those samples into limits:
   - `mem_reservation = p95(working set) × 1.15`
   - `mem_limit = max(working-set max, anon max) × 1.5`, and at least `reservation × 1.25`. Anon memory (heaps) can't be dropped without swap, so the limit always stays above its peak.

## Requirements

| | |
|---|---|
| OS | Linux with **cgroup v2** (default on Ubuntu 22.04+, Debian 11+, Fedora 31+, RHEL 9), or Docker Desktop on Windows/macOS (see [install C](#c-windows--macos-with-docker-desktop)) |
| Kernel | **≥ 5.19** (for `memory.reclaim`) with PSI enabled |
| Python | 3.8+ on the host (install A only); nothing extra for the container installs |
| Privileges | root (it writes into other containers' cgroups) |
| Swap | **optional but recommended**: without swap, zram or zswap only page cache can be reclaimed; Java/Node/Python heaps stay put |

Check a host quickly:

```bash
stat -fc %T /sys/fs/cgroup          # cgroup2fs  -> cgroup v2
cat /sys/fs/cgroup/cgroup.controllers   # must list "memory"
uname -r                            # >= 5.19
swapon --show                       # empty = no swap
```

Not supported: cgroup v1 hosts, kernels older than 5.19.

## Install

### Prebuilt image (NAS, quickest)

A multi-arch image (amd64 + arm64) is built from `main` by GitHub Actions:

```
ghcr.io/enzopenisson/docker-squeeze:latest
```

**1. Check the host first** (SSH into the NAS). docker-squeeze needs cgroup v2 and kernel ≥ 5.19:

```bash
stat -fc %T /sys/fs/cgroup     # must print: cgroup2fs
uname -r                       # must be 5.19 or newer
```

Then see what it would work with:

```bash
sudo docker run --rm --privileged --cgroupns=host --pid=host \
  -v /var/run/docker.sock:/var/run/docker.sock:ro \
  -v /sys/fs/cgroup:/sys/fs/cgroup:ro \
  ghcr.io/enzopenisson/docker-squeeze:latest status
```

- A table with memory numbers and `RECLAIM yes` → good to go.
- `cgroup not found` on every row, or `tmpfs` from `stat` → cgroup v1: this host can't run it (common on Synology DSM and QNAP QTS).
- `RECLAIM NO (kernel < 5.19)` → kernel too old.

**2. Deploy** [`deploy/docker-compose.yml`](deploy/docker-compose.yml): paste it into your NAS's Docker "project" / compose screen (UGREEN UGOS Pro, TrueNAS SCALE custom app, Portainer stack, Unraid compose plugin…), or:

```bash
curl -fsSLO https://raw.githubusercontent.com/enzopenisson/docker-squeeze/main/deploy/docker-compose.yml
docker compose up -d
docker logs -f docker-squeeze
```

It starts in **dry-run** (logs only). Label the containers you want squeezed with `squeeze.enabled=true`, watch the logs for a while, then remove `--dry-run` from `command:` and redeploy. After a day or more, ask for limits:

```bash
docker exec docker-squeeze docker-squeeze advise
```

### From source

There is no PyPI package yet: get the project folder onto the machine first (`git clone`, `scp`, or a zip), then `cd` into it.

### A. Linux host, systemd service (recommended)

```bash
# 1. install into its own virtualenv (avoids pip's "externally-managed-environment" error)
sudo python3 -m venv /opt/docker-squeeze
sudo /opt/docker-squeeze/bin/pip install .
sudo ln -sf /opt/docker-squeeze/bin/docker-squeeze /usr/local/bin/docker-squeeze

# 2. check the host and see your containers
sudo docker-squeeze status

# 3. watch it in dry-run first (Ctrl-C to stop)
sudo docker-squeeze run --dry-run -v

# 4. run it as a service
sudo cp docker-squeeze.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now docker-squeeze
journalctl -u docker-squeeze -f
```

No install at all is also possible, since there are no dependencies: `sudo python3 -m docker_squeeze status` from the project folder.

Optional, to let heaps shrink too: add a small zram swap device (`sudo apt install zram-tools` on Debian/Ubuntu, or `zramctl`).

### B. As a container (Linux)

```bash
docker compose up -d --build
docker compose logs -f
```

The included `docker-compose.yml` runs it with `privileged: true`, `cgroup: host`, `pid: host`, the Docker socket and the host's `/sys/fs/cgroup` mounted read-write. **Read that file first**: this container can touch every other container's memory. Samples are kept in the `squeeze-data` volume; metrics are on `127.0.0.1:9411`. For a first day of dry-run, add `"--dry-run"` to its `command:`.

One-off commands use the same image:

```bash
docker compose run --rm --no-deps docker-squeeze status
docker compose run --rm --no-deps docker-squeeze advise
```

### C. Windows / macOS with Docker Desktop

docker-squeeze can't run on Windows or macOS directly, but Docker Desktop runs your containers inside a Linux VM (recent versions: kernel 6.x, cgroup v2). Run docker-squeeze **as a container** in that same VM, next to the containers it squeezes. In PowerShell, CMD or a terminal, from the project folder:

```powershell
docker compose build
docker compose run --rm --no-deps docker-squeeze status              # check it sees your containers
docker compose run --rm --no-deps docker-squeeze -v run --dry-run    # watch, change nothing (Ctrl-C)
docker compose up -d                                                 # run for real in the background
```

Things to know on Docker Desktop:

- **Memory freed stays in the VM.** Windows/macOS only get RAM back if the VM gives it back. On WSL2, `autoMemoryReclaim=gradual` under `[experimental]` in `%USERPROFILE%\.wslconfig` helps.
- **No swap by default.** Only page cache is reclaimed until you give the VM swap (Docker Desktop settings → Resources on Hyper-V/macOS, or `swap=` in `%USERPROFILE%\.wslconfig` for the WSL2 backend, then `wsl --shutdown`).
- **Always run it through `docker compose`, not on Windows/macOS itself:** the host side has no cgroups (only the unit tests run there).

Tested on Docker Desktop for Windows (WSL2, kernel 6.18): page-cache and heap reclaim both work (a 400 MB container with a 50 MB working set was squeezed to 52-57 MB).

### Uninstall

```bash
# A. host install
sudo systemctl disable --now docker-squeeze
sudo rm /etc/systemd/system/docker-squeeze.service /usr/local/bin/docker-squeeze
sudo rm -rf /opt/docker-squeeze /var/lib/docker-squeeze

# B / C. container
docker compose down -v
```

Nothing needs undoing in your containers: docker-squeeze never sets limits, it only asked the kernel to evict pages. Stopping it simply lets memory grow back.

## Usage

```bash
# 1. look at what you have
sudo docker-squeeze status

# 2. opt containers in (compose labels, or docker run --label squeeze.enabled=true)
#      labels:
#        squeeze.enabled: "true"

# 3. watch first: log what would be reclaimed, change nothing
sudo docker-squeeze run --dry-run -v

# 4. for real, with Prometheus metrics
sudo docker-squeeze run --metrics-port 9411

# 5. after a day or more: recommendations
sudo docker-squeeze advise
sudo docker-squeeze advise --project shop --compose-override docker-compose.override.yml
```

Global flags (`--socket`, `--cgroup-root`, `--proc`, `-v`) go **before** the subcommand: `docker-squeeze -v run`.

Example `status` output:

```
CONTAINER                       CURRENT     ANON     FILE   PSI10  RECLAIM    LABEL
squeeze-test                       412M      48K     400M   0.00%  yes        on

FILE = page cache (cheap to drop). ANON = heap/stack (needs swap/zswap to shrink).
```

Example `advise` output:

```
SERVICE                              p50     p95     max anon max    peak   reserve   limit  CONFIDENCE
shop/db                             900M    900M    900M     630M    1.3G     1040m   1360m  medium
shop/web                            200M    200M    200M     140M    600M      240m    304m  medium
```

`docker compose up` picks up `docker-compose.override.yml` automatically. Review it before applying. Containers not started by compose get `docker run --memory ... --memory-reservation ...` flags instead. Confidence is `low` under 24 h of data, `medium` under 7 days, `high` after.

## Configuration

### `run` flags (defaults for every container)

| flag | default | meaning |
|---|---|---|
| `--all` | off | squeeze every container unless labelled `squeeze.enabled=false` |
| `--dry-run` | off | log what would be reclaimed, change nothing |
| `--interval` | `6` | seconds between steps |
| `--target-pressure` | `0.1` | % of time stalled on memory before backing off |
| `--reclaim-ratio` | `0.002` | fraction of memory taken per step at zero pressure |
| `--hold-off` | `10` | steps to wait after a backoff before reclaiming again; `0` = off |
| `--max-step` | `256M` | largest single reclaim |
| `--min-memory` | `16M` | never squeeze a container below this |
| `--metrics-port` | off | serve Prometheus metrics on this port |
| `--db` | `/var/lib/docker-squeeze/samples.db` | sample database (or `SQUEEZE_DB` env var) |
| `--no-record` | off | don't store samples for the advisor |

### Per-container labels (override the flags)

| label | default | meaning |
|---|---|---|
| `squeeze.enabled` | – | `true` to opt in; `false` to opt out under `--all` |
| `squeeze.target-pressure` | `0.1` | % of time stalled on memory before backing off. Lower = gentler |
| `squeeze.reclaim-ratio` | `0.002` | fraction of memory taken per step at zero pressure |
| `squeeze.hold-off` | `10` | steps to wait after a backoff before reclaiming again; `0` = off |
| `squeeze.max-step` | `256M` | largest single reclaim |
| `squeeze.min-memory` | `16M` | never squeeze below this |
| `squeeze.dry-run` | `false` | dry-run just this container |

Compose example:

```yaml
services:
  web:
    image: my/web
    labels:
      squeeze.enabled: "true"
      squeeze.min-memory: "128M"
```

### Metrics (`/metrics`)

`squeeze_memory_current_bytes`, `squeeze_memory_start_bytes`, `squeeze_reclaimed_bytes_total`, `squeeze_pressure_ratio`, `squeeze_backoffs_total`, each labelled with `container` and `service`.

## Caveats

- **It's slow on purpose.** At the defaults (0.2% per 6 s step) a container takes roughly 1-2 hours to reach its working set. Raise `--reclaim-ratio` to go faster, at the cost of the next point.
- **Latency-sensitive apps.** The default target (0.1% stall time) is conservative, but stalls are stalls. Large reclaim steps can also cause short latency spikes that PSI doesn't show (seen in testing with a 3% ratio). For a database or a low-latency API, try a lower `squeeze.target-pressure`, a smaller `squeeze.max-step` or a higher `squeeze.min-memory`.
- **Databases manage their own cache.** PostgreSQL relies on the OS page cache, and squeezing it means more disk reads. MySQL/InnoDB's buffer pool is anon memory. Squeezing works, but the effect is less dramatic than for stateless apps.
- **Reported numbers drop, real usage doesn't.** The app's working set doesn't change. You just stop paying RAM for the memory it wasn't using. The gain is density: more containers per host, or a smaller host.
- **Recommendations need representative load.** Let it run through peak traffic, ideally a week (confidence turns `high` after 7 days).

## Development and tests

```bash
python3 -m unittest discover -s tests -v
```

The tests run anywhere, Windows and macOS included. They use a simulated cgroup tree and a fake Docker API, including a 30-hour end-to-end simulation and a check that the hold-off stops oscillation. Real-kernel testing so far: Docker Desktop for Windows (WSL2 VM, kernel 6.18, cgroupfs driver). Not yet tested: a bare Linux host with the systemd cgroup driver, rootless Docker.

## License

MIT
