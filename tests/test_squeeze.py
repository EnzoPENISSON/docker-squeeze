"""Tests run against a fake cgroup v2 tree and a fake Docker API, plus a tiny
'kernel' simulation: a container with a fixed working set and some cold memory.
Reclaiming cold memory is free; reclaiming into the working set causes stalls
(PSI pressure) and the pages fault back in."""

import os
import tempfile
import unittest
from unittest import mock

from docker_squeeze import controller as ctl_mod
from docker_squeeze.advisor import compose_override, format_table, recommend
from docker_squeeze.cgroup import Cgroup, resolve_cgroup
from docker_squeeze.controller import ContainerController, Settings, Squeezer, compute_step
from docker_squeeze.docker_api import ContainerInfo
from docker_squeeze.store import Store
from docker_squeeze.util import compose_size, parse_size, percentile

MB = 1024 * 1024


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


class SimCgroup(Cgroup):
    """A cgroup dir on disk whose memory.reclaim behaves like a (very) simple kernel."""

    def __init__(self, path, working_set, cold, churn=None):
        super().__init__(path)
        self.ws = working_set
        self.mem = working_set + cold
        self.stall_total = 0
        # churn: share of each reclaim that the app loads back before the next tick,
        # fast enough that it causes no stall (zram / warm disk cache). None = no
        # workingset counters in memory.stat at all (kernel < 5.9).
        self.churn = churn
        self.refault_pages = 0
        self.pending = 0
        os.makedirs(path, exist_ok=True)
        open(os.path.join(path, "memory.reclaim"), "w").close()
        self.flush()

    def flush(self):
        write(os.path.join(self.path, "memory.current"), f"{self.mem}\n")
        anon = int(self.ws * 0.7)
        stat = f"anon {anon}\nfile {self.mem - anon}\nkernel 0\n"
        if self.churn is not None:
            stat += f"workingset_refault_anon 0\nworkingset_refault_file {self.refault_pages}\n"
        write(os.path.join(self.path, "memory.stat"), stat)
        write(os.path.join(self.path, "memory.peak"), f"{self.ws + 400 * MB}\n")
        write(os.path.join(self.path, "memory.pressure"),
              f"some avg10=0.00 avg60=0.00 avg300=0.00 total={self.stall_total}\n"
              f"full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")

    def app_step(self):
        """The app touches again the part of the last reclaim it still needed."""
        if self.pending:
            self.mem += self.pending
            self.refault_pages += self.pending // 4096
            self.pending = 0
            self.flush()

    def reclaim(self, nbytes):
        self.mem -= nbytes
        if self.churn:
            self.pending += int(nbytes * self.churn)
        full = True
        if self.mem < self.ws:
            # took working-set pages: tasks stall while they fault back in
            self.stall_total += int((self.ws - self.mem) / MB * 5000)  # 5 ms stall per MB refaulted
            self.mem = self.ws
            full = False
        self.flush()
        return full


class PeriodicCgroup(SimCgroup):
    """An app (like the sync apps' RSS sync) that is idle between tasks but touches all
    its memory every `period` ticks: everything reclaimed since the last task comes
    back at once, from zram or a warm disk cache, without any PSI stall."""

    def __init__(self, path, working_set, periodic, period):
        super().__init__(path, working_set, periodic, churn=0.0)
        self.full = working_set + periodic
        self.period = period
        self.ticks = 0
        self.touching = True

    def app_step(self):
        self.ticks += 1
        if self.touching and self.ticks % self.period == 0 and self.mem < self.full:
            self.refault_pages += (self.full - self.mem) // 4096
            self.mem = self.full
            self.flush()


class FakeClock:
    def __init__(self):
        self.t = 0

    def __call__(self):
        return self.t


class UtilTests(unittest.TestCase):
    def test_sizes(self):
        self.assertEqual(parse_size("512M"), 512 * MB)
        self.assertEqual(parse_size("1.5g"), int(1.5 * 1024 * MB))
        self.assertEqual(parse_size("4096"), 4096)
        self.assertEqual(compose_size(300 * MB), "304m")
        self.assertEqual(compose_size(1024 * MB), "1g")
        self.assertEqual(percentile([1, 2, 3, 4, 5], 50), 3)


