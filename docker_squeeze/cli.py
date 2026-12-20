"""docker-squeeze command line.

  docker-squeeze run      squeeze labelled containers forever (the daemon)
  docker-squeeze status   one-shot view of containers' memory and pressure
  docker-squeeze advise   recommend mem_limit / mem_reservation from recorded data
"""

import argparse
import logging
import os
import sys

from . import __version__
from .advisor import compose_override, docker_run_flags, format_table, recommend
from .cgroup import host_swap_status, resolve_cgroup
from .controller import Settings, Squeezer
from .docker_api import ContainerInfo, DockerClient
from .store import Store
from .util import fmt_size, parse_size

log = logging.getLogger("docker-squeeze")

DEFAULT_DB = os.environ.get("SQUEEZE_DB", "/var/lib/docker-squeeze/samples.db")


def check_cgroup_v2(root):
    try:
        controllers = open(os.path.join(root, "cgroup.controllers")).read().split()
    except OSError:
        controllers = []
    if "memory" not in controllers:
        log.error("%s is not a cgroup v2 hierarchy with the memory controller. docker-squeeze needs "
                  "cgroup v2 (default on Ubuntu 22.04+, Debian 11+, Fedora 31+, RHEL 9). "
                  "If running in a container, use `cgroup: host` and mount /sys/fs/cgroup rw.", root)
        return False
    return True


def cmd_run(a):
    if not check_cgroup_v2(a.cgroup_root):
        return 2
    total_swap, zswap = host_swap_status(a.proc, "/sys")
    if total_swap == 0:
        log.warning("host has no swap: only page cache can be reclaimed, anonymous memory (heaps) "
                    "cannot shrink. Add a swapfile or zram to squeeze heaps too.")
    else:
        log.info("swap: %s, zswap %s", fmt_size(total_swap), "on" if zswap else "off")

    settings = Settings(
        target_pressure=a.target_pressure / 100.0,
        reclaim_ratio=a.reclaim_ratio,
        max_step=parse_size(a.max_step),
        min_memory=parse_size(a.min_memory),
        hold_off=a.hold_off,
        refault_target=a.refault_target,
        refault_window=a.refault_window,
        max_hold_off=a.max_hold_off,
        dry_run=a.dry_run,
    )
    store = None if a.no_record else Store(a.db)
    sq = Squeezer(DockerClient(a.socket), settings, store=store, interval=a.interval,
                  sample_every=a.sample_every, all_containers=a.all, cgroup_root=a.cgroup_root,
                  proc=a.proc, retention_days=a.retention_days)
    if a.metrics_port:
        from .metrics import serve
        serve(sq, a.metrics_port)
        log.info("metrics on :%d/metrics", a.metrics_port)
    log.info("docker-squeeze %s started (%s containers, interval %.0fs)", __version__,
             "all" if a.all else "labelled squeeze.enabled=true", a.interval)
    try:
        sq.run_forever()
    except KeyboardInterrupt:
        pass
    return 0


def _avg10(cg):
    try:
        for line in open(os.path.join(cg.path, "memory.pressure")):
            if line.startswith("some "):
                return float(line.split()[1].split("=")[1])
    except OSError:
        pass
    return None


def cmd_status(a):
    d = DockerClient(a.socket)
    rows = []
    for c in d.list_running():
        info = ContainerInfo.from_inspect(d.inspect(c["Id"]))
        cg = resolve_cgroup(info.id, info.pid, a.cgroup_root, a.proc)
        if not cg:
            rows.append((info.name, "?", "?", "?", "?", "cgroup not found", ""))
            continue
        st = cg.memory_stat()
        p = _avg10(cg)
        lbl = (info.labels.get("squeeze.enabled") or "").lower()
        rows.append((
            info.name,
            fmt_size(cg.memory_current()),
            fmt_size(st.get("anon", 0)),
            fmt_size(st.get("file", 0)),
            f"{p:.2f}%" if p is not None else "n/a",
            "yes" if cg.supports_reclaim() else "NO (kernel < 5.19)",
            "on" if lbl in ("true", "1", "yes") else ("off" if lbl else "-"),
        ))
    print(f"{'CONTAINER':30} {'CURRENT':>8} {'ANON':>8} {'FILE':>8} {'PSI10':>7}  {'RECLAIM':10} LABEL")
    for r in rows:
        print(f"{r[0][:30]:30} {r[1]:>8} {r[2]:>8} {r[3]:>8} {r[4]:>7}  {r[5]:10} {r[6]}")
    print("\nFILE = page cache (cheap to drop). ANON = heap/stack (needs swap/zswap to shrink).")
    return 0


