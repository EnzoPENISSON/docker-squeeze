"""Minimal Docker Engine API client over the unix socket (stdlib only)."""

import http.client
import json
import socket
import urllib.parse


class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, socket_path, timeout=10):
        super().__init__("localhost", timeout=timeout)
        self.socket_path = socket_path

    def connect(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect(self.socket_path)
        self.sock = s


class DockerError(Exception):
    pass


class DockerClient:
    def __init__(self, socket_path="/var/run/docker.sock"):
        self.socket_path = socket_path

    def _get(self, path):
        conn = _UnixHTTPConnection(self.socket_path)
        try:
            conn.request("GET", path)
            resp = conn.getresponse()
            body = resp.read()
            if resp.status >= 400:
                raise DockerError(f"GET {path}: {resp.status} {body[:200]!r}")
            return json.loads(body)
        finally:
            conn.close()

    def list_running(self, label=None):
        filters = {"status": ["running"]}
        if label:
            filters["label"] = [label]
        q = urllib.parse.urlencode({"filters": json.dumps(filters)})
        return self._get(f"/containers/json?{q}")

    def inspect(self, container_id):
        return self._get(f"/containers/{container_id}/json")


class ContainerInfo:
    """What the controller needs to know about one container."""

    def __init__(self, cid, name, pid, labels):
        self.id = cid
        self.name = name.lstrip("/")
        self.pid = pid
        self.labels = labels or {}

    @property
    def service_key(self):
        """Stable identity across restarts: compose project/service if available, else name."""
        proj = self.labels.get("com.docker.compose.project")
        svc = self.labels.get("com.docker.compose.service")
        if proj and svc:
            return f"{proj}/{svc}"
        return self.name

    @property
    def compose_service(self):
        return self.labels.get("com.docker.compose.service")

    @property
    def compose_project(self):
        return self.labels.get("com.docker.compose.project")

    @classmethod
    def from_inspect(cls, data):
        return cls(
            cid=data["Id"],
            name=data.get("Name", data["Id"][:12]),
            pid=(data.get("State") or {}).get("Pid"),
            labels=(data.get("Config") or {}).get("Labels") or {},
        )
