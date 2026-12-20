# docker-squeeze

Proactive memory reclaim for Docker containers (a Senpai/TMO-style loop for plain Docker/Compose) plus a memory-limit advisor. See README.md for the user-facing description.

## Layout
- `docker_squeeze/controller.py` — the control loop. `compute_step()` is the core formula; `ContainerController.tick()` runs one step per container; `Squeezer` discovers containers and records samples.
- `docker_squeeze/cgroup.py` — cgroup v2 file access (`memory.current/stat/peak/pressure/reclaim`) and `resolve_cgroup()` (systemd driver, cgroupfs driver, /proc/<pid>/cgroup, glob fallback).
- `docker_squeeze/docker_api.py` — stdlib-only Docker Engine API client over the unix socket.
- `docker_squeeze/store.py` — SQLite samples. `squeezed=1` means "controller has converged to the working set"; the advisor only uses those rows when present.
- `docker_squeeze/advisor.py` — p95/max → mem_reservation/mem_limit, compose override output.
- `docker_squeeze/metrics.py` — Prometheus text endpoint.
- `docker_squeeze/cli.py` — `run`, `status`, `advise`. Global flags (`--socket`, `--cgroup-root`, `--proc`, `-v`) go BEFORE the subcommand.
- `.github/workflows/docker.yml` — CI: unit tests, then multi-arch (amd64+arm64) image pushed to `ghcr.io/enzopenisson/docker-squeeze` (`latest`, short sha, semver on `v*` tags). No secrets: uses GITHUB_TOKEN.
- `deploy/docker-compose.yml` — compose using the prebuilt image, starts in `--dry-run`; the one to paste on a NAS. The root `docker-compose.yml` builds from source.
- `docs/` — website (`index.html`, GitHub Pages via `.github/workflows/pages.yml`, live at https://enzopenisson.github.io/docker-squeeze/) and images. `python docs/make_images.py` regenerates logo, favicon, benchmark charts and the loop diagram in `docs/assets/` (-light/-dark for README `<picture>`, -themed with CSS variables inlined by the site). Benchmark numbers are hard-coded at the top of that script: update them after a new bench run. Charts follow the dataviz reference palette.
- `bench/latency.sh` — app latency WHILE squeezing (hot set every 1 s + periodic task), phases: no squeezer, then each image in SQ_IMAGES. BASELINE=0 skips the no-squeezer phase.
- `bench/run.sh` — with/without benchmark on nginx, redis, postgres, mysql, mongo (memory timeline + ab / redis-benchmark / pgbench / mariadb-slap / mongosh). `BENCH_SWAP=3G` adds a temp swapfile (Docker Desktop only). Results go to ./bench-results (git-ignored). Gotchas found while writing it: Redis 7 needs `--enable-debug-command yes` for DEBUG POPULATE; mysql:8.4 has no mysqlslap (use mariadb:11 `mariadb-slap --skip-ssl`); `WHERE id = FLOOR(RAND()*N)` makes MySQL full-scan, use `SET @r=...; ... WHERE id=@r`; busybox `date` has no %N.

## Rules
- Stdlib only, Python 3.8+. No runtime dependencies.
- Never set limits (memory.high/max) from the loop: only one-shot `memory.reclaim` writes, so the worst case is a stall, never an OOM kill.
- Two back-off signals: PSI pressure >= target, and refaults (memory.stat workingset_refault_anon+file, in pages) >= refault_target (0.5) of the bytes freed over the last refault_window (300 = 30 min) ticks, judged only once >= 1 MiB was freed in the window. Refaults are always counted for metrics; refault_target=0 only disables the decision. Missing counters (kernel < 5.9) = feature off. Added 2026-12-19 after the NAS run showed reclaim/refault churn that PSI never saw.
- Refault backoffs escalate (2026-12-20): each one in a row doubles the hold-off, starting at one window (max(hold_off, refault_window) * 2^(strikes-1), capped by max_hold_off = 1800 ticks = 3 h; a first version started at hold_off=10 ticks and, in bench/latency.sh, freed 2.5x more than v0.3.0 in the first 20 min) and clears the window, so one burst = one strike. strikes reset after refault_window ticks of actual reclaiming without churn. A PSI backoff never shortens a running hold (max()). Why: on the NAS with v0.3.0 (window 50, fixed hold 10), four containers (scheduled-sync apps + a headless browser) freed 9 GB in a day and reloaded 15.6 GB, ~4000 backoffs each: they touch everything every 15+ min, after the 5-min window had moved on. Sim (test_periodic_reload_gets_left_alone): 9.8 GB/day -> 1.0 GB/day (one probe per 3 h at the cap).

- Repo security (2026-12-19): rulesets block force-push/deletion of `main` and moving/deleting `v*` tags (fix a bad release with a NEW tag). Actions are pinned to commit SHAs and the base image by digest: Dependabot opens PRs to update them (review major bumps before merging). Secret scanning + push protection, CodeQL (python, actions), private vulnerability reporting are on. See SECURITY.md.
- Releases: bump `pyproject.toml`, `docker_squeeze/__init__.py`, the image tag in `deploy/docker-compose.yml`, README and `docs/index.html` + `docs/fr/index.html`, then push a `vX.Y.Z` tag and `gh release create`.

## Testing
`python -m unittest discover -s tests -v` — runs against a simulated cgroup tree + fake Docker API (works on Windows/macOS too). On Windows, close SQLite stores before a TemporaryDirectory is cleaned up (open files can't be deleted) and don't compare paths with "/" (os.path.join gives "\\").

The tool needs Linux with cgroup v2 and kernel >= 5.19. It does NOT run natively on Windows/macOS, but it does run **as a container under Docker Desktop**: the container shares the Docker Desktop VM's kernel with the containers it squeezes.
```
docker compose build
docker compose run --rm --no-deps docker-squeeze status
docker compose run --rm --no-deps docker-squeeze -v run --dry-run   # drop --dry-run to really reclaim
```
Run it as `python -m docker_squeeze` (cli.py has no `__main__` guard).

## Status / next ideas
- v0.3.0 (2026-12-19): refault-aware back-off. v0.2.0 was the docs, website, benchmark and security release (code identical to 0.1.0). First run on a real kernel done 2026-12-19 under Docker Desktop (see Testing status). Not yet run on a bare-metal/VM Linux host.
- Ideas: use Docker events instead of 30 s polling; per-container swap awareness (memory.swap.max); a Grafana dashboard JSON; KSM opt-in wrapper (idea #3 from the original brainstorm).

## Project history (from the original Claude chat, 2026-12-19)

### Why this project exists
The user asked whether any project exists to "compact" the RAM of Docker containers. The existing building blocks were reviewed:
- KSM (kernel same-page merging): dedups identical pages; needs opt-in (madvise / prctl PR_SET_MEMORY_MERGE / ksm_preload); side-channel risk.
- zram / zswap: compress cold pages in RAM.
- Proactive reclaim: cgroup v2 `memory.reclaim` + PSI feedback, as in Meta's Senpai / TMO (github.com/facebookincubator/senpai). Senpai is an oomd plugin, not Docker-native.
- CRIU: checkpoint/restore idle containers (`docker checkpoint`, experimental).
- docker-slim / SlimToolkit only shrinks images on disk, not RAM.

Gaps identified (ideas brainstormed):
1. A Docker-native Senpai (squeeze loop driven by labels, Prometheus metrics). <- BUILT
2. A memory right-sizing advisor for Docker Compose (VPA equivalent; emits docker-compose.override.yml). <- BUILT
3. One-step KSM enabler (`ksm-exec` entrypoint wrapper calling prctl, + report from /proc/<pid>/ksm_stat of shared bytes per container). Not built yet.
4. Scale-to-zero with CRIU hibernation (like Sablier but freezing instead of stopping). Not built; hardest (CRIU is finicky with networking).
The user chose 1 + 2 combined into a single tool: docker-squeeze.

### Design decisions
- Python stdlib only, single package, CLI with `run` / `status` / `advise`.
- Control law (in `compute_step`): pressure = delta(PSI "some" total us) / interval. If pressure >= target -> reclaim 0 (back off). Else step = current * reclaim_ratio * (1 - pressure/target), clamped by max_step and by (current - min_memory); steps < 64 KiB are skipped.
- Defaults: interval 6 s, target pressure 0.1%, reclaim ratio 0.2% per step, max step 256M, floor 16M. All overridable per container via `squeeze.*` labels; global flags on `run`.
- Opt-in by label `squeeze.enabled=true`; `--all` mode with `squeeze.enabled=false` opt-out.
- Container list refreshed by polling every 30 s (Docker events would be better).
- Samples stored in SQLite every 60 s; retention 30 days; pruning uses the loop's clock (`now=wall`), not time.time().
- "Converged" flag: a controller is converged once it backs off, hits the floor, or the kernel returns EAGAIN (nothing more reclaimable). Only converged samples are used by the advisor.
- Advisor: mem_reservation = p95(working set) * 1.15; mem_limit = max(ws max, anon max) * 1.5, and at least reservation * 1.25; values rounded up to 16 MiB. Confidence: low if < 24 h or never converged, medium < 7 days, high >= 7 days.
- Non-compose containers get `docker run --memory/--memory-reservation` flags instead of compose YAML.
- `run` refuses to start (exit 2) if the cgroup root is not cgroup v2 with the memory controller; warns if the host has no swap (then only page cache can be reclaimed, heaps cannot shrink).

### Bugs found and fixed during development
- Pruning originally used real time.time() while the loop used a simulated wall clock -> wiped all test data. Fixed by passing `now`.
- The advisor originally counted warm-up samples (before squeezing finished) -> recommended limits 2-3x too high (e.g. 3 GB instead of 1.36 GB). Fixed with the converged flag.
- Global CLI flags must come BEFORE the subcommand (`docker-squeeze --cgroup-root X run`).

### Testing status
- 11 unit tests pass (also on Windows since 2026-12-19, after the two Windows-only test fixes above) (`python -m unittest discover -s tests -v`): util, step formula, label overrides, a simulated "kernel" (SimCgroup: working set + cold memory, stalls of 5 ms per MB reclaimed into the working set), cgroup path resolution, and a 30-hour end-to-end run with a fake Docker API checking the advisor output.
- First real-kernel run 2026-12-19, on Docker Desktop for Windows (WSL2 VM, kernel 6.18.33.2-microsoft-standard-WSL2, cgroup v2 with memory controller + PSI, cgroupfs driver: containers at /sys/fs/cgroup/docker/<id>, no swap in the VM).
  - `status`: cgroup resolution, memory.stat and PSI reads all worked; memory.reclaim present.
  - Real `run --interval 3` on a labelled alpine container holding ~400M page cache: each tick asked ~840K and the kernel freed ~1.0-1.3M; 412M -> 381M in 90 s with 0% PSI, no errors. Slow by design (0.2%/tick).
  - Heap reclaim, same day: temporary 2G swapfile added inside the VM via `docker run --rm --privileged --pid=host alpine nsenter -t 1 -m -- swapon ...` (removed afterwards; see CLAUDE.local.md for host-specific notes). A python container with 400M anon, of which a 50M hot set is touched every second, run with `--interval 3 --reclaim-ratio 0.03`: 405M -> 52M in ~3.5 min (~12M/tick), then PSI rose above target and the loop backed off. The app's hot-loop timing stayed at 0.6-0.8 ms throughout (one 1.3 ms). Backoff works on a real kernel.
  - Seen at steady state without hold-off: the loop alternated backoff / ~1.6M reclaim every tick; PSI at backoffs averaged 0.87% (0.17-1.52%), ~9x the 0.1% target.
  - Fixed 2026-12-19 with `hold_off` (Settings, `--hold-off`, label `squeeze.hold-off`, default 10 ticks, 0 = old behaviour): after a backoff, no reclaim for N ticks; the countdown restarts on every backoff. Same real-kernel test again: after convergence, 2 backoffs in 93 s with PSI 0.13% and 0.15% (was 7 in 36 s at up to 1.52%), PSI 0.000% on all 20 hold ticks, app hot pass median 0.70 ms / p95 1.26 ms. Covered by test_hold_off_stops_oscillation (sim: working-set hits 100 -> 17 per 200 ticks).
  - Open question: while squeezing cold memory (PSI 0), the app had latency spikes: 92 ms on the first 12M reclaim, then 3-10 ms every ~10-30 s (median stayed 0.70 ms). PSI didn't see them, so likely reclaim CPU work on the VM's 2 vCPUs rather than refaults; unverified. Smaller --reclaim-ratio / --max-step would reduce them.
  - Benchmark 2026-12-19 (bench/run.sh, Docker Desktop, 3G swapfile, --interval 3 --reclaim-ratio 0.02, 12 min, containers idle): 2388M -> 82M (all at the 16M floor except postgres 18M; only postgres backed off, 6x). After re-running the benchmarks: 1223M. First run after squeeze slower (mysql 3x, nginx files 2.5x, mongo +58%, redis SET -29%, postgres -14%); second run within ~5%.
  - Benchmark rerun 2026-12-20 with the 0.4.0 code (same settings): 3007M -> 201M (-93%; postgres/mysql/mongo pushed back 22x and stopped at 49-69M because of the 10-tick hold-off), 1398M after the benchmarks again. 1st run: nginx files 3.5x, mysql 1.8x, mongo +49%, redis SET -25%, postgres -13%; 2nd run within -7..+8%. No refault backoffs (idle containers). Numbers in README section 3 and the website.
  - bench/latency.sh (added 2026-12-20): app with 50M hot set touched every 1 s + 250M heap/100M file touched every 3 min, measured while squeezing. Hot set: p95/p99 unchanged with 0.3.0 and 0.4.0, 1-2 passes > 5 ms (max 31 ms) at the first big steps. Unexplained: with 0.4.0 the hot median went 0.47 -> 0.65 ms after 18 min and stayed there during a hold-off with no reclaim (not THP: VM has THP=madvise, 0 AnonHugePages). bench/run.sh wipes ./bench-results/*.txt, so latency.sh writes to ./bench-results/latency/.
  - Not yet exercised on a real kernel: EAGAIN convergence, the advisor on real samples, systemd cgroup driver, rootless Docker.

### Suggested next steps
1. Continue real-kernel testing: look into the latency spikes during squeezing (see Testing status), a long run to see EAGAIN convergence and the advisor on real data, then a Linux host with the systemd cgroup driver and rootless Docker.
2. Replace 30 s polling with the Docker events stream.
3. Per-container swap awareness (memory.swap.max = 0 means anon can't shrink; report it in `status`).
4. Grafana dashboard JSON for the Prometheus metrics.
5. Idea #3: KSM opt-in wrapper + savings report.
6. Done 2026-12-19: git initialized, pushed to a private GitHub repo (see CLAUDE.local.md).
