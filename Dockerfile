# syntax=docker/dockerfile:1
FROM node:22-bookworm-slim AS ui
WORKDIR /build/console
COPY console/package.json console/package-lock.json ./
RUN npm ci --include=dev --ignore-scripts --no-fund --no-audit
COPY console/ ./
RUN npm run build:hive

WORKDIR /build/web
COPY web/package.json web/package-lock.json ./
RUN npm ci --include=dev --ignore-scripts --no-fund --no-audit
COPY web/ ./
RUN npm run build

FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HIVE_CONSOLE_DIR=/app/console/dist-hive \
    HIVE_WEB_DIR=/app/web/dist \
    HIVE_DATA_DIR=/data
WORKDIR /app
COPY pyproject.toml README.md LICENSE NOTICE THIRD_PARTY.md ./
COPY hive/ ./hive/
RUN pip install --no-cache-dir . \
    && groupadd --gid 10001 hive \
    && useradd --uid 10001 --gid hive --create-home hive \
    && mkdir -p /data \
    && chown hive:hive /data
COPY --from=ui /build/console/dist-hive/ ./console/dist-hive/
COPY --from=ui /build/web/dist/ ./web/dist/
COPY integrations/ ./integrations/
COPY licenses/ ./licenses/
COPY console/public/licenses/ ./console/public/licenses/
USER hive:hive
VOLUME ["/data"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3)"]
CMD ["hive", "serve", "--host", "0.0.0.0", "--port", "8000", "--data-dir", "/data"]