class StepTests(unittest.TestCase):
    def test_full_speed_at_zero_pressure(self):
        s = Settings(reclaim_ratio=0.01)
        self.assertEqual(compute_step(1000 * MB, 0.0, s), int(10 * MB))

    def test_backs_off_at_target(self):
        s = Settings(target_pressure=0.001)
        self.assertEqual(compute_step(1000 * MB, 0.001, s), 0)
        self.assertEqual(compute_step(1000 * MB, 0.5, s), 0)

    def test_slows_near_target(self):
        s = Settings(target_pressure=0.001, reclaim_ratio=0.01)
        self.assertAlmostEqual(compute_step(1000 * MB, 0.0005, s), 5 * MB, delta=MB * 0.01)

    def test_respects_floor_and_max_step(self):
        s = Settings(reclaim_ratio=0.5, max_step=8 * MB, min_memory=95 * MB)
        self.assertEqual(compute_step(100 * MB, 0.0, s), 5 * MB)
        s = Settings(reclaim_ratio=0.5, max_step=8 * MB, min_memory=0)
        self.assertEqual(compute_step(100 * MB, 0.0, s), 8 * MB)

    def test_labels_override(self):
        s = Settings().with_labels({"squeeze.target-pressure": "0.5", "squeeze.min-memory": "1G",
                                    "squeeze.dry-run": "true", "squeeze.hold-off": "3",
                                    "squeeze.refault-target": "0.3", "squeeze.refault-window": "20",
                                    "squeeze.max-hold-off": "100"})
        self.assertAlmostEqual(s.target_pressure, 0.005)
        self.assertEqual(s.min_memory, 1024 * MB)
        self.assertTrue(s.dry_run)
        self.assertEqual(s.hold_off, 3)
        self.assertAlmostEqual(s.refault_target, 0.3)
        self.assertEqual(s.refault_window, 20)
        self.assertEqual(s.max_hold_off, 100)
        self.assertEqual(Settings().hold_off, 10)


class ControllerSimTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = FakeClock()
        p = mock.patch.object(ctl_mod, "now_us", self.clock)
        p.start()
        self.addCleanup(p.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def run_sim(self, cg, settings, ticks):
        info = ContainerInfo("abc", "/web", 1, {})
        c = ContainerController(info, cg, settings)
        snaps = []
        for _ in range(ticks):
            self.clock.t += 6_000_000  # 6 s
            snaps.append(c.tick())
        return c, snaps

    def test_converges_to_working_set_without_killing(self):
        cg = SimCgroup(os.path.join(self.tmp.name, "cg"), working_set=300 * MB, cold=700 * MB)
        c, snaps = self.run_sim(cg, Settings(reclaim_ratio=0.02, max_step=64 * MB), 600)
        # ended close to the working set, never below it
        self.assertLess(cg.mem, 300 * MB * 1.10)
        self.assertGreaterEqual(cg.mem, 300 * MB)
        self.assertGreater(c.reclaimed_total, 600 * MB)
        # once it hit the working set it backed off at least once
        self.assertGreater(c.backoffs, 0)

    def test_dry_run_changes_nothing(self):
        cg = SimCgroup(os.path.join(self.tmp.name, "cg"), working_set=300 * MB, cold=700 * MB)
        c, snaps = self.run_sim(cg, Settings(dry_run=True), 50)
        self.assertEqual(cg.mem, 1000 * MB)
        self.assertTrue(any(s["active"] for s in snaps))

    def test_hold_off_stops_oscillation(self):
        # Seen on a real kernel: once at the working set, the controller alternated
        # backoff / reclaim every tick. Count reclaims that dug into the working set
        # (each one causes stalls) over 200 ticks after convergence.
        def hits(hold_off):
            cg = SimCgroup(os.path.join(self.tmp.name, f"cg{hold_off}"), working_set=50 * MB, cold=350 * MB)
            c, _ = self.run_sim(cg, Settings(reclaim_ratio=0.03, hold_off=hold_off), 150)
            self.assertLess(cg.mem, 50 * MB * 1.10)  # converged either way
            before = cg.stall_total
            n = 0
            for _ in range(200):
                self.clock.t += 6_000_000
                prev = cg.stall_total
                c.tick()
                n += cg.stall_total > prev
            return n, cg.stall_total - before

        n0, stall0 = hits(0)
        n10, stall10 = hits(10)
        self.assertGreater(n0, 80)          # old behaviour: every other tick
        self.assertLessEqual(n10, 200 // 11 + 1)  # at most once per hold-off cycle
        self.assertLess(stall10, stall0 / 4)

    def run_churn(self, churn, settings, ticks=600):
        cg = SimCgroup(os.path.join(self.tmp.name, f"churn{churn}{settings.refault_target}"),
                       working_set=50 * MB, cold=350 * MB, churn=churn)
        c = ContainerController(ContainerInfo("abc", "/web", 1, {}), cg, settings)
        for _ in range(ticks):
            self.clock.t += 6_000_000
            cg.app_step()
            c.tick()
        return c, cg

    def test_refaults_stop_churn(self):
        # Seen on a real NAS: most of what was freed came straight back, without any
        # PSI stall, so the loop kept freeing the same memory for hours.
        old, old_cg = self.run_churn(0.9, Settings(reclaim_ratio=0.02, refault_target=0))
        new, new_cg = self.run_churn(0.9, Settings(reclaim_ratio=0.02))
        self.assertEqual(old.backoffs, 0)                     # PSI never saw it
        self.assertGreater(old.reclaimed_total, 1000 * MB)    # freed the same memory over and over
        self.assertGreater(new.backoffs, 0)
        self.assertLess(new.reclaimed_total, old.reclaimed_total / 5)
        self.assertGreater(new.refaulted_total, 0)
        self.assertGreater(old.refaulted_total, 1000 * MB)    # counted even with the feature off

    def run_periodic(self, name, settings, ticks, cg=None, c=None):
        cg = cg or PeriodicCgroup(os.path.join(self.tmp.name, name), working_set=50 * MB,
                                  periodic=350 * MB, period=150)  # touched every 15 min
        c = c or ContainerController(ContainerInfo("abc", "/web", 1, {}), cg, settings)
        for _ in range(ticks):
            self.clock.t += 6_000_000
            cg.app_step()
            c.tick()
        return c, cg

    def test_periodic_reload_gets_left_alone(self):
        # Seen on the NAS with v0.3.0 (5-min window, fixed 10-tick hold-off): apps that
        # touch everything every 15+ min loaded back all of the 9 GB freed in a day.
        day = 14400  # ticks of 6 s
        old, _ = self.run_periodic("old", Settings(refault_window=50, max_hold_off=10), day)
        new, _ = self.run_periodic("new", Settings(), day)
        # old: ~9.8 GB freed and reloaded. new: hold-offs of 300, 600, 1200 ticks, then
        # one probe every 1800 ticks (3 h): ~1.0 GB a day in all.
        self.assertGreater(old.reclaimed_total, 5000 * MB)
        self.assertLess(new.reclaimed_total, old.reclaimed_total / 5)
        self.assertGreaterEqual(new.strikes, 4)  # reached the cap: 300 * 2**3 > 1800
        self.assertLessEqual(new.hold, Settings().max_hold_off)

    def test_hold_off_resets_when_memory_stops_coming_back(self):
        # The doubling must not give up for good: once the app stops reloading, the
        # controller squeezes again after at most one max hold-off.
        c, cg = self.run_periodic("reset", Settings(), 14400)
        cg.touching = False
        self.run_periodic("reset", Settings(), 1800 + 1500, cg=cg, c=c)
        self.assertLess(cg.mem, 50 * MB * 1.10)
        self.assertEqual(c.strikes, 0)

    def test_refaults_dont_block_real_savings(self):
        # Truly cold memory (nothing comes back): refault feedback must not get in the way.
        c, cg = self.run_churn(0.0, Settings(reclaim_ratio=0.02), ticks=300)
        self.assertLess(cg.mem, 50 * MB * 1.10)
        self.assertEqual(c.refaulted_total, 0)

    def test_old_kernel_without_refault_counters(self):
        cg = SimCgroup(os.path.join(self.tmp.name, "oldk"), working_set=50 * MB, cold=350 * MB)  # churn=None
        c, _ = self.run_sim(cg, Settings(reclaim_ratio=0.02), 300)
        self.assertLess(cg.mem, 50 * MB * 1.10)
        self.assertIsNone(c.refault_ratio)

    def test_floor(self):
        cg = SimCgroup(os.path.join(self.tmp.name, "cg"), working_set=50 * MB, cold=500 * MB)
        self.run_sim(cg, Settings(reclaim_ratio=0.05, min_memory=400 * MB), 300)
        self.assertGreaterEqual(cg.mem, 400 * MB)


class ResolveTests(unittest.TestCase):
    def test_systemd_and_cgroupfs_and_proc(self):
        with tempfile.TemporaryDirectory() as root:
            cid = "a" * 64
            write(f"{root}/cg/system.slice/docker-{cid}.scope/memory.current", "1\n")
            self.assertTrue(resolve_cgroup(cid, None, f"{root}/cg").path.endswith(f"docker-{cid}.scope"))

            cid2 = "b" * 64
            write(f"{root}/cg/docker/{cid2}/memory.current", "1\n")
            self.assertTrue(resolve_cgroup(cid2, None, f"{root}/cg").path.replace(os.sep, "/").endswith(f"docker/{cid2}"))

            cid3 = "c" * 64
            write(f"{root}/cg/custom/parent/x/memory.current", "1\n")
            write(f"{root}/proc/42/cgroup", "0::/custom/parent/x\n")
            self.assertTrue(resolve_cgroup(cid3, 42, f"{root}/cg", f"{root}/proc").path.endswith("custom/parent/x"))

            self.assertIsNone(resolve_cgroup("d" * 64, None, f"{root}/cg"))


class FakeDocker:
    def __init__(self, containers):
        self.containers = containers  # id -> inspect dict

    def list_running(self, label=None):
        out = []
        for cid, d in self.containers.items():
            labels = d["Config"]["Labels"]
            if label and label.split("=")[0] not in labels:
                continue
            out.append({"Id": cid, "Labels": labels})
        return out

    def inspect(self, cid):
        return self.containers[cid]


class EndToEndTests(unittest.TestCase):
    def test_squeeze_record_advise(self):
        clock = FakeClock()
        with tempfile.TemporaryDirectory() as root, mock.patch.object(ctl_mod, "now_us", clock):
            cg_root = os.path.join(root, "cg")
            web_id, db_id, other_id = "1" * 64, "2" * 64, "3" * 64
            sims = {
                web_id: SimCgroup(f"{cg_root}/system.slice/docker-{web_id}.scope", 200 * MB, 600 * MB),
                db_id: SimCgroup(f"{cg_root}/system.slice/docker-{db_id}.scope", 900 * MB, 1100 * MB),
                other_id: SimCgroup(f"{cg_root}/system.slice/docker-{other_id}.scope", 100 * MB, 100 * MB),
            }

            def mk(cid, name, svc, labels):
                base = {"com.docker.compose.project": "shop", "com.docker.compose.service": svc}
                base.update(labels)
                return {"Id": cid, "Name": "/" + name, "State": {"Pid": 0}, "Config": {"Labels": base}}

            docker = FakeDocker({
                web_id: mk(web_id, "shop-web-1", "web", {"squeeze.enabled": "true"}),
                db_id: mk(db_id, "shop-db-1", "db", {"squeeze.enabled": "true", "squeeze.min-memory": "512M"}),
                other_id: mk(other_id, "shop-cache-1", "cache", {}),  # not labelled: untouched
            })
            store = Store(os.path.join(root, "samples.db"))
            sq = Squeezer(docker, Settings(reclaim_ratio=0.02, max_step=64 * MB), store=store,
                          interval=6, sample_every=60, cgroup_root=cg_root)

            # swap the real Cgroup objects for our simulated ones after discovery
            wall = 1_700_000_000.0
            sq.step(wall=wall)
            for cid, c in sq.controllers.items():
                c.cg = sims[cid]
            self.assertEqual(set(sq.controllers), {web_id, db_id})

            for i in range(1, 30 * 600):  # 30 hours of 6 s ticks
                clock.t += 6_000_000
                sq.step(wall=wall + i * 6)

            self.assertLess(sims[web_id].mem, 230 * MB)
            self.assertLess(sims[db_id].mem, 1000 * MB)
            self.assertEqual(sims[other_id].mem, 200 * MB)  # not opted in

            recs = recommend(store, days=7, now=wall + 30 * 3600)
            by = {r.compose_service: r for r in recs}
            self.assertIn("web", by)
            self.assertIn("db", by)
            self.assertEqual(by["web"].confidence, "medium")
            # limit must cover the working set with headroom
            self.assertGreaterEqual(by["web"].limit, 200 * MB * 1.3)
            self.assertGreaterEqual(by["db"].limit, 900 * MB * 1.3)
            # ...but must not be inflated by the warm-up samples before convergence
            self.assertLess(by["web"].limit, 200 * MB * 1.6)
            self.assertLess(by["db"].limit, 900 * MB * 1.6)

            text = compose_override(recs, project="shop")
            self.assertIn("  web:", text)
            self.assertIn("mem_limit:", text)
            print("\n" + format_table(recs) + "\n\n" + text)

            from docker_squeeze.metrics import render
            m = render(sq.snapshots)
            self.assertIn('squeeze_reclaimed_bytes_total{container="shop-web-1",service="shop/web"}', m)
            store.close()  # Windows can't delete an open SQLite file


if __name__ == "__main__":
    unittest.main()