def cmd_advise(a):
    if not os.path.exists(a.db):
        print(f"no data at {a.db}: run `docker-squeeze run` for a while first", file=sys.stderr)
        return 1
    recs = recommend(Store(a.db), days=a.days, reservation_headroom=a.reservation_headroom,
                     limit_headroom=a.limit_headroom)
    if not recs:
        print("no samples in the selected window", file=sys.stderr)
        return 1
    print(format_table(recs))
    flags = docker_run_flags(recs)
    if flags:
        print("\nNon-compose containers (docker run flags):\n" + flags)
    if a.compose_override:
        text = compose_override(recs, project=a.project)
        if a.compose_override == "-":
            print("\n" + text)
        else:
            with open(a.compose_override, "w") as f:
                f.write(text)
            print(f"\nwrote {a.compose_override}")
    return 0


def build_parser():
    p = argparse.ArgumentParser(prog="docker-squeeze", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("--socket", default=os.environ.get("DOCKER_SOCKET", "/var/run/docker.sock"))
    p.add_argument("--cgroup-root", default="/sys/fs/cgroup")
    p.add_argument("--proc", default="/proc")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="squeeze containers continuously")
    r.add_argument("--all", action="store_true",
                   help="squeeze every container unless labelled squeeze.enabled=false")
    r.add_argument("--dry-run", action="store_true", help="log what would be reclaimed, change nothing")
    r.add_argument("--interval", type=float, default=6.0, help="seconds between steps (default 6)")
    r.add_argument("--target-pressure", type=float, default=0.1,
                   help="max %% of time stalled on memory before backing off (default 0.1)")
    r.add_argument("--reclaim-ratio", type=float, default=0.002,
                   help="fraction of memory.current reclaimed per step at zero pressure (default 0.002)")
    r.add_argument("--max-step", default="256M")
    r.add_argument("--min-memory", default="16M", help="never squeeze a container below this")
    r.add_argument("--hold-off", type=int, default=10,
                   help="intervals to wait after a backoff before reclaiming again (default 10, 0 = off)")
    r.add_argument("--refault-target", type=float, default=0.5,
                   help="back off when this share of the freed memory comes back (refaults); default 0.5, 0 = off")
    r.add_argument("--refault-window", type=int, default=300,
                   help="intervals over which freed and refaulted memory are compared (default 300 = 30 min)")
    r.add_argument("--max-hold-off", type=int, default=1800,
                   help="the hold-off doubles on each refault backoff in a row, up to this many intervals "
                        "(default 1800 = 3 h)")
    r.add_argument("--db", default=DEFAULT_DB)
    r.add_argument("--no-record", action="store_true", help="don't store samples for the advisor")
    r.add_argument("--sample-every", type=float, default=60.0)
    r.add_argument("--retention-days", type=int, default=30)
    r.add_argument("--metrics-port", type=int, default=0, help="serve Prometheus metrics on this port")
    r.set_defaults(func=cmd_run)

    s = sub.add_parser("status", help="show containers' memory now")
    s.set_defaults(func=cmd_status)

    v = sub.add_parser("advise", help="recommend memory limits from recorded data")
    v.add_argument("--db", default=DEFAULT_DB)
    v.add_argument("--days", type=float, default=7)
    v.add_argument("--project", help="only this compose project in the override file")
    v.add_argument("--compose-override", metavar="FILE",
                   help="write a docker-compose.override.yml ('-' for stdout)")
    v.add_argument("--reservation-headroom", type=float, default=1.15)
    v.add_argument("--limit-headroom", type=float, default=1.5)
    v.set_defaults(func=cmd_advise)
    return p


def main(argv=None):
    a = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    return a.func(a)
