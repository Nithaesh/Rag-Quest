# Changes Log

Running log of every file created, modified, or deleted during production hardening, notification/loading/error experience implementation, and bug fixes.

## Backup
- Created sibling backup at `d:\Nithaesh\MNNIT\Cyberquest\RagQuest_backup_20261207_105204` (excluding `node_modules`, `.venv`, `.llm_cache`, `dist`, `build`, `__pycache__`, `.pytest_cache`, `.ruff_cache`).

## Step 0 Bug Findings & Fixes
1. **StrictMode double requests & unmount run cancellation (`apps/web/src/investigation/InvestigationScreen.tsx`, `apps/api/routes/investigate.py`)**:
   - Fixed `InvestigationScreen` starting duplicate investigations/chats under React `StrictMode` and aborting SSE streams when navigating away.
   - Decoupled investigation execution on the backend into a background `asyncio.Task` with an ordered event buffer, `Last-Event-ID` replay, and 15s `: heartbeat` comments so client disconnects or route changes never kill an active run.
2. **Sources auto-sync no-op (`apps/web/src/shared/store.ts`, `apps/web/src/sources/SourcesScreen.tsx`)**:
   - `SourcesScreen` polled `loadSources()` every 5s, but `loadSources()` exited early once `sourcesLoaded` was true. Added `loadSources(force = false)` and passed `true` in `SourcesScreen`.
3. **In-memory-only run state lost on restart (`apps/api/services/run_store.py`, `apps/web/src/shared/notificationsStore.ts`)**:
   - Added SQLite-backed `PersistentRunStore` (200-run retention, marks interrupted runs failed on startup) and persisted Zustand store (`clarion_notifications_v1`, version 1 with migration).
4. **Unbounded/unvalidated file uploads & error leakage (`apps/api/services/security.py`, `apps/api/routes/investigate.py`, `apps/api/routes/chat.py`, `apps/api/main.py`)**:
   - Added filename sanitization, extension allow-list, size limit (`MAX_UPLOAD_MB`), per-IP sliding-window rate limiter, `X-Request-ID` + security headers, structured JSON logging, and consistent `{code, message, request_id, detail}` error handlers.
5. **Missing error boundary, 404, offline banner, boot splash, and route skeletons (`apps/web/src/App.tsx`, `apps/web/src/shared/*`)**:
   - Added `ErrorBoundary` (app + per-route), `NotFoundScreen` (`*`), `OfflineBanner`, `BootSplash`, and `React.lazy` + `Suspense` skeletons.
6. **Light-theme button contrast (`apps/web/src/shared/tokens.css`)**:
   - Adjusted light-mode `--sage-mint` to `#437652` with `#FFFFFF` `--sage-mint-ink` for WCAG AA contrast, and consolidated `--error`, `--warning`, `--success`, `--focus-ring`, `--shadow-card`, and `--shadow-overlay` tokens.

