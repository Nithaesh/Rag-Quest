# Deploying Clarion

## Minimum Hardware
- **CPU:** 2 vCPU recommended (4 vCPU for faster local embeddings & ingestion)
- **RAM:** 2 GB minimum (4 GB recommended when running local embeddings + DuckDB + Qdrant)
- **Disk:** 2 GB for container image + embedding weights, plus dataset & index storage

---

## 1. Local Development Run

```powershell
Copy-Item .env.example .env
# Edit .env and set GEMINI_API_KEY and/or GROQ_API_KEY
.\.venv\Scripts\python.exe scripts\ingest_all.py
.\.venv\Scripts\uvicorn.exe apps.api.main:app --host 127.0.0.1 --port 8000
```

In a second terminal:
```powershell
cd apps/web
npm install
npm run dev
```

---

## 2. Docker / Docker Compose

```bash
cp .env.example .env
# Set API keys and API_CORS_ORIGINS in .env
docker compose up --build -d
```

Note: `docker-compose.yml` mounts `./data/raw:/app/data/raw:ro` (read-only) for source data. If you want to upload files through the UI (`POST /api/sources/upload`), remove `:ro` from that volume mount.

---

## 3. Environment Variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `TOOL_MODE` | `real` | `real` for indexed stores; `mock` for fixture mode |
| `DATA_DIR` | `data/store` | Persistent SQLite run store, FTS5, Qdrant, DuckDB |
| `RAW_DATA_DIR` | `data/raw` | Source files directory |
| `API_CORS_ORIGINS` | `http://localhost:5173,...` | Comma-separated allowed browser origins |
| `MAX_CONCURRENT_RUNS` | `3` | Max concurrent investigations |
| `RATE_LIMIT_PER_MINUTE` | `30` | Per-IP sliding-window limit on chat/investigate/upload |
| `MAX_UPLOAD_MB` | `25` | Max upload file size in MB |
| `LOG_LEVEL` | `INFO` | Structured JSON log level |
| `GEMINI_API_KEY` / `GROQ_API_KEY` | — | LLM provider keys (never exposed to frontend) |

---

## 4. HTTPS Reverse Proxy (SSE-Safe)

### Caddy
```caddyfile
clarion.example.com {
    reverse_proxy 127.0.0.1:8000
}
```

### Nginx
```nginx
server {
    listen 443 ssl http2;
    server_name clarion.example.com;

    client_max_body_size 25M;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;

        # Required for SSE streaming
        proxy_buffering off;
        proxy_cache off;
        proxy_read_timeout 300s;
    }
}
```

---

## 5. Hosting on a VM or PaaS (Render / Railway / Fly.io)
- **Single VM:** Install Docker + Compose, place `.env` and `data/raw/`, run `docker compose up -d`, and put Caddy or Nginx in front for TLS.
- **PaaS:** Point the service at the root `Dockerfile`, attach a persistent volume at `/app/data/store`, set `GEMINI_API_KEY` / `GROQ_API_KEY` / `API_CORS_ORIGINS` as platform secrets, and set healthcheck path to `/health`.

---

## 6. Backing Up `data/store`
```bash
docker compose exec clarion tar -czf /tmp/clarion-store-backup.tar.gz -C /app/data store
docker cp clarion-clarion-1:/tmp/clarion-store-backup.tar.gz ./clarion-store-backup.tar.gz
```

---

## 7. Troubleshooting
- **503 / Readiness fails:** Check `GET /api/health/readiness` and ensure `data/raw` has been ingested (`scripts/ingest_all.py`) and at least one LLM key is valid.
- **SSE disconnects behind proxy:** Ensure `proxy_buffering off;` and `proxy_read_timeout 300s;` are set. Clarion emits `: heartbeat` comments every 15s and supports `Last-Event-ID` reconnect + polling fallback.
- **429 Rate Limited:** Increase `RATE_LIMIT_PER_MINUTE` in `.env` if behind a shared NAT.
