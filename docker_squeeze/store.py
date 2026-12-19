"""SQLite store for memory samples (used by the advisor)."""

import os
import sqlite3
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
    ts        REAL    NOT NULL,
    service   TEXT    NOT NULL,   -- compose 'project/service' or container name
    project   TEXT,
    compose_service TEXT,
    container TEXT    NOT NULL,
    current   INTEGER NOT NULL,   -- memory.current after squeezing ~= working set
    anon      INTEGER,
    file      INTEGER,
    peak      INTEGER,
    pressure  REAL,               -- PSI 'some' ratio over the last interval (0..1)
    squeezed  INTEGER NOT NULL    -- 1 once the controller has converged to the working set
);
CREATE INDEX IF NOT EXISTS samples_service_ts ON samples(service, ts);
"""


class Store:
    def __init__(self, path):
        d = os.path.dirname(os.path.abspath(path))
        os.makedirs(d, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.executescript(SCHEMA)

    def close(self):
        self.db.close()

    def add(self, info, current, anon, file, peak, pressure, squeezed, ts=None):
        self.db.execute(
            "INSERT INTO samples VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                ts if ts is not None else time.time(),
                info.service_key,
                info.compose_project,
                info.compose_service,
                info.name,
                int(current),
                anon,
                file,
                peak,
                pressure,
                1 if squeezed else 0,
            ),
        )
        self.db.commit()

    def prune(self, keep_seconds, now=None):
        now = now if now is not None else time.time()
        self.db.execute("DELETE FROM samples WHERE ts < ?", (now - keep_seconds,))
        self.db.commit()

    def services(self, since):
        rows = self.db.execute(
            "SELECT service, project, compose_service, MIN(ts), MAX(ts), COUNT(*), MAX(squeezed) "
            "FROM samples WHERE ts >= ? GROUP BY service ORDER BY service",
            (since,),
        )
        return rows.fetchall()

    def series(self, service, since, converged_only=False):
        q = "SELECT current, anon, peak, ts FROM samples WHERE service = ? AND ts >= ?"
        if converged_only:
            q += " AND squeezed = 1"
        return self.db.execute(q + " ORDER BY ts", (service, since)).fetchall()
