# AI-Powered Document Intelligence System

FastAPI + PostgreSQL (`pgvector`) + Redis + Celery backend for financial document ingestion, OCR/PDF parsing, Gemini AI structured extraction, deterministic math/duplicate validation, cross-verification (`pdf-to-pdf`, `pdf-to-spreadsheet`), hybrid search, RBAC, and compliance exports.

## Local Setup & Running with Docker Compose

1. Copy `.env.example` to `.env` and set your `GEMINI_API_KEY`, `JWT_SECRET_KEY`, `API_KEY`, `POSTGRES_PASSWORD`, and `REDIS_PASSWORD`:

```bash
cp .env.example .env
```

2. Build and start PostgreSQL (`pgvector`), Redis, FastAPI (`api`), and Celery workers (`worker-high-priority`, `worker-heavy-pdf`):

```bash
docker compose up -d --build
```

The `api` container automatically runs `alembic upgrade head` on startup and listens on `http://localhost:8000`.

### Frontend Console (Next.js / React)

```bash
cd ai-document-intelligence-system/frontend
cp .env.example .env.local
npm install
npm run dev
```

The Next.js web application runs at `http://localhost:3000` and proxies authentication refresh tokens via `HttpOnly` cookies (`/api/session/*`). See [frontend/README.md](frontend/README.md) for frontend build and verification scripts (`npm run typecheck`, `npm run lint`, `npm run build`).

### Local Python Environment (Development / Tests)

```bash
cd ai-document-intelligence-system
.venv/bin/alembic upgrade head
.venv/bin/uvicorn app.main:app --reload --port 8000
```

## Bootstrapping the Initial Admin Account

Self-service registration (`GET /register` and `POST /api/v1/auth/register`) creates standard `operator` accounts by design and cannot assign privileged roles. Bootstrap or promote your initial `admin` user cleanly with `app.scripts.bootstrap_admin`:

**Docker Compose:**

```bash
docker compose exec api python -m app.scripts.bootstrap_admin \
  --email admin@example.com \
  --password 'StrongAdminPassword123' \
  --full-name "Platform Administrator"
```

**Local virtual environment (or promoting an already-registered user):**

```bash
.venv/bin/python -m app.scripts.bootstrap_admin \
  --email existing.user@example.com \
  --promote
```

- Pass `--tenant-id <UUID>` when creating a tenant-scoped admin instead of a platform admin (`tenant_id=null`).
- Omit `--password` (or set `ADMIN_BOOTSTRAP_PASSWORD`) to avoid putting credentials in shell history.
- Every bootstrap creation/promotion records an immutable `security_audit_logs` entry (`bootstrap.admin_created` / `bootstrap.admin_promoted`).

## Auth, Password Reset & Token Error Codes

- **Self-Service Auth (`/api/v1/auth`):** `POST /register` (plus HTML page `GET /register`), `POST /login`, `POST /refresh` (rotation + reuse detection), `POST /logout`, `GET /me`.
- **Password Reset (`/api/v1/auth`):**
  - `POST /api/v1/auth/forgot-password` issues a time-limited (`PASSWORD_RESET_EXPIRE_MINUTES`, default 15 min), single-use SHA-256 hashed reset token with non-enumerating responses. (Optional local dev helper: set `PASSWORD_RESET_EXPOSE_DEV_TOKEN=true` when `ENVIRONMENT!=production` to include `debug_reset_token` without SMTP; blocked in production.)
  - `POST /api/v1/auth/reset-password` atomically consumes the reset token, updates the scrypt password hash, revokes all active DB + Redis sessions/refresh tokens for that user, and writes an immutable security audit entry.
- **Deterministic HTTP `401` Error Codes:**
  - `TOKEN_EXPIRED`: expired access or refresh JWT, or expired DB session family.
  - `TOKEN_REVOKED`: logged-out, rotated/reused, password-reset-revoked, Redis-blacklisted, or inactive/deleted account session.
  - `TOKEN_INVALID`: malformed JWT, bad signature, missing claims, wrong token `type`, or invalid API key.
  - `AUTHENTICATION_REQUIRED`: missing credentials when `AUTH_ENABLED=true`.
  - `INVALID_CREDENTIALS`: invalid email/password on login.

## Admin Management, Reconciliation Runs & Exports

- **Admin Endpoints (`/api/v1/admin`, `admin` only, tenant-scoped):**
  - `GET /api/v1/admin/users` and `GET /api/v1/admin/users/{user_id}`
  - `PATCH /api/v1/admin/users/{user_id}/role` (`viewer`, `operator`, `reviewer`, `admin`; prevents self-demotion and last-admin lockout; writes immutable `security_audit_logs`)
  - `PATCH /api/v1/admin/users/{user_id}/status` (activate/deactivate; blocks self-deactivation and last-admin lockout; revokes sessions on deactivation; writes immutable `security_audit_logs`)
  - `GET /api/v1/admin/audit-logs`
- **Reconciliation Runs (`/api/v1/reconciliation`, `reviewer+`):**
  - `POST /api/v1/reconciliation/run` persists run metadata in `reconciliation_runs` (`running` -> `completed` / `partial` / `failed`, requested `document_ids`, `matched_count`, `mismatch_count`, `needs_review_count`, timestamps, `error_summary`).
  - `GET /api/v1/reconciliation/runs` and `GET /api/v1/reconciliation/runs/{run_id}` inspect scoped run history and items.
- **Scoped Exports (`reviewer+`, `Content-Disposition` downloads & CSV formula-injection neutralization):**
  - `GET /api/v1/extractions/export?format=csv|json`
  - `GET /api/v1/reconciliation/export?format=csv|json`
  - `GET /api/v1/documents/{document_id}/audit-logs/export?format=json|csv|markdown`

## Verification

```bash
.venv/bin/pytest -q
.venv/bin/ruff check app tests alembic
.venv/bin/mypy app
```
