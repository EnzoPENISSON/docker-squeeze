"""The squeeze loop: PSI-feedback proactive reclaim, one controller per container.

Idea (same as Meta's Senpai/TMO): keep taking a little memory away from the
container, and watch whether its tasks start *waiting* for memory (PSI).
  - no stall  -> the memory we took was cold, take a bit more next time
  - stalls    -> we hit the working set, stop and let it grow back
Nothing is ever *limited*: memory.reclaim is a one-shot request, so the app can
always fault its pages back in. Worst case is a short slowdown, never an OOM kill.
"""

import logging
import os
import time
from collections import deque

from .cgroup import CgroupError, now_us, resolve_cgroup
from .docker_api import ContainerInfo
from .util import fmt_size, parse_size

log = logging.getLogger("docker-squeeze")

LABEL_PREFIX = "squeeze."

try:
    PAGE_SIZE = os.sysconf("SC_PAGE_SIZE")
except (AttributeError, ValueError, OSError):  # not on Linux (tests on Windows/macOS)
    PAGE_SIZE = 4096
MIN_WINDOW_FREED = 1024 * 1024  # judge refaults only once we've freed at least 1 MiB in the window


class Settings:
    """Tunables. Each can be overridden per container with a label 'squeeze.<name>'."""

    def __init__(
        self,
        target_pressure=0.001,   # 0.1% of the time stalled on memory = "too much"
        reclaim_ratio=0.002,     # take up to 0.2% of memory.current per interval
        max_step=parse_size("256M"),
        min_memory=parse_size("16M"),  # never squeeze below this
        dry_run=False,
        hold_off=10,             # ticks to wait after a backoff before reclaiming again
        refault_target=0.5,      # back off when this share of what we freed comes back (0 = off)
        refault_window=300,      # ticks over which freed and refaulted memory are compared (30 min)
        max_hold_off=1800,       # refault backoffs hold off one window, doubling each time, up to this (3 h)
    ):
        self.target_pressure = target_pressure
        self.reclaim_ratio = reclaim_ratio
        self.max_step = max_step
        self.min_memory = min_memory
        self.dry_run = dry_run
        self.hold_off = hold_off
        self.refault_target = refault_target
        self.refault_window = refault_window
        self.max_hold_off = max_hold_off

    def with_labels(self, labels):
        s = Settings(self.target_pressure, self.reclaim_ratio, self.max_step, self.min_memory, self.dry_run,
                     self.hold_off, self.refault_target, self.refault_window, self.max_hold_off)
        g = lambda k: labels.get(LABEL_PREFIX + k)  # noqa: E731
        try:
            if g("target-pressure") is not None:
                s.target_pressure = float(g("target-pressure")) / 100.0  # label is in percent
            if g("reclaim-ratio") is not None:
                s.reclaim_ratio = float(g("reclaim-ratio"))
            if g("max-step") is not None:
                s.max_step = parse_size(g("max-step"))
            if g("min-memory") is not None:
                s.min_memory = parse_size(g("min-memory"))
            if g("hold-off") is not None:
                s.hold_off = max(0, int(g("hold-off")))
            if g("refault-target") is not None:
                s.refault_target = max(0.0, float(g("refault-target")))
            if g("refault-window") is not None:
                s.refault_window = max(1, int(g("refault-window")))
            if g("max-hold-off") is not None:
                s.max_hold_off = max(0, int(g("max-hold-off")))
            if g("dry-run") is not None:
                s.dry_run = g("dry-run").lower() in ("1", "true", "yes")
        except ValueError as e:
            log.warning("bad squeeze label, using defaults: %s", e)
        return s


def compute_step(current, pressure, s):
    """How many bytes to reclaim this interval. 0 means back off.

    step = current * reclaim_ratio * (1 - pressure/target)
    -> full speed when there is no pressure at all, slowing linearly to zero
       as pressure approaches the target; nothing at or above the target.
    """
    if pressure >= s.target_pressure:
        return 0
    step = current * s.reclaim_ratio * (1.0 - pressure / s.target_pressure)
    step = min(step, s.max_step, max(0, current - s.min_memory))
    return int(step) if step >= 64 * 1024 else 0