## Files Created
- `CHANGES.md` — Running log of all changes and Step 0 bug findings.
- `apps/api/services/run_store.py` — SQLite-backed persistent store for runs (200-run retention) and feedback.
- `apps/api/services/security.py` — `RequestContextMiddleware` (`X-Request-ID` + CSP/security headers), `JsonLogFormatter`, `SlidingWindowRateLimiter`, and `sanitize_upload_filename`.
- `apps/web/src/shared/notificationsStore.ts` — Persisted Zustand store (`clarion_notifications_v1`) for tracked runs, notifications (cap 100, deduped), toast queue (max 3 visible), and alert settings.
- `apps/web/src/shared/runService.ts` — Global non-component SSE/polling service with backoff, page-reload resume, tab title/favicon badge, Web Notification API, and soft chime.
- `apps/web/src/shared/NotificationBell.tsx` — Header bell icon with unread count, accessible popover panel, day grouping, All/Unread filter, and alert settings.
- `apps/web/src/shared/ToastStack.tsx` — Themed toast stack with hover/focus pause and auto-dismiss.
- `apps/web/src/shared/BootSplash.tsx` — Branded boot splash checking `/api/health/readiness` with 3s warm-up message and retry/continue fallback.
- `apps/web/src/shared/RouteSkeletons.tsx` — Layout-matching `Suspense` skeletons for Ask, Investigation, Report, and Sources.
- `apps/web/src/shared/ErrorBoundary.tsx` — App/route React ErrorBoundary with sanitized diagnostic copy and retry/home actions.
- `apps/web/src/shared/NotFoundScreen.tsx` — Themed 404 page.
- `apps/web/src/shared/OfflineBanner.tsx` — `navigator.onLine` + backend reachability banner with retry and auto-recover.
- `apps/web/src/shared/HistoryCommandModal.tsx` — `Ctrl/Cmd+K` run history search, rename, delete, and quick navigation modal.
- `apps/web/src/investigation/InvestigationProgress.tsx` — Real-stage investigation progress view with elapsed timer, live evidence chips, alert opt-in, and Cancel action.
- `apps/web/src/investigation/RunErrorCard.tsx` — Themed run-level error/cancellation cards with Retry, Edit question, and View partial result.
- `apps/web/public/favicon.svg` — Clarion SVG favicon.
- `apps/web/public/manifest.webmanifest` — PWA web app manifest.
- `apps/web/public/robots.txt` — Search crawler directives.
- `apps/web/src/shared/notificationsStore.test.ts` — Vitest unit tests for store, dedupe, 100-cap, toast queue, and migration.
- `apps/web/src/shared/api.test.ts` — Vitest unit tests for typed `ApiError` and HTTP status mapping.
- `apps/web/src/shared/runService.test.ts` — Vitest unit tests for `startTrackedRun` and `cancelTrackedRun`.
- `tests/test_api_production.py` — FastAPI tests for security headers, `X-Request-ID`, 404/422 error shape, upload validation, runs list, and feedback.
- `.env.example` — Documented environment variables template (no secrets).
- `.dockerignore` — Docker build context exclusions.
- `Dockerfile` — Multi-stage Node 20 + Python 3.11-slim non-root container with pre-downloaded embedding weights and healthcheck.
- `docker-compose.yml` — Production compose configuration with persistent store volume and read-only raw data mount.
- `DEPLOY.md` — Local, Docker, VM, PaaS, HTTPS reverse-proxy, backup, and troubleshooting guide.

## Files Modified
- `apps/api/dependencies.py` — Added production env settings (`data_dir`, `raw_data_dir`, `max_concurrent_runs`, `rate_limit_per_minute`, `max_upload_mb`, `log_level`, `serve_static_frontend`) and store/limiter providers.
- `apps/api/main.py` — Wired JSON logging, `PersistentRunStore`, concurrency semaphore, rate limiter, `RequestContextMiddleware`, consistent JSON error handlers, graceful task cancellation, and static SPA serving.
- `apps/api/routes/chat.py` — Added rate limiting, chat run persistence, and sanitized error messages.
- `apps/api/routes/investigate.py` — Decoupled background investigation runner with event replay + 15s heartbeats, added `/status`, `/cancel`, `/api/runs`, `DELETE /api/runs/{run_id}`, `/api/feedback`, and hardened `/api/sources/upload`.
- `apps/api/services/streaming.py` — Added optional SSE `event_id` support to `format_sse_event`.
- `apps/web/index.html` — Added favicon, meta description, `theme-color`, Open Graph tags, `viewport-fit=cover`, and web manifest link.
- `apps/web/src/shared/tokens.css` — Consolidated semantic tokens, `:focus-visible`, `.skip-link`, `.skeleton-block`, mobile safe-area inset, and light-mode AA contrast fix.
- `apps/web/src/shared/api.ts` — Added `apiFetch`, `ApiError`, `X-Request-ID`, `Idempotency-Key`, GET retry/backoff, status/cancel/runs/feedback/readiness clients, and `globalThis` timer safety.
- `apps/web/src/shared/store.ts` — Added `force` parameter to `loadSources`.
- `apps/web/src/shared/Header.tsx` — Added `NotificationBell` and `History` (`⌘K`) trigger.
- `apps/web/src/chat/AskScreen.tsx` — Prevented double submits and wired `startTrackedRun` for tracked investigations.
- `apps/web/src/investigation/InvestigationScreen.tsx` — Connected to `runService` and `notificationsStore`, added `InvestigationProgress`, `RunErrorCard`, `Limited mode` badge, copy answer, and feedback buttons.
- `apps/web/src/sources/SourcesScreen.tsx` — Passed `force=true` to `loadSources` for live auto-sync.
- `apps/web/src/evidence/EvidenceDrawer.tsx` — Displayed UTC timestamp with local time tooltip.
- `apps/web/src/App.tsx` — Added `BootSplash`, `ErrorBoundary`, `OfflineBanner`, `React.lazy` + `Suspense` skeletons, `ToastStack`, `HistoryCommandModal`, skip-link, and `*` 404 route.
