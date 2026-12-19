# Security policy

## Reporting a vulnerability

Please **don't open a public issue** for a security problem.

Report it privately through GitHub: [**Report a vulnerability**](https://github.com/enzopenisson/docker-squeeze/security/advisories/new) (Security tab → Advisories). Include what you found, how to reproduce it, and the version (`docker-squeeze --version` or the image tag).

You should get an answer within 7 days. Fixes are released as a new version and image tag, with a GitHub security advisory.

## Supported versions

Only the latest release receives security fixes.

## What docker-squeeze can access, by design

docker-squeeze manages other containers' memory, so it needs powerful access. Know this before deploying it:

| Access | Why | Risk if the docker-squeeze container were compromised |
|---|---|---|
| `privileged: true`, `cgroup: host`, `pid: host` | write `memory.reclaim` in other containers' cgroups, find them through `/proc` | full control of the host |
| `/var/run/docker.sock` | list and inspect containers | full control of Docker (mounting the socket `:ro` does **not** restrict the API) |
| `/sys/fs/cgroup` read-write | the reclaim writes themselves | can change any cgroup's settings |

What limits the risk:

- **It never listens on the network** except the optional metrics port (`--metrics-port`), which only serves read-only numbers. The provided compose file publishes it on `127.0.0.1` only. With the systemd install it listens on all interfaces: leave `--metrics-port` out, or firewall it, if the host is reachable from untrusted networks.
- **It only makes two read-only Docker API calls**: `GET /containers/json` (list) and `GET /containers/<id>/json` (inspect). It talks to a unix socket (`--socket`), so a filtering proxy in front of Docker would have to expose a unix socket too.
- **It never sets memory limits**: it only asks the kernel to free memory, which can slow an app down but can't kill it.
- **Stdlib-only Python, no third-party packages**, and a small codebase you can read in an afternoon.

## Supply chain

- The image is built by GitHub Actions from this repository only, with [build provenance and an SBOM](https://github.com/enzopenisson/docker-squeeze/pkgs/container/docker-squeeze) attached.
- GitHub Actions are pinned to commit SHAs and the base image to a digest; Dependabot proposes updates.
- Pin a version tag (`:0.2.0`) rather than `:latest` in production.
