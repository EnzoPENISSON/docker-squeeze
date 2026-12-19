"""Small helpers: human-readable sizes and percentiles."""

import math
import re

_UNITS = {"": 1, "b": 1, "k": 1024, "m": 1024**2, "g": 1024**3, "t": 1024**4}


def parse_size(value):
    """Parse '512M', '1.5g', '1048576' into bytes. Returns int."""
    if isinstance(value, (int, float)):
        return int(value)
    m = re.fullmatch(r"\s*([0-9]*\.?[0-9]+)\s*([kmgt]?)i?b?\s*", str(value).lower())
    if not m:
        raise ValueError(f"invalid size: {value!r}")
    return int(float(m.group(1)) * _UNITS[m.group(2)])


def fmt_size(n):
    """Format bytes as a short human string: 1.2G, 340M, 12K."""
    n = float(n)
    for unit in ("B", "K", "M", "G", "T"):
        if abs(n) < 1024 or unit == "T":
            if unit == "B":
                return f"{int(n)}B"
            return f"{n:.1f}{unit}" if n < 10 else f"{n:.0f}{unit}"
        n /= 1024
    return f"{n:.0f}T"


def compose_size(n, step=16 * 1024**2):
    """Round bytes UP to a multiple of `step` and format for docker-compose (e.g. '384m')."""
    n = max(step, int(math.ceil(n / step) * step))
    if n % 1024**3 == 0:
        return f"{n // 1024**3}g"
    return f"{n // 1024**2}m"


def percentile(values, p):
    """Linear-interpolated percentile, p in [0, 100]."""
    if not values:
        raise ValueError("no values")
    s = sorted(values)
    if len(s) == 1:
        return s[0]
    k = (len(s) - 1) * p / 100.0
    lo, hi = math.floor(k), math.ceil(k)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)
