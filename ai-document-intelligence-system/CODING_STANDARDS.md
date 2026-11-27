# Coding Standards — AI-Powered Document Intelligence System

Every contribution to this repository must adhere to the following engineering standards.

## 1. Architecture & SOLID Principles
- **Strict Separation of Concerns:**
  - `backend/app/api/routes/`: Thin REST handlers only. Delegate all logic to services/pipelines.
  - `frontend/src/app/` & `frontend/src/components/`: Presentation and UI state only. Delegate API calls to `frontend/src/lib/apiClient.ts`.
  - `document_pipeline/`, `ai_engine/`, `connectors/`: Single-responsibility modules and functions.
- **Dependency Injection:** Inject database sessions, LLM clients, Redis clients, and storage connectors via FastAPI `Depends()` or explicit constructor/function parameters so every component is swappable and unit-testable.

## 2. Zero Code Smells
- **Focused Functions & Classes:** Avoid God classes and giant functions; keep functions concise and single-purpose (target ≤ 40 lines).
- **DRY & No Magic Values:** Extract shared logic into helpers; centralize configuration in `backend/app/core/config.py` and use `Enum` types instead of magic strings/numbers.
- **Explicit Error Handling:** Never use silent `except: pass` blocks. Raise or log domain-specific exceptions (defined in `document_pipeline/exceptions.py`, etc.).
- **No Hardcoded Secrets or `print()`:** Read all secrets/paths from environment variables via Pydantic settings. Use structured logging (`backend/app/core/logging.py`) instead of `print()`.
- **Financial Precision:** Always use `decimal.Decimal` (never `float`) for monetary amounts, quantities, tax rates, and totals.

## 3. Strict Type Safety & Documentation
- **Python:** 100% type annotations (`mypy` strict-clean). Use Pydantic v2 schemas for all external/internal data boundaries. Add concise Google-style docstrings to all public modules, classes, and functions.
- **TypeScript / Next.js:** `"strict": true` in `tsconfig.json`, zero `any` types, and shared strict DTO interfaces in `frontend/src/types/api.ts`.

## 4. Automated Quality Tooling
- **Python:** `ruff` (linting & formatting), `mypy` (static type checking), and `pytest` configured in `pyproject.toml`.
- **Frontend:** ESLint + Prettier configured in `frontend/.eslintrc.json` and `frontend/.prettierrc`.
