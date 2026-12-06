# syntax=docker/dockerfile:1.7
# Build context: repository root  (docker build -f dashboard/Dockerfile .)

# ---- 1. frontend: compile, then fail if anything private is in the bundle ----
FROM node:22-alpine AS web
WORKDIR /web
COPY dashboard/package.json dashboard/package-lock.json ./
RUN npm ci --ignore-scripts
COPY dashboard/ ./
RUN npx tsc -b && npx vite build --outDir /web/dist && node scripts/check-bundle.mjs /web/dist

# ---- 2. python deps (hash-pinned) ---------------------------------------------
FROM python:3.13-slim AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /venv
COPY server/requirements-dashboard.lock /tmp/
RUN /venv/bin/pip install --require-hashes -r /tmp/requirements-dashboard.lock
COPY server/pyproject.toml server/README.md /app/
COPY server/src /app/src
COPY --from=web /web/dist /app/src/kvraft/dashboard/static
RUN /venv/bin/pip install --no-deps /app

# ---- 3. runtime: non-root, nothing but the venv ---------------------------------
FROM python:3.13-slim
RUN groupadd --system --gid 10001 kvraft \
 && useradd --system --uid 10001 --gid kvraft --no-create-home --shell /usr/sbin/nologin kvraft
COPY --from=build /venv /venv
ENV PATH="/venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    KVRAFT_DASHBOARD_LISTEN=0.0.0.0:8080
USER 10001:10001
EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=3s CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=2)"]
ENTRYPOINT ["kvraft-dashboard"]
