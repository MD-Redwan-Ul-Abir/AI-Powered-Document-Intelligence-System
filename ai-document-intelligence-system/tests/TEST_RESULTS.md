# Test Suite & Static Verification Results

All automated checks below were executed directly against the repository inside `ai-document-intelligence-system/.venv` (`Python 3.14.7`) and `ai-document-intelligence-system/frontend/`.

## Summary

| Check | Scope | Result | Notes |
| --- | --- | --- | --- |
| `.venv/bin/pytest -v` | 14 backend/unit/integration/load test modules | **68 passed, 0 failed** (27.32s, 8 warnings) | Uses SQLite (`aiosqlite`), `FakeRedis`, and mocked LLM clients per `tests/conftest.py`. |
| `.venv/bin/ruff check .` | Entire Python codebase | **Passed** (`All checks passed!`) | Configured via `pyproject.toml` (`line-length = 100`, rules `E,F,W,I,N,UP,B,A,C4,SIM,TCH,RUF`). |
| `.venv/bin/mypy --strict .` | 97 Python source files | **Passed** (`Success: no issues found in 97 source files`) | Strict typing enabled (`strict = true`, `disallow_untyped_defs = true`). |
| `NEXT_TELEMETRY_DISABLED=1 npm run typecheck` | Next.js / React TypeScript (`frontend/`) | **Passed** (0 errors) | Strict TypeScript check (`tsc --noEmit`). |
| `NEXT_TELEMETRY_DISABLED=1 npm run lint` | Next.js ESLint (`frontend/`) | **Passed** (`No ESLint warnings or errors`) | Configured via `frontend/.eslintrc.json`. |
| `npm run format:check` | Prettier (`frontend/src/**/*.{ts,tsx,css}`) | **Warnings in 31 files** (exit code 1) | Formatting style differences only; no syntax or lint errors. |

> [!NOTE]
> Live PostgreSQL 16 (`pgvector` HNSW, `search_vector` GIN, `pg_trgm` GIN) index execution and live Celery broker queues are defined in `docker-compose.yml` and Alembic migrations `0001`–`0006`; the automated `pytest` suite tests migrations against SQLite, portable search/locking/rate-limiting against `FakeRedis`, and AI extraction retry/fallback behavior against deterministic mock LLM clients.

## Pytest Breakdown by Test Module (68 Collected / 68 Passed)

| Module | Tests | Coverage Focus |
| --- | :---: | --- |
| `tests/integration/test_e2e_contracts_and_db.py` | 2 | End-to-end API upload, worker pipeline execution, validation, reconciliation, search contracts |
| `tests/load/test_load_and_stress.py` | 1 | Staged concurrency (`warmup=30`, `steady=120`, `stress=240`), 20x optimistic-lock `409` contention, `429` rate limits |
| `tests/test_admin_reset_recon_exports.py` | 6 | Password reset tokens/revocation, admin user/role RBAC + self-lockout guards, `run_id` history, CSV/JSON/Markdown exports + formula-injection escaping |
| `tests/test_ai_extraction.py` | 5 | Locale comma-decimal & currency normalization, invalid boolean/decimal rejection, low-OCR uncertainty flags, HTTP `503` retry & fallback model |
| `tests/test_api_endpoints.py` | 5 | Document upload, pagination/detail, status polling, search, reconciliation endpoints |
| `tests/test_auth_and_rbac.py` | 4 | JWT access/refresh rotation & reuse detection, Redis/DB revocation, RBAC role hierarchy, Alembic `0002` upgrade/downgrade |
| `tests/test_concurrency_and_workers.py` | 4 | Redis Lua / `WATCH` distributed locks, auto-renewal, worker idempotency |
| `tests/test_document_pipeline.py` | 2 | 15-degree rotated noisy PNG deskew + Tesseract OCR, semicolon-delimited CSV parsing |
| `tests/test_hybrid_search.py` | 2 | Keyword/semantic/hybrid scoring, filter bounds, Redis cache hits |
| `tests/test_isolation_and_soft_delete.py` | 4 | Tenant & owner isolation, soft deletes, `audit_logs` `ON DELETE RESTRICT` FK, Alembic `0003` |
| `tests/test_phase4_hardening.py` | 10 | DTO bounds & date checks, `ILIKE` escaping, atomic batch rollback, XLSX zip-bomb guard, security headers, Alembic heads |
| `tests/test_registration.py` | 5 | Self-service `POST /api/v1/auth/register`, `GET /register` HTML, duplicate phone/email rejection |
| `tests/test_security_and_config.py` | 9 | Secret redaction, header auth for Gemini/OpenAI, trusted-proxy rate limiting, production fail-fast `Settings` validation |
| `tests/test_validation.py` | 9 | `Decimal` arithmetic (`+/-0.02`), missing fields, credit notes, labeled trade discounts, duplicate detection, PDF-to-PDF & PDF-to-Spreadsheet reconciliation |

## Warnings Observed During `pytest`

1. `PytestDeprecationWarning`: `asyncio_default_fixture_loop_scope` unset in `pytest-asyncio` (defaults cleanly to `function` scope).
2. `DeprecationWarning` from PyMuPDF SWIG bindings (`SwigPyPacked`, `SwigPyObject`, `swigvarlink`) on Python 3.14.
3. SQLAlchemy `SAWarning` on SQLite during Alembic `0003` inspection of `audit_logs` foreign key reflection (`PRAGMA foreign_keys` quirk in SQLite migrations).
