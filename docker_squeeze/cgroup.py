"""Access to a container's cgroup v2 memory files.

Files used (all documented in the kernel's admin-guide/cgroup-v2):
  memory.current   bytes currently charged to the cgroup (anon + page cache + kernel)
  memory.stat      breakdown; we read 'anon' and 'file'
  memory.peak      highest memory.current seen (kernel >= 5.19, optional)
  memory.pressure  PSI: time tasks spent stalled waiting for memory
  memory.reclaim   write N bytes -> kernel tries to reclaim N bytes from this cgroup (kernel >= 5.19)
"""

import errno
import glob
import os
import time


class CgroupError(Exception):
    pass


class Cgroup:
    def __init__(self, path):
        self.path = path

    def _read(self, name):
        with open(os.path.join(self.path, name)) as f:
            return f.read()

    def exists(self):
        return os.path.isfile(os.path.join(self.path, "memory.current"))

    def supports_reclaim(self):
        return os.path.exists(os.path.join(self.path, "memory.reclaim"))

    def supports_pressure(self):
        return os.path.exists(os.path.join(self.path, "memory.pressure"))

    def memory_current(self):
        return int(self._read("memory.current").strip())

    def memory_peak(self):
        try:
            return int(self._read("memory.peak").strip())
        except (FileNotFoundError, ValueError):
            return None

    def memory_max(self):
        v = self._read("memory.max").strip() if os.path.exists(os.path.join(self.path, "memory.max")) else "max"
        return None if v == "max" else int(v)

    def memory_stat(self):
        out = {}
        for line in self._read("memory.stat").splitlines():
            k, _, v = line.partition(" ")
            if v.strip().isdigit():
                out[k] = int(v)
        return out

    def pressure_some_total_us(self):
        """Cumulative microseconds during which at least one task was stalled on memory."""
        for line in self._read("memory.pressure").splitlines():
            if line.startswith("some "):
                for field in line.split()[1:]:
                    k, _, v = field.partition("=")
                    if k == "total":
                        return int(v)
        raise CgroupError(f"cannot parse memory.pressure in {self.path}")

    def reclaim(self, nbytes):
        """Ask the kernel to reclaim `nbytes`. Returns True if fully reclaimed,
        False if the kernel could only reclaim part of it (EAGAIN)."""
        nbytes = int(nbytes)
        if nbytes <= 0:
            return True
        try:
            with open(os.path.join(self.path, "memory.reclaim"), "w") as f:
                f.write(str(nbytes))
            return True
        except OSError as e:
            if e.errno == errno.EAGAIN:
                return False
            raise


def resolve_cgroup(container_id, pid=None, root="/sys/fs/cgroup", proc="/proc"):
    """Find the cgroup directory of a Docker container.

    Tries, in order:
      1. systemd cgroup driver:  <root>/system.slice/docker-<id>.scope
      2. cgroupfs driver:        <root>/docker/<id>
      3. /proc/<pid>/cgroup      ('0::/some/path') -- needs pid namespace access
      4. a glob for the id anywhere one/two levels deep (rootless, custom parents)
    """
    candidates = [
        os.path.join(root, "system.slice", f"docker-{container_id}.scope"),
        os.path.join(root, "docker", container_id),
    ]
    for c in candidates:
        if os.path.isfile(os.path.join(c, "memory.current")):
            return Cgroup(c)

    if pid:
        try:
            with open(os.path.join(proc, str(pid), "cgroup")) as f:
                for line in f:
                    if line.startswith("0::"):
                        rel = line.strip()[3:].lstrip("/")
                        c = os.path.join(root, rel)
                        if os.path.isfile(os.path.join(c, "memory.current")):
                            return Cgroup(c)
        except OSError:
            pass

    for pattern in (f"{root}/*/*{container_id}*", f"{root}/*/*/*{container_id}*"):
        for c in sorted(glob.glob(pattern)):
            if os.path.isfile(os.path.join(c, "memory.current")):
                return Cgroup(c)
    return None


def host_swap_status(proc="/proc", sys="/sys"):
    """Return (swap_total_bytes, zswap_enabled). Anonymous memory can only be
    reclaimed if there is somewhere to put it: swap and/or zswap."""
    total = 0
    try:
        with open(os.path.join(proc, "swaps")) as f:
            for line in f.readlines()[1:]:
                parts = line.split()
                if len(parts) >= 3:
                    total += int(parts[2]) * 1024
    except OSError:
        pass
    zswap = False
    try:
        with open(os.path.join(sys, "module/zswap/parameters/enabled")) as f:
            zswap = f.read().strip() in ("Y", "1")
    except OSError:
        pass
    return total, zswap


def now_us():
    return int(time.monotonic() * 1_000_000)