class ContainerController:
    def __init__(self, info, cgroup, settings):
        self.info = info
        self.cg = cgroup
        self.s = settings
        self.last_total = None
        self.last_time = None
        self.pressure = 0.0
        self.current = 0
        self.reclaimed_total = 0
        self.last_step = 0
        self.backoffs = 0
        # Ticks left before we may reclaim again. Without this, a controller that has
        # reached the working set alternates: backoff -> one quiet interval -> reclaim
        # into the working set again -> stall -> backoff ... (seen on a real kernel:
        # PSI averaged ~9x the target). Holding off lets the refaulted pages settle.
        self.hold = 0
        self.start_current = None
        # Refault feedback. PSI misses a "free, then reload" cycle when the pages come
        # back fast (from zram or a warm disk cache): seen on a real NAS, where 2.2 GB
        # were reclaimed in under 3 hours while the containers ended up no smaller.
        # memory.stat's workingset_refault_* count pages that were evicted and then
        # needed again; if a large share of what we freed comes back, we're churning.
        self.last_refaults = None
        self.window = deque(maxlen=max(1, settings.refault_window))  # [freed, refaulted] per tick
        self.refault_ratio = None
        self.refaulted_total = 0
        # Refault backoffs in a row. Seen on the NAS with a 5-min window: apps that touch
        # all their memory every 15+ min (scheduled syncs, a headless browser) freed 9 GB
        # in a day and loaded it all back, backing off and resuming ~4000 times. Each
        # refault backoff doubles the next hold-off (up to max_hold_off), so a container
        # that keeps reloading is left alone for hours. Reset after a full window of
        # squeezing with no churn.
        self.strikes = 0
        self.clean_ticks = 0
        # True once we've found the bottom: pressure pushed back, we hit the floor,
        # or the kernel had nothing left to reclaim. From then on memory.current
        # tracks the real working set, so samples become meaningful for the advisor.
        self.converged = False

    def tick(self):
        """One control step. Returns a dict snapshot (also used for metrics/samples)."""
        t = now_us()
        total = self.cg.pressure_some_total_us()
        self.current = self.cg.memory_current()
        if self.start_current is None:
            self.start_current = self.current

        if self.last_total is None:  # first tick: just take a baseline
            self.last_total, self.last_time = total, t
            return self.snapshot(active=False)

        dt = max(1, t - self.last_time)
        self.pressure = max(0.0, (total - self.last_total) / dt)
        self.last_total, self.last_time = total, t
        churning = self._update_refaults()

        step = compute_step(self.current, self.pressure, self.s)
        if self.pressure >= self.s.target_pressure:
            # (re)start the hold-off on every backoff, without cutting short a longer refault hold-off
            self.hold = max(self.hold, self.s.hold_off)
        elif churning:
            self.strikes += 1
            self.clean_ticks = 0
            # Start at a whole window: a short first hold-off (10 ticks) resumed squeezing
            # before the next reload and freed more than v0.3.0 did (latency test, 2026-12-20).
            base = max(1, self.s.hold_off, self.s.refault_window)
            self.hold = min(max(base, self.s.max_hold_off), base * 2 ** min(self.strikes - 1, 30))
            self.backoffs += 1
            step = 0
            log.info("%s: %.0f%% of the memory freed in the last %d ticks came back (refaults), "
                     "backing off for %d ticks (refault backoff #%d in a row)",
                     self.info.name, self.refault_ratio * 100, len(self.window), self.hold, self.strikes)
            # Start a fresh window: the next refault backoff needs new freeing (>= 1 MiB)
            # to be judged on, so one burst of refaults counts as one strike.
            self.window.clear()
            self.refault_ratio = None
        elif self.hold > 0:
            self.hold -= 1
            log.debug("%s: holding off after backoff (%d ticks left, pressure %.4f%%)",
                      self.info.name, self.hold, self.pressure * 100)
            step = 0
        self.last_step = step
        if step > 0 and self.strikes:
            self.clean_ticks += 1
            if self.clean_ticks >= self.s.refault_window:  # a full window of squeezing, nothing came back
                log.info("%s: no refault backoff for %d ticks, hold-off back to %d ticks",
                         self.info.name, self.clean_ticks, self.s.hold_off)
                self.strikes = 0
                self.clean_ticks = 0
        if step == 0:
            if not self.s.dry_run:
                self.converged = True
            if self.pressure >= self.s.target_pressure:
                self.backoffs += 1
                log.debug("%s: pressure %.4f%% >= target, backing off", self.info.name, self.pressure * 100)
            return self.snapshot(active=False)

        if self.s.dry_run:
            log.info("%s: [dry-run] would reclaim %s (current %s, pressure %.4f%%)",
                     self.info.name, fmt_size(step), fmt_size(self.current), self.pressure * 100)
            return self.snapshot(active=True)

        full = self.cg.reclaim(step)
        if not full:
            self.converged = True
        after = self.cg.memory_current()
        freed = max(0, self.current - after)
        self.reclaimed_total += freed
        if self.window:
            self.window[-1][0] += freed
        self.current = after
        log.debug("%s: reclaim %s -> freed %s%s", self.info.name, fmt_size(step), fmt_size(freed),
                  "" if full else " (partial: nothing more reclaimable)")
        return self.snapshot(active=True)

    def _read_refaults(self):
        try:
            st = self.cg.memory_stat()
        except (OSError, ValueError):
            return None
        if "workingset_refault_anon" not in st and "workingset_refault_file" not in st:
            return None  # kernel < 5.9: feature off
        return st.get("workingset_refault_anon", 0) + st.get("workingset_refault_file", 0)

    def _update_refaults(self):
        """Record this interval's refaults; return True if we're freeing memory that comes back.
        Refaults are always counted (metrics); refault_target <= 0 only disables the decision."""
        pages = self._read_refaults()
        if pages is None:
            return False
        refaulted = 0
        if self.last_refaults is not None:
            refaulted = max(0, pages - self.last_refaults) * PAGE_SIZE
            self.refaulted_total += refaulted
        self.last_refaults = pages
        self.window.append([0, refaulted])  # freed is filled in after this tick's reclaim
        freed = sum(f for f, _ in self.window)
        back = sum(r for _, r in self.window)
        if freed < MIN_WINDOW_FREED:
            self.refault_ratio = None
            return False
        self.refault_ratio = back / freed
        return self.s.refault_target > 0 and self.refault_ratio >= self.s.refault_target

    def snapshot(self, active):
        return {
            "name": self.info.name,
            "service": self.info.service_key,
            "current": self.current,
            "start": self.start_current,
            "pressure": self.pressure,
            "step": self.last_step,
            "reclaimed_total": self.reclaimed_total,
            "backoffs": self.backoffs,
            "holding": self.hold > 0,
            "hold": self.hold,
            "strikes": self.strikes,
            "refaulted_total": self.refaulted_total,
            "refault_ratio": self.refault_ratio or 0.0,
            "active": active,
            "converged": self.converged,
            "dry_run": self.s.dry_run,
        }


