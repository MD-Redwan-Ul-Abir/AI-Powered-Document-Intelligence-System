# AI-Powered Document Intelligence System

A full-stack financial document processing, verification, and audit workspace built with **FastAPI**, **Celery**, **Redis**, **PostgreSQL (`pgvector`)**, **PyMuPDF + OpenCV + Tesseract OCR**, **Gemini / OpenAI structured extraction**, and **Next.js 15 / React 19**.

---

## Table of Contents

- [Project Overview & Problem Solved](#project-overview--problem-solved)
- [System Architecture & Diagrams](#system-architecture--diagrams)
- [Repository Structure](#repository-structure)
- [Technology Stack & Engineering Trade-Offs](#technology-stack--engineering-trade-offs)
- [API Endpoints & RBAC Summary](#api-endpoints--rbac-summary)
- [Setup & Running Locally](#setup--running-locally)
- [Bootstrapping the Initial Admin Account](#bootstrapping-the-initial-admin-account)
- [Security, Reliability & Scalability](#security-reliability--scalability)
- [Verification, Evaluation & Test Results](#verification-evaluation--test-results)
- [Project Documentation Deliverables](#project-documentation-deliverables)

---

## Project Overview & Problem Solved

Finance and operations teams receive vendor invoices, scanned receipts, and accounting ledgers across incompatible formats (multi-page digital PDFs, skewed/noisy scans, multi-sheet `.xlsx`/`.xls` workbooks, and delimiter-varying `.csv` exports). Manual entry is slow, spreadsheet macros and OCR noise introduce subtle arithmetic errors, and traditional keyword search misses semantic matches across line items and supplier records.

This system automates the end-to-end document intelligence workflow while preserving human-in-the-loop financial controls:

1. **Multi-Format Ingestion & Hardening (`document_pipeline/`)**: Streams files in bounded 1 MB chunks, detects true format via magic bytes (rejecting spoofed/corrupted headers and XLSX zip bombs), computes SHA-256 hashes for tenant/owner-scoped deduplication, streams PDFs one page at a time (`PDFProcessor`), deskews/denoises tilted scans before Tesseract OCR (`ImageOCRProcessor`), and normalizes aliased multi-sheet Excel/CSV ledgers (`SpreadsheetParser`).
2. **Zero-Hallucination AI Extraction (`ai_engine/`)**: Sends bounded 12,000-char text segments at `temperature = 0.0` to Gemini (`gemini-4-hydrogen` primary with automatic retry + `gemini-3.5-flash-lite` fallback; OpenAI fallback client also supported) constrained by strict nullable Pydantic schemas (`ExtractedInvoice`). Missing/unreadable fields remain `null`, comma-decimal OCR values are normalized to `Decimal`, and low-confidence fields are added to `uncertain_fields`.
3. **Deterministic Validation & Optimistic Review (`ai_engine/validator.py`, `app/services/review_service.py`)**: Checks required fields, negative-value/date bounds (permitting credit notes and labeled discount/rebate/credit adjustment lines), line-item math (`quantity * unit_price == amount`, sum == `subtotal`), header math (`subtotal + tax == total` within `Decimal("0.02")`), OCR confidence threshold (`75.0`), and duplicate `(supplier_name, invoice_number)` / file hash collisions. Reviewers fix records with `expected_version` optimistic locking (`409 VERSION_CONFLICT` on stale writes) and immutable audit trails.
4. **Cross-Verification & Run History (`ai_engine/cross_verifier.py`)**: Executes bidirectional **PDF-to-PDF** and **PDF-to-Spreadsheet** reconciliation persisted by `run_id` (`reconciliation_runs` & `reconciliation_records`), flagging `matched`, `amount_mismatch`, `date_mismatch`, `missing_counterpart`, and `pdf_pdf_conflict` with sheet/row provenance (`Sheet!row:N`).
5. **Hybrid Search & Compliance Exports (`app/services/search_service.py`, `app/services/export_service.py`)**: Combines PostgreSQL full-text (`tsvector` + GIN) and `pgvector` cosine similarity (HNSW `vector(768)` embeddings with offline deterministic hash fallback) plus Redis read-through caching, alongside CSV formula-injection-safe, JSON, and Markdown audit report downloads.
6. **DocIntel Financial Web Console (`frontend/`)**: Next.js 15 App Router workspace with `HttpOnly` refresh-cookie session proxying (`/api/session/*`), automatic token refresh/expiry recovery, drag-and-drop multi-file upload, background job monitoring, side-by-side extraction inspection/editing, reconciliation run inspection, hybrid search, and RBAC user admin.

---

## System Architecture & Diagrams

- **System Architecture Diagram:** [docs/architecture_diagram.mmd](docs/architecture_diagram.mmd)
- **Database Entity-Relationship Diagram:** [docs/database_schema.mmd](docs/database_schema.mmd)
- **Extended Architecture & API Guide (PDF):** [docs/API_Architecture_and_Requirements_Guide.pdf](docs/API_Architecture_and_Requirements_Guide.pdf)

```text
Browser (Next.js UI :3000) ──► Next.js BFF (/api/session/*, HttpOnly refresh cookie)
         │
         ▼ Bearer JWT / X-API-Key
FastAPI v1 API (:8000) ──► Redis Rate Limiter & Cache ──► PostgreSQL 16 + pgvector
         │
         ├──► queue: high_priority (Celery concurrency=4) ──► PipelineRunner
         └──► queue: heavy_pdf     (Celery concurrency=2, PDF >= 5 MB)
                                       │
                                       ▼
                        document_pipeline ──► ai_engine ──► Audit & Recon Tables
```

---

## Repository Structure

```text
ai-document-intelligence-system/
├── app/                              # FastAPI application, services, repositories, Celery workers
│   ├── api/v1/                       # Thin REST handlers (auth, admin, documents, extractions, jobs, reconciliation, search, health)
│   ├── core/                         # Pydantic Settings, structured JSON logger/redaction, Redis client & Lua locks, JWT/RBAC/rate limiter
│   ├── db/                           # Async SQLAlchemy 2.0 session, base types (pgvector/TSVector/JSON), ORM models
│   ├── repositories/                 # Scoped data access (documents, jobs, extractions, reconciliation, audit logs, users)
│   ├── schemas/                      # Strict request/response Pydantic DTOs
│   ├── scripts/bootstrap_admin.py    # CLI to create or promote initial platform/tenant admins
│   ├── services/                     # Ingestion, PipelineRunner, LLM/Embedding clients, Search, Review, Export, Auth, Admin, Storage
│   ├── templates/register.html       # Server-served self-service registration page (GET /register)
│   └── workers/                      # Celery app, queue routing, idempotent tasks
├── document_pipeline/                # Format detection & zip-bomb guard, streaming PDFProcessor, OpenCV+Tesseract OCR, XLSX/XLS/CSV parser
├── ai_engine/                        # Prompt templates, retry/fallback InvoiceExtractor, Decimal schemas, InvoiceValidator, CrossVerifier
├── alembic/                          # Migrations 0001 (schema + HNSW/GIN) through 0006 (reset tokens, security audit, recon runs)
├── frontend/                         # Next.js 15 / React 19 / Tailwind CSS v4 / TanStack Query web application
│   └── src/                          # UI primitives, BrandLogo, ToastProvider, AuthProvider, BFF routes, feature modules
├── backend/                          # Backend container Dockerfile and pip requirements.txt
├── connectors/                       # Placeholder connector package stubs (actual runtime connectors live in app/services/ & app/db/)
├── evaluation/                       # Placeholder evaluation stubs (run_evaluation.py, generate_test_data.py, ground_truth.json)
├── database/init.sql                 # PostgreSQL container init enabling `vector` and `pg_trgm` extensions
├── docs/                             # Mermaid diagrams & architecture PDF
├── manual_test_files/                # Representative PDF, tilted noisy PNG, multi-sheet XLSX, semicolon CSV, and corrupted PDF fixtures
├── scripts/verify_live_backend.py    # Automated local ASGI or live HTTP E2E verification runner
├── tests/                            # 14 pytest modules + Ready-Steady-Stress load runner (68 tests)
├── docker-compose.yml                # PostgreSQL pgvector, Redis, FastAPI API, high_priority worker, heavy_pdf worker
├── postman_collection.json           # End-to-end API collection aligned with FastAPI v1 routes
├── CODING_STANDARDS.md               # Engineering, typing, SOLID, and Decimal financial standards
├── pyproject.toml                    # Ruff, strict Mypy, and Pytest configuration
├── EVALUATION_REPORT.md              # Real measured extraction, streaming, API E2E, and load metrics + honest gaps
└── AI_DISCLOSURE.md                  # AI-assisted engineering log, verification workflow, and manual safeguards
```

> [!NOTE]
> The top-level `connectors/` and `evaluation/` directories currently contain docstring/empty stubs; active runtime database, Redis, storage, LLM, and embedding integrations live in `app/db/`, `app/core/redis.py`, and `app/services/`, while end-to-end verification and load benchmarks are implemented in `run_manual_check.py`, `scripts/verify_live_backend.py`, and `tests/load/stress_runner.py`.

---

## Technology Stack & Engineering Trade-Offs

| Area | Choice in This Repo | Alternative Considered | Why Chosen / Trade-Off |
| --- | --- | --- | --- |
| **Financial Arithmetic** | `decimal.Decimal` (`NormalizedDecimal` + SQL `Numeric(18, 4)`) | IEEE-754 `float` | Avoids binary floating-point rounding drift (`0.1 + 0.2 != 0.3`) in tax/subtotal/line-item verification within `±0.02`. |
| **Extraction vs. Validation Split** | Gemini `temperature=0.0` + nullable Pydantic schema, followed by deterministic `InvoiceValidator` | Asking LLM to fix/compute totals | LLMs never invent missing numbers or hide math errors; broken totals (`500 + 50 != 580`) are preserved and flagged for human review. |
| **Large PDF Parsing** | PyMuPDF (`pymupdf`) page generator + `TOOLS.store_shrink(100)` | Loading whole PDF or rendering all pages upfront | Keeps Python memory flat on ~1,000-page PDFs by extracting native text first (`>= 40` chars) and only rasterizing image pages at `200` DPI before freeing pixmaps immediately. |
| **OCR Preprocessing** | OpenCV grayscale + bicubic upscale + `fastNlMeansDenoising` + Gaussian adaptive threshold + `minAreaRect` deskew + Tesseract | Raw Tesseract or cloud OCR API only | Improves legibility on uneven lighting and tilted scans offline with per-word mean confidence scoring, though severely degraded low-DPI scans still route to manual review (`< 75.0`). |
| **Hybrid Search Store** | PostgreSQL `tsvector` GIN + `pg_trgm` GIN + `pgvector` HNSW (`768` dims) | Dedicated external vector DB (Qdrant/Pinecone) + Elasticsearch | Single ACID transaction updates document metadata, keyword vectors, and dense embeddings together with strict tenant/owner `WHERE` filtering and zero cross-service sync lag. |
| **Async Workers & Locking** | Celery dual queues (`high_priority`, `heavy_pdf`) + Redis Lua/WATCH locks with auto-renewal | Single shared queue or FastAPI `BackgroundTasks` | Isolates slow heavy PDFs (`>= 5 MB`, `concurrency=2`, `prefetch=1`) from fast invoices/spreadsheets (`concurrency=4`), surviving worker restarts with `task_acks_late=True` and duplicate-delivery locking. |
| **Frontend Token Security** | Next.js BFF (`/api/session/*`) holding refresh JWT in `HttpOnly` cookie + memory-only access JWT | Storing refresh tokens in `localStorage` | Prevents XSS scripts from exfiltrating long-lived refresh tokens while still letting client fetches carry short-lived Bearer access tokens cleanly. |

---

## API Endpoints & RBAC Summary

All routes are mounted under `API_V1_PREFIX=/api/v1` (except `GET /register` HTML convenience route). Hierarchical roles are ordered `viewer (10) < operator (20) < reviewer (30) < admin (40)`. Data visibility is enforced by `AccessScope`: viewers/operators see only their own records; reviewers see their own plus managed subordinates within their tenant; admins see their tenant (or global scope when `tenant_id` is `null`).

- **Auth (`/api/v1/auth`):** `GET /register` (HTML), `POST /register`, `POST /login`, `POST /refresh` (rotation + reuse detection), `POST /logout`, `POST /forgot-password` (non-enumerating timed reset token), `POST /reset-password` (single-use atomic reset + full session revocation), `GET /me`.
  - Deterministic `401` error codes: `TOKEN_EXPIRED`, `TOKEN_REVOKED`, `TOKEN_INVALID`, `AUTHENTICATION_REQUIRED`, `INVALID_CREDENTIALS`.
- **Documents & Jobs (`/api/v1/documents`, `/api/v1/jobs`):** `POST /documents/upload` (`operator+`, `Idempotency-Key` supported, batch max `20`), `GET /documents` (`viewer+`, Redis cached), `GET /documents/{id}` (`viewer+`, Redis cached), `GET /documents/{id}/status` (`viewer+`), `POST /documents/{id}/reprocess` (`reviewer+`), `DELETE /documents/{id}` (`admin`, soft delete preserving immutable `audit_logs`), `GET /jobs`, `GET /jobs/{id}`, `POST /jobs/{id}/reprocess`.
- **Extractions, Corrections & Audit Exports:** `GET /extractions`, `GET /documents/{id}/extractions`, `PATCH /extractions/{id}` (`reviewer+`, requires `expected_version`, returns `409 VERSION_CONFLICT` on stale update), `GET /extractions/{id}/history` (`reviewer+`), `GET /documents/{id}/audit-logs` (`reviewer+`), `GET /extractions/export?format=csv|json` (`reviewer+`), `GET /documents/{id}/audit-logs/export?format=json|csv|markdown` (`reviewer+`).
- **Reconciliation & Runs (`/api/v1/reconciliation`):** `POST /reconciliation/run` (`reviewer+`, persists `reconciliation_runs` metadata by `run_id`), `GET /reconciliation/runs`, `GET /reconciliation/runs/{run_id}`, `GET /reconciliation`, `PATCH /reconciliation/{id}/review` & `PATCH /reconciliation/{id}/resolve`, `GET /reconciliation/export?format=csv|json`.
- **Search, Admin & Health:** `GET|POST /search` (`viewer+`, `keyword | semantic | hybrid`), `GET /admin/users`, `GET /admin/users/{id}`, `PATCH /admin/users/{id}/role`, `PATCH /admin/users/{id}/status`, `GET /admin/audit-logs` (`admin` only, blocks self-demotion/self-deactivation/last-admin lockout), `GET /health/live`, `GET /health` (`/ready`, `?include_workers=true` requires `reviewer+`), `GET /metrics/summary` (`reviewer+`).

---

## Setup & Running Locally

### 1. Environment Configuration

Copy the environment template inside `ai-document-intelligence-system/`:

```bash
cd ai-document-intelligence-system
cp .env.example .env
```

Update `.env` with real values for `GEMINI_API_KEY` (or `OPENAI_API_KEY`), `POSTGRES_PASSWORD`, `REDIS_PASSWORD`, `JWT_SECRET_KEY` (>= 32 chars in production), and `API_KEY`. Set `AUTH_ENABLED=true` when exercising RBAC/JWT login flows.

### 2. Run Full Backend Stack with Docker Compose

Starts PostgreSQL (`pgvector/pgvector:pg16` with `init.sql`), Redis 7 (`--requirepass` + AOF), FastAPI (`alembic upgrade head && uvicorn`), `worker-high-priority`, and `worker-heavy-pdf`:

```bash
cd ai-document-intelligence-system
docker compose up -d --build
```

- FastAPI docs: `http://localhost:8000/docs`
- Liveness / Readiness: `http://localhost:8000/api/v1/health/live` and `http://localhost:8000/api/v1/health/ready`

### 3. Run the Next.js Web Frontend

```bash
cd ai-document-intelligence-system/frontend
cp .env.example .env.local
npm install
npm run dev
```

- Web portal: `http://localhost:3000` (see [frontend/README.md](frontend/README.md)).

### 4. Local Python Environment & Evaluation Scripts

From `ai-document-intelligence-system/`:

```bash
# Run migrations & FastAPI without Docker (requires local Postgres + Redis matching .env)
.venv/bin/alembic upgrade head
.venv/bin/uvicorn app.main:app --reload --port 8000

# Run full pytest suite (68 tests) and static analysis
.venv/bin/pytest -v
.venv/bin/ruff check .
.venv/bin/mypy --strict .

# Run standalone smoke test (synthetic fixtures + mock LLM)
.venv/bin/python smoke_test_pipeline.py

# Run manual check against manual_test_files/ (requires usable LLM key for PDF/image extraction)
.venv/bin/python run_manual_check.py

# Run end-to-end backend contract check (local SQLite+FakeRedis or --base-url http://localhost:8000)
.venv/bin/python scripts/verify_live_backend.py

# Run Ready-Steady-Stress load & optimistic-lock contention suite
.venv/bin/python -m tests.load.stress_runner
```

> [!IMPORTANT]
> `evaluation/run_evaluation.py`, `evaluation/generate_test_data.py`, and `evaluation/ground_truth.json` are currently placeholder stubs; running `.venv/bin/python evaluation/run_evaluation.py` exits immediately with no benchmark output. Use `run_manual_check.py`, `scripts/verify_live_backend.py`, and `python -m tests.load.stress_runner` for executable measurements.

---

## Bootstrapping the Initial Admin Account

Self-service registration (`GET /register`, `POST /api/v1/auth/register`) intentionally assigns the standard `operator` role. Create or promote your first `admin` using `app.scripts.bootstrap_admin`:

```bash
# Inside Docker Compose:
docker compose exec api python -m app.scripts.bootstrap_admin \
  --email admin@example.com \
  --password 'StrongAdminPassword123' \
  --full-name "Platform Administrator"

# Local virtualenv (promote existing user without password in CLI args):
.venv/bin/python -m app.scripts.bootstrap_admin \
  --email existing.user@example.com \
  --promote
```

- Use `--tenant-id <UUID>` for tenant-scoped admins (`tenant_id=null` creates a platform admin).
- Omit `--password` or export `ADMIN_BOOTSTRAP_PASSWORD` to keep secrets out of shell history.

---

## Security, Reliability & Scalability

- **~1,000-Page PDF Memory Safety:** `PDFProcessor.stream_pages()` iterates page-by-page (`yield`), deletes each `page` and rasterized `pixmap` immediately in `finally` blocks, and calls `pymupdf.TOOLS.store_shrink(100)` every 50 pages. Verified benchmark on a 1,000-page digital PDF completed in `0.224s` with `0.14 MiB` peak traced Python heap allocation.
- **Corrupted & Malicious Input Guards:** `ingestion_guard.py` enforces a `250 MB` file size cap, validates magic bytes (`%PDF-`, JPEG, PNG, TIFF, OLE `.xls`, `.xlsx` ZIP structure), blocks XLSX zip bombs (`<= 10,000` entries, `<= 512 MB` uncompressed, `<= 100:1` ratio when `> 10 MB`), and rejects binary NUL bytes in CSVs. Failed batch uploads roll back temporary staged files cleanly.
- **Non-Blocking Workers & Distributed Locks:** `IngestionService` routes PDFs `>= 5 MB` (`HEAVY_PDF_SIZE_THRESHOLD_BYTES`) to `heavy_pdf` and smaller files to `high_priority`. Workers acquire `lock:doc:{id}` via Redis `SET NX` with an async heartbeat renewal task and release via atomic Lua compare-and-delete (with `WATCH/MULTI` CAS fallback).
- **Rate Limiting & Edge Hardening:** Redis fixed-window Lua limiter (`RATE_LIMIT_REQUESTS_PER_MINUTE=120`) keys by user ID or client IP, trusting `X-Forwarded-For` only from `TRUSTED_PROXY_IPS`. Production settings fail fast if `AUTH_ENABLED=false`, `DEBUG=true`, weak `JWT_SECRET_KEY`/`API_KEY`/`POSTGRES_PASSWORD`/`REDIS_URL`, wildcard `*` CORS, or `PASSWORD_RESET_EXPOSE_DEV_TOKEN=true`.
- **Compliance & Exports:** CSV exports neutralize formula-injection prefixes (`=`, `+`, `-`, `@`, `\t`, `\r`) with a leading apostrophe `'`. Document deletions soft-delete operational rows while enforcing `ON DELETE RESTRICT` on `audit_logs`.

---

## Verification, Evaluation & Test Results

Latest measured run on this repository:

- **`pytest -v`:** **68 passed, 0 failed** across 14 modules (`27.32s`) — covering AI extraction fallback, `Decimal` math/discount validation, auth/JWT rotation/password reset, admin RBAC/tenant isolation, concurrency/locks, phase-4 security hardening, and load/contention SLAs.
- **`ruff check .`:** **All checks passed!**
- **`mypy --strict .`:** **Success: no issues found in 97 source files.**
- **Frontend (`npm run typecheck && npm run lint`):** `tsc --noEmit` (0 errors) and `next lint` (`No ESLint warnings or errors`). (`npm run format:check` flagged Prettier formatting style diffs in 31 files.)

See full details in [tests/TEST_RESULTS.md](tests/TEST_RESULTS.md) and [EVALUATION_REPORT.md](EVALUATION_REPORT.md).

---

## Project Documentation Deliverables

- [CODING_STANDARDS.md](CODING_STANDARDS.md) — SOLID, typing, `Decimal`, and security rules
- [pyproject.toml](pyproject.toml) — Ruff, strict Mypy, and Pytest tool settings
- [docs/architecture_diagram.mmd](docs/architecture_diagram.mmd) — End-to-end Mermaid system flowchart
- [docs/database_schema.mmd](docs/database_schema.mmd) — Mermaid ERD of all 12 ORM tables & search indexes
- [tests/TEST_RESULTS.md](tests/TEST_RESULTS.md) — Complete test suite & static check breakdown
- [EVALUATION_REPORT.md](EVALUATION_REPORT.md) — Real measured accuracy, OCR/LLM, streaming, E2E, and load metrics
- [AI_DISCLOSURE.md](AI_DISCLOSURE.md) — AI development usage, verification workflow, and manual engineering fixes
- [postman_collection.json](postman_collection.json) — Synchronized REST API collection
