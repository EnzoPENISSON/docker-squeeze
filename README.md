# docker-squeeze

**Give your Docker containers only the memory they actually use, then find out what their memory limits should be.**

Containers hold on to memory they don't need: files they read once, startup data, caches nobody looks at again. The kernel only frees it when the whole machine runs short. docker-squeeze frees it **gently and continuously**, one container at a time, while watching that the app never has to wait. After a day it can also tell you what `mem_limit` to set for each service, based on real usage.

- **Safe:** it never sets a limit, so it can't cause an out-of-memory kill. The worst case is a short slowdown, and it backs off as soon as it sees one.
- **Opt-in:** it only touches containers you label `squeeze.enabled=true`.
- **Small:** one container, pure Python, no dependencies. Images for amd64 and arm64.

It does for Docker and Docker Compose what Meta's Senpai / TMO does in their data centers.

---

## Contents

1. [Will it work on my machine?](#1-will-it-work-on-my-machine)
2. [Quick start (NAS or any Linux server)](#2-quick-start-nas-or-any-linux-server)
3. [Command cheat sheet](#3-command-cheat-sheet)
4. [Which containers to squeeze](#4-which-containers-to-squeeze)
5. [Settings](#5-settings)
6. [Troubleshooting](#6-troubleshooting)
7. [Stop or uninstall](#7-stop-or-uninstall)
8. [Other ways to install](#8-other-ways-to-install)
9. [How it works](#9-how-it-works)
10. [Caveats](#10-caveats)
11. [Development](#11-development)

---

## 1. Will it work on my machine?

You need **Linux with cgroup v2** and **kernel 5.19 or newer**. Log in over SSH and run:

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
| `cat /proc/swaps` shows lines under the header | ✅ Swap is on: both **page cache** and **app memory (heaps)** can be freed. |
| `cat /proc/swaps` shows only the header | ⚠️ No swap: only **page cache** can be freed. Still useful, but app memory stays put. |

Tested: NAS (kernel 6.18), Docker Desktop on Windows ([see below](#docker-desktop-windows--macos)). Should work (cgroup v2 and a recent kernel by default): Debian 12+, Ubuntu 22.04+, Fedora, RHEL 9, TrueNAS SCALE, Unraid 7.

> Tip: `swapon --show` gives the same information, but on many systems `swapon` is only available to root (`sudo swapon --show`).

---

## 2. Quick start (NAS or any Linux server)

Every step says what you should see. It takes about 10 minutes, then you let it run.

### Step 1: Look at your containers

```bash
sudo docker run --rm --privileged --cgroupns=host --pid=host \
  -v /var/run/docker.sock:/var/run/docker.sock:ro \
  -v /sys/fs/cgroup:/sys/fs/cgroup:ro \
  ghcr.io/enzopenisson/docker-squeeze:0.1.0 status
```

This only reads, it changes nothing. You should see a table:

```
CONTAINER                       CURRENT     ANON     FILE   PSI10  RECLAIM    LABEL
sync-app                             154M     107M      46M   0.00%  yes        -
media-server                           610M     180M     430M   0.00%  yes        -
dns-server                        120M      91M      19M   0.00%  yes        -
```

| Column | Meaning |
|---|---|
| `CURRENT` | memory the container uses right now |
| `ANON` | app memory (heap). Can only shrink if you have swap. |
| `FILE` | page cache: files the container read. Cheap to free. |
| `PSI10` | % of time the container waited for memory over the last 10 s. `0.00%` = no strain. |
| `RECLAIM` | `yes` = docker-squeeze can work on this container |
| `LABEL` | `on` = opted in, `off` = opted out, `-` = no label |

(The container with a random name like `interesting_kirch` is the `status` check itself. Ignore it.)

### Step 2: Choose containers and add the label

Pick containers with a lot of `FILE`, or a lot of `ANON` if you have swap, that are **not** on the path of every request. See [Which containers to squeeze](#4-which-containers-to-squeeze).

In **each chosen container's** compose file, add the label, then redeploy that container:

```yaml
services:
  sync-app:
    image: lscr.io/linuxserver/sync-app
    # ...everything else unchanged...
    labels:
      squeeze.enabled: "true"
```

If the service already has a `labels:` block, add the line inside it. Labels are only read when a container is created, so **redeploy** (`docker compose up -d`, or "redeploy" / "update" in your NAS's Docker app).

For containers started with `docker run`, add `--label squeeze.enabled=true` and recreate them.

Check the labels, replacing the names with yours:

```bash
for c in sync-app sync-app sync-app; do echo "$c: $(sudo docker inspect $c --format '{{index .Config.Labels "squeeze.enabled"}}')"; done
```

Each line must end with `true`.

### Step 3: Start docker-squeeze (dry run)

Use [`deploy/docker-compose.yml`](deploy/docker-compose.yml). Paste it into your NAS's Docker "Project" / compose screen, or on a server:

```bash
mkdir docker-squeeze && cd docker-squeeze
# copy deploy/docker-compose.yml from this repo into this folder, then:
sudo docker compose up -d
```

> ⚠️ Use the file in **`deploy/`**, not the one at the root of the repo. The root one builds from source code and doesn't start in dry-run.

The file, for reference:

```yaml
services:
  docker-squeeze:
    image: ghcr.io/enzopenisson/docker-squeeze:0.1.0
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

It is **privileged** because it needs to reach other containers' memory. Read the file before deploying.

Check that it started and found your containers:

```bash
sudo docker logs docker-squeeze 2>&1 | head -8
```

```
INFO swap: 9.8G, zswap off
INFO metrics on :9411/metrics
INFO docker-squeeze 0.1.0 started (labelled squeeze.enabled=true containers, interval 6s)
INFO sync-app: squeezing (target pressure 0.100%, ratio 0.200%/tick, floor 16M, DRY RUN)
INFO sync-app: [dry-run] would reclaim 450K (current 220M, pressure 0.0000%)
```

You need one `squeezing (…)` line **per labelled container**. List them with:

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
sudo docker logs -f docker-squeeze 2>&1 | grep sync-app      # Ctrl-C stops watching, not docker-squeeze
```

```
DEBUG sync-app: reclaim 438K -> freed 500K                     <- taking unused memory
DEBUG sync-app: pressure 0.1294% >= target, backing off        <- the app needed that memory: stop
DEBUG sync-app: holding off after backoff (9 ticks left, …)    <- wait 60 s before trying again
```

It is **slow on purpose**: memory roughly halves every ~35 minutes until each container reaches what it really uses, usually within **1–2 hours**. After that you'll mostly see `backing off` / `holding off` lines: the container has settled.

### Step 5: See what you gained

After 1–2 hours, run the `status` command from step 1 again, plus:

```bash
free -m
```

Compare `CURRENT` with the first run. In `free -m`, `available` should be higher than before.

> If your swap is **zram** (compressed memory, common on NAS systems), freed app memory moves into zram instead of disappearing. It still takes RAM, compressed to about a third. So the machine gains less than the container's drop suggests. Freed page cache is a full gain.

### Step 6: Get memory-limit recommendations (after a day)

docker-squeeze records each container's memory once a minute. After **at least 24 hours**:

```bash
sudo docker exec docker-squeeze docker-squeeze advise
```

```
SERVICE                              p50     p95     max anon max    peak   reserve   limit  CONFIDENCE
media/sync-app                        118M    131M    160M      98M    402M      160m    240m  medium
media/sync-app                         96M    104M    122M      80M    310M      128m    192m  medium
```

- `p50` / `p95` / `max`: what the service really used once squeezed (typical / busy / highest).
- `reserve`: suggested `mem_reservation`. `limit`: suggested `mem_limit`. Both have headroom built in.
- `CONFIDENCE`: `low` under 24 h of data, `medium` under 7 days, `high` after. **Wait for at least `medium`**, and ideally let it see your busiest days.

To get it ready to paste into a compose file:

```bash
sudo docker exec docker-squeeze docker-squeeze advise --compose-override -
```

```yaml
services:
  sync-app:
    # p95 working set 131M, max 160M, confidence: medium
    mem_reservation: 160m
    mem_limit: 240m
```

Copy the `mem_reservation` / `mem_limit` lines into each service. Setting these limits is optional and up to you; docker-squeeze never applies them itself.

---

## 3. Command cheat sheet

Replace `sync-app` with your container names.

| I want to… | Command |
|---|---|
| Check the machine is compatible | `stat -fc %T /sys/fs/cgroup; uname -r; cat /proc/swaps` |
| See all containers' memory | the `status` command from [step 1](#step-1-look-at-your-containers) |
| Check a container's label | `sudo docker inspect sync-app --format '{{index .Config.Labels "squeeze.enabled"}}'` |
| See which containers are squeezed | `sudo docker logs docker-squeeze 2>&1 \| grep "squeezing ("` |
| Watch it work live | `sudo docker logs -f docker-squeeze` |
| Watch one container | `sudo docker logs -f docker-squeeze 2>&1 \| grep sync-app` |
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
| Update to a newer version | change the image tag (e.g. `:0.2.0`) and redeploy |

---

## 4. Which containers to squeeze

**Good candidates:** containers that are idle most of the time, or that read lots of files:

| Kind | Examples | Why |
|---|---|---|
| Background / scheduled apps | sync-app, sync-app, sync-app, sync-app, sync-app | idle between syncs, large .NET heaps |
| Headless browsers, scrapers | browser-app, browser-app, browserless | large page cache of browser files |
| Media servers when idle | media-server, Plex, Immich | big caches from scans and thumbnails |
| Dashboards, admin UIs | Grafana, Portainer, Home Assistant add-ons | used now and then |
| Dev / test stacks | anything you start and forget | |

**Leave out:** containers that **every request goes through**, where even a short pause is felt by every device:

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

## 5. Settings

### Per container (labels)

Set on the container you want to squeeze. They override the defaults below.

| Label | Default | What it does |
|---|---|---|
| `squeeze.enabled` | – | `true` = squeeze this container. `false` = never (useful with `--all`). |
| `squeeze.min-memory` | `16M` | never go below this |
| `squeeze.target-pressure` | `0.1` | % of time the app may wait for memory before docker-squeeze backs off. Lower = gentler. |
| `squeeze.reclaim-ratio` | `0.002` | share of memory taken per step (0.2%). `0.01` = 5x faster, but more likely to cause short pauses. |
| `squeeze.hold-off` | `10` | steps to wait after a back-off before trying again. `0` = don't wait. |
| `squeeze.max-step` | `256M` | largest amount freed in one step |
| `squeeze.dry-run` | `false` | `true` = only log for this container |

### Global (`command:` options)

Add these to `command:` in the docker-squeeze compose file, after `"run"`:

| Option | Default | What it does |
|---|---|---|
| `--dry-run` | off | log what would be freed, change nothing |
| `--all` | off | squeeze **every** container, except those labelled `squeeze.enabled=false` |
| `--interval` | `6` | seconds between steps |
| `--target-pressure` | `0.1` | default for the label above |
| `--reclaim-ratio` | `0.002` | default for the label above |
| `--hold-off` | `10` | default for the label above |
| `--max-step` | `256M` | default for the label above |
| `--min-memory` | `16M` | default for the label above |
| `--metrics-port` | off | serve Prometheus metrics on this port |
| `--no-record` | off | don't record samples (then `advise` has no data) |
| `--sample-every` | `60` | seconds between recorded samples |
| `--retention-days` | `30` | how long samples are kept |
| `--db` | `/var/lib/docker-squeeze/samples.db` | where samples are kept |

`-v` (more detailed logs) goes **before** `run`: `["-v", "run", ...]`.

### Metrics

With `--metrics-port 9411`, `http://<host>:9411/metrics` serves for each container (labelled `container` and `service`): `squeeze_memory_current_bytes`, `squeeze_memory_start_bytes`, `squeeze_reclaimed_bytes_total`, `squeeze_pressure_ratio`, `squeeze_backoffs_total`.

---

## 6. Troubleshooting

| Problem | Fix |
|---|---|
| Log says **`not a cgroup v2 hierarchy with the memory controller`** | The machine uses cgroup v1 (or `/sys/fs/cgroup` isn't mounted). Check with `stat -fc %T /sys/fs/cgroup`. Not supported. |
| `status` shows **`NO (kernel < 5.19)`** | Kernel too old for `memory.reclaim`. Update the OS, or it can't run here. |
| `status` shows **`cgroup not found`** | Usually cgroup v1, or the `-v /sys/fs/cgroup:/sys/fs/cgroup` mount is missing. |
| Log says **`host has no swap`** | Only page cache will be freed. Add swap or zram to free app memory too. |
| **No `squeezing (…)` line** for a container | The label is missing or the container wasn't recreated: check it with `docker inspect` ([cheat sheet](#3-command-cheat-sheet)), then redeploy that container. |
| A container appears **twice** in `squeezing (…)` lines | Normal after a redeploy: it got a new ID. The old one no longer exists. |
| Deploy fails with **`build`** / Dockerfile errors | You pasted the repo-root `docker-compose.yml`. Use [`deploy/docker-compose.yml`](deploy/docker-compose.yml). |
| `bash: swapon: command not found` | Use `cat /proc/swaps`, or `sudo swapon --show`. |
| `FileNotFoundError` on the Docker socket | The `-v /var/run/docker.sock:/var/run/docker.sock:ro` mount is missing. On Windows Git Bash, run `export MSYS_NO_PATHCONV=1` first. |
| An app feels **slow** | `sudo docker logs docker-squeeze 2>&1 \| grep <name>`. Lots of `backing off`? Give it `squeeze.min-memory` or a lower `squeeze.target-pressure`, or remove its label. |
| Memory goes **back up** after a while | Normal: the app is using it again. docker-squeeze follows the real need; it doesn't cap it. |
| `advise` says **`no data`** | Let it run longer (samples every 60 s; aim for ≥ 24 h), and don't use `--no-record`. |

---

## 7. Stop or uninstall

```bash
sudo docker stop docker-squeeze                 # pause
sudo docker compose down                        # remove (from the folder with its compose file)
sudo docker compose down -v                     # remove + delete recorded samples
```

On a NAS, delete the Project in its Docker app.

**Nothing needs undoing in your other containers.** docker-squeeze never sets limits; it only asked the kernel to free unused memory. Once it stops, containers simply grow back as needed. You can leave the `squeeze.enabled` labels in place: they do nothing without docker-squeeze.

---

## 8. Other ways to install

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

docker-squeeze can't run on Windows or macOS itself, but Docker Desktop runs containers in a Linux VM with a recent kernel, so it works **as a container** there:

```powershell
docker compose -f deploy/docker-compose.yml up -d
docker logs docker-squeeze
```

- Memory freed stays inside the VM. Windows/macOS only get it back if the VM gives it back (on WSL2: `autoMemoryReclaim=gradual` under `[experimental]` in `%USERPROFILE%\.wslconfig`).
- The VM usually has **no swap**, so only page cache is freed. Enable swap in Docker Desktop → Settings → Resources (Hyper-V / macOS), or with `swap=` in `.wslconfig` (WSL2) followed by `wsl --shutdown`.

---

## 9. How it works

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

In plain words:

1. **Find containers.** Every 30 s it asks Docker for containers labelled `squeeze.enabled=true`, and finds each one's cgroup (the kernel's per-container memory accounting).
2. **Measure waiting.** The kernel counts how long a container's processes **waited for memory** (`memory.pressure`, called PSI). While docker-squeeze only takes unused memory, that stays at zero.
3. **Free a little.** Writing a number to `memory.reclaim` asks the kernel to free that many bytes from the container, least-recently-used first. It is a one-time request, **not a limit**: the app can always take the memory back.
4. **Back off when it hurts.** If the waiting time goes over the target (0.1% of the time), it stops and waits 10 steps (60 s) before probing again. Each container settles at what it really uses, and follows it as load changes.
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

## 10. Caveats

- **Slow on purpose.** At the defaults it takes 1–2 hours to reach a container's real usage. `squeeze.reclaim-ratio: "0.01"` is faster but more likely to cause short pauses.
- **Short pauses can happen.** The default target (the app may wait for memory 0.1% of the time) is conservative. Large steps can also cause brief latency spikes that the pressure measurement doesn't catch. For latency-sensitive services, use the gentle settings in [section 4](#4-which-containers-to-squeeze), or leave them out.
- **Databases manage their own cache.** PostgreSQL relies on page cache, so squeezing it means more disk reads. MySQL/InnoDB's buffer pool is app memory. It works, but think about it first.
- **The app doesn't use less; you stop paying for what it wasn't using.** The gain is room for more containers, or a smaller machine.
- **zram/zswap:** freed app memory is compressed in RAM rather than removed, so the machine gains less than the container's drop shows.
- **Recommendations need real load.** Let it run through your busiest days, ideally a week.

---

## 11. Development

```bash
python -m unittest discover -s tests -v
```

The tests run on any OS (Windows and macOS included), against a simulated cgroup tree and a fake Docker API: a 30-hour end-to-end run, the control formula, and the hold-off. Tested on real kernels: Docker Desktop for Windows (WSL2, kernel 6.18) and a NAS (kernel 6.18).

**Releases:** pushing to `main` builds `ghcr.io/enzopenisson/docker-squeeze:latest`. Pushing a tag like `v0.2.0` also builds `:0.2.0` and `:0.2` (GitHub Actions, amd64 + arm64):

```bash
git tag -a v0.2.0 -m "docker-squeeze 0.2.0" && git push origin v0.2.0
```

## License

MIT
