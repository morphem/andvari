# Andvari: single container, single process, state only under /data.
# Image: ghcr.io/morphem/andvari:latest, built by CI from main.
# ccusage is a static binary from the npm package, pinned to the version step 1 checked.
FROM node:22-slim AS ccusage
RUN npm install -g ccusage@20.0.51 \
 && cp /usr/local/lib/node_modules/ccusage/node_modules/@ccusage/ccusage-linux-x64/bin/ccusage /ccusage \
 && /ccusage --version

FROM python:3.12-slim
LABEL org.opencontainers.image.source="https://github.com/morphem/andvari"
LABEL org.opencontainers.image.description="Andvari: LLM usage ledger (ccusage ingest, SQLite, dashboard)"
ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    HOME=/tmp \
    ANDVARI_DB=/data/andvari.sqlite \
    ANDVARI_INGEST_KEY_FILE=/data/secrets/ingest_key \
    ANDVARI_WEB_DIR=/app/web
COPY --from=ccusage /ccusage /usr/local/bin/ccusage
WORKDIR /app
COPY pyproject.toml README.md ./
COPY andvari ./andvari
RUN pip install --no-cache-dir .
COPY web ./web

# Unraid appdata is owned by nobody:users; run as the same pair.
RUN mkdir -p /data && chown -R 99:100 /data
VOLUME ["/data"]
EXPOSE 4195
USER 99:100

HEALTHCHECK --interval=60s --timeout=10s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:4195/api/health', timeout=8).status == 200 else 1)"

CMD ["uvicorn", "andvari.server:app", "--host", "0.0.0.0", "--port", "4195", "--proxy-headers", "--forwarded-allow-ips", "*"]