class Squeezer:
    """Discovers containers, keeps one controller per container, runs the loop."""

    def __init__(self, docker, settings, store=None, interval=6.0, sample_every=60.0,
                 all_containers=False, cgroup_root="/sys/fs/cgroup", proc="/proc",
                 refresh_every=30.0, retention_days=30):
        self.docker = docker
        self.settings = settings
        self.store = store
        self.interval = interval
        self.sample_every = sample_every
        self.all_containers = all_containers
        self.cgroup_root = cgroup_root
        self.proc = proc
        self.refresh_every = refresh_every
        self.retention = retention_days * 86400
        self.controllers = {}  # container id -> ContainerController
        self._last_refresh = 0.0
        self._last_sample = 0.0
        self._last_prune = 0.0
        self.snapshots = {}

    def _wanted(self, labels):
        flag = (labels.get(LABEL_PREFIX + "enabled") or "").lower()
        if flag in ("false", "0", "no"):
            return False
        return self.all_containers or flag in ("true", "1", "yes")

    def refresh(self):
        label = None if self.all_containers else LABEL_PREFIX + "enabled"
        running = self.docker.list_running(label=label)
        seen = set()
        for c in running:
            cid = c["Id"]
            labels = c.get("Labels") or {}
            if not self._wanted(labels):
                continue
            seen.add(cid)
            if cid in self.controllers:
                continue
            info = ContainerInfo.from_inspect(self.docker.inspect(cid))
            cg = resolve_cgroup(cid, info.pid, self.cgroup_root, self.proc)
            if cg is None:
                log.warning("%s: cgroup not found (is /sys/fs/cgroup the host's cgroup v2?)", info.name)
                continue
            if not cg.supports_pressure() or not cg.supports_reclaim():
                log.warning("%s: kernel lacks memory.pressure or memory.reclaim (need cgroup v2, PSI, kernel >= 5.19)",
                            info.name)
                continue
            st = self.settings.with_labels(info.labels)
            self.controllers[cid] = ContainerController(info, cg, st)
            log.info("%s: squeezing (target pressure %.3f%%, ratio %.3f%%/tick, floor %s%s)", info.name,
                     st.target_pressure * 100, st.reclaim_ratio * 100, fmt_size(st.min_memory),
                     ", DRY RUN" if st.dry_run else "")
        for cid in list(self.controllers):
            if cid not in seen:
                log.info("%s: gone, stopping", self.controllers[cid].info.name)
                del self.controllers[cid]
                self.snapshots.pop(cid, None)

    def step(self, wall=None):
        wall = wall if wall is not None else time.time()
        if wall - self._last_refresh >= self.refresh_every:
            try:
                self.refresh()
            except Exception as e:  # docker restarting etc. -- keep squeezing known containers
                log.warning("container refresh failed: %s", e)
            self._last_refresh = wall

        record = self.store is not None and wall - self._last_sample >= self.sample_every
        for cid, ctl in list(self.controllers.items()):
            try:
                snap = ctl.tick()
            except (OSError, CgroupError) as e:  # container exited between refreshes
                log.info("%s: tick failed (%s), dropping", ctl.info.name, e)
                del self.controllers[cid]
                self.snapshots.pop(cid, None)
                continue
            self.snapshots[cid] = snap
            if record:
                try:
                    st = ctl.cg.memory_stat()
                    self.store.add(ctl.info, snap["current"], st.get("anon"), st.get("file"),
                                   ctl.cg.memory_peak(), snap["pressure"],
                                   squeezed=ctl.converged, ts=wall)
                except OSError:
                    pass
        if record:
            self._last_sample = wall
        if self.store is not None and wall - self._last_prune >= 3600:
            self.store.prune(self.retention, now=wall)
            self._last_prune = wall

    def run_forever(self):
        while True:
            started = time.monotonic()
            self.step()
            time.sleep(max(0.0, self.interval - (time.monotonic() - started)))
