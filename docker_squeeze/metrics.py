"""Prometheus text endpoint (stdlib http.server)."""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def render(snapshots):
    lines = [
        "# HELP squeeze_memory_current_bytes memory.current of the container",
        "# TYPE squeeze_memory_current_bytes gauge",
    ]
    rows = list(snapshots.values())

    def lbl(s):
        return f'container="{s["name"]}",service="{s["service"]}"'

    for s in rows:
        lines.append(f"squeeze_memory_current_bytes{{{lbl(s)}}} {s['current']}")
    lines += ["# HELP squeeze_memory_start_bytes memory.current when squeezing started",
              "# TYPE squeeze_memory_start_bytes gauge"]
    for s in rows:
        lines.append(f"squeeze_memory_start_bytes{{{lbl(s)}}} {s['start'] or 0}")
    lines += ["# HELP squeeze_reclaimed_bytes_total bytes freed by proactive reclaim",
              "# TYPE squeeze_reclaimed_bytes_total counter"]
    for s in rows:
        lines.append(f"squeeze_reclaimed_bytes_total{{{lbl(s)}}} {s['reclaimed_total']}")
    lines += ["# HELP squeeze_pressure_ratio PSI memory 'some' stall ratio over last interval",
              "# TYPE squeeze_pressure_ratio gauge"]
    for s in rows:
        lines.append(f"squeeze_pressure_ratio{{{lbl(s)}}} {s['pressure']:.6f}")
    lines += ["# HELP squeeze_backoffs_total intervals where pressure hit the target and we stopped",
              "# TYPE squeeze_backoffs_total counter"]
    for s in rows:
        lines.append(f"squeeze_backoffs_total{{{lbl(s)}}} {s['backoffs']}")
    lines += ["# HELP squeeze_refaulted_bytes_total evicted memory the container needed again (workingset refaults)",
              "# TYPE squeeze_refaulted_bytes_total counter"]
    for s in rows:
        lines.append(f"squeeze_refaulted_bytes_total{{{lbl(s)}}} {s.get('refaulted_total', 0)}")
    lines += ["# HELP squeeze_refault_ratio share of recently freed memory that came back",
              "# TYPE squeeze_refault_ratio gauge"]
    for s in rows:
        lines.append(f"squeeze_refault_ratio{{{lbl(s)}}} {s.get('refault_ratio', 0.0):.4f}")
    lines += ["# HELP squeeze_hold_off_intervals intervals left before reclaiming again",
              "# TYPE squeeze_hold_off_intervals gauge"]
    for s in rows:
        lines.append(f"squeeze_hold_off_intervals{{{lbl(s)}}} {s.get('hold', 0)}")
    lines += ["# HELP squeeze_refault_backoffs_in_a_row refault backoffs since squeezing last ran clean; "
              "each one doubles the hold-off",
              "# TYPE squeeze_refault_backoffs_in_a_row gauge"]
    for s in rows:
        lines.append(f"squeeze_refault_backoffs_in_a_row{{{lbl(s)}}} {s.get('strikes', 0)}")
    return "\n".join(lines) + "\n"


def serve(squeezer, port, host="0.0.0.0"):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path not in ("/metrics", "/"):
                self.send_response(404)
                self.end_headers()
                return
            body = render(dict(squeezer.snapshots)).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer((host, port), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
