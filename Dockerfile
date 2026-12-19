FROM python:3.12-alpine
WORKDIR /app
COPY pyproject.toml README.md ./
COPY docker_squeeze ./docker_squeeze
RUN pip install --no-cache-dir . && mkdir -p /var/lib/docker-squeeze
VOLUME /var/lib/docker-squeeze
ENTRYPOINT ["docker-squeeze"]
CMD ["run", "--metrics-port", "9411"]
