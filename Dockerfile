# Stage 1: Build the React + Vite frontend
FROM node:20-alpine AS web-builder
WORKDIR /app/apps/web
COPY apps/web/package.json apps/web/package-lock.json* ./
RUN npm ci --no-audit --no-fund
COPY apps/web/ ./
ARG VITE_API_BASE_URL=""
ENV VITE_API_BASE_URL=${VITE_API_BASE_URL}
RUN npm run build

# Stage 2: Slim Python runtime serving FastAPI + built SPA
FROM python:3.11-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    TOOL_MODE=real \
    DATA_DIR=/app/data/store \
    RAW_DATA_DIR=/app/data/raw \
    SERVE_STATIC_FRONTEND=true

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml README.md ./
COPY core/ ./core/
COPY apps/api/ ./apps/api/
COPY config/ ./config/
COPY scripts/ ./scripts/
COPY packages/ ./packages/

RUN pip install --upgrade pip && pip install .

# Pre-download embedding model weights so the first request is fast
RUN python -c "from core.ingest.embed import get_shared_embedder; get_shared_embedder()" || true

COPY --from=web-builder /app/apps/web/dist ./apps/web/dist

RUN useradd --create-home --shell /bin/bash clarion \
    && mkdir -p /app/data/store /app/data/raw \
    && chown -R clarion:clarion /app

USER clarion

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=25s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/health || exit 1

CMD ["uvicorn", "apps.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
