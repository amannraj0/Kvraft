# syntax=docker/dockerfile:1.7
# ---- build: install hash-pinned dependencies into a virtualenv -------------
FROM python:3.15-slim AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
RUN python -m venv /venv
COPY requirements.lock .
RUN /venv/bin/pip install --require-hashes -r requirements.lock
COPY pyproject.toml README.md ./
COPY src ./src
RUN /venv/bin/pip install --no-deps . \
 && /venv/bin/pip uninstall -y pip    # the runtime never installs anything

# ---- runtime: minimal, non-root ---------------------------------------------
FROM python:3.15-slim
LABEL org.opencontainers.image.title="kvraft" \
      org.opencontainers.image.description="Fault-tolerant key-value store on Raft consensus" \
      org.opencontainers.image.licenses="MIT"
# apply OS security updates and drop the base image's unused pip/setuptools
RUN apt-get update \
 && apt-get upgrade -y --no-install-recommends \
 && rm -rf /var/lib/apt/lists/* \
 && python -m pip uninstall -y pip setuptools wheel
RUN groupadd --system --gid 10001 kvraft \
 && useradd --system --uid 10001 --gid kvraft --no-create-home --shell /usr/sbin/nologin kvraft \
 && mkdir -p /data && chown kvraft:kvraft /data && chmod 0700 /data
COPY --from=build /venv /venv
ENV PATH="/venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 10001:10001
VOLUME ["/data"]
EXPOSE 7000 9100
HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:9100/metrics', timeout=2); sys.exit(0)"]
ENTRYPOINT ["kvraft-server", "--json-logs"]
CMD ["--config", "/etc/kvraft/node.toml"]
