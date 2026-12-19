# Pinned by digest; Dependabot (.github/dependabot.yml) proposes updates.
FROM python:3.12-alpine@sha256:3ed2b2d6f92e4b4fce1ae0ea0e6759f05799626387ec288962e947565ab7d3dc
WORKDIR /app
COPY pyproject.toml README.md ./
COPY docker_squeeze ./docker_squeeze
RUN pip install --no-cache-dir . && mkdir -p /var/lib/docker-squeeze
VOLUME /var/lib/docker-squeeze
ENTRYPOINT ["docker-squeeze"]
CMD ["run", "--metrics-port", "9411"]
