# AI Disclosure & Engineering Verification Log

This document records how AI coding assistants and runtime LLMs were used during the design, implementation, debugging, and verification of **AI-Powered Document Intelligence System**, alongside the manual engineering safeguards, bug fixes, and automated checks applied.

---

## 1. AI Tools & Models Used

### 1.1 Development & Verification Assistants
- **Coding / Agentic Engineering Assistance (Antigravity / LLM pair-programming):** Used to scaffold, refactor, review, and verify FastAPI backend services, Alembic migrations, Celery workers, React/Next.js frontend modules, test suites, Mermaid diagrams, and documentation (`README.md`, `EVALUATION_REPORT.md`, `AI_DISCLOSURE.md`, [tests/TEST_RESULTS.md](tests/TEST_RESULTS.md)).
- **Quality Constraint Applied to Every Generated Change:** All generated Python and TypeScript modules were checked against `CODING_STANDARDS.md`, strict `mypy` (`97` source files), `ruff` lint rules, `tsc --noEmit`, `next lint`, and `pytest` (`68` tests) — never merged on trust without deterministic test coverage.

### 1.2 Runtime Generative AI Models
- **Structured Extraction (`ai_engine/extractor.py` & `app/services/llm_clients.py`):**
  - Primary model: `gemini-4-hydrogen` (`LLM_TEMPERATURE=0.0`)
  - Automatic fallback model: `gemini-3.5-flash-lite` (triggered cleanly on `429`/`5xx`/network errors after jittered exponential backoff retries)
  - Optional OpenAI fallback client (`OpenAIHTTPXClient`) supported when `OPENAI_API_KEY` is configured instead of `GEMINI_API_KEY`
- **Dense Embeddings (`app/services/llm_clients.py`):**
  - Primary: `gemini-embedding-001` (`768` dimensions via `GeminiEmbeddingClient`)
  - Offline/resilient fallback: `DeterministicHashEmbeddingClient` (`FallbackEmbeddingProvider` degrades cleanly on API failure so search indexing never fails)

---

## 2. Core Prompt Design & Anti-Hallucination Controls

Defined in `ai_engine/prompts.py` (`PROMPT_VERSION = "v1.0.0"`) and enforced structurally by `ai_engine/schemas.py`:

- **Explicit Null Preservation:** `EXTRACTION_SYSTEM_PROMPT` instructs the model to extract only values explicitly printed in document text, return `null` whenever a value is missing or illegible, never infer/calculate totals or invent currencies, and add ambiguous fields to `uncertain_fields`.
- **Schema Enforcement (`ExtractedInvoice`):** Uses `ConfigDict(extra="forbid", str_strip_whitespace=True)` and converts empty strings to `None`. Booleans and malformed numbers fail strict Pydantic validation (`ValidationError -> ExtractionError`).
- **Low-Confidence OCR Propagation:** `_apply_low_ocr_uncertainty()` automatically adds all 6 core financial keys (`invoice_number`, `invoice_date`, `supplier_name`, `subtotal`, `tax`, `total`) to `uncertain_fields` when `ocr_confidence < 60.0`, forcing `needs_manual_review = True` downstream even if arithmetic balances.

---

## 3. Manual Engineering Checks, Safeguards & Bug Fixes Verified

Several critical behaviors in this codebase reflect explicit engineering fixes verified with regression tests rather than default AI boilerplate:

1. **`Decimal` Monetary Precision & Comma-Decimal Normalization (`ai_engine/schemas.py`, `ai_engine/validator.py`):**
   - Replaced float risks with `NormalizedDecimal` (`Annotated[Decimal, BeforeValidator(normalize_decimal_input)]`) and PostgreSQL `Numeric(18, 4)`.
   - Handles locale/OCR strings such as `'200,00'`, `'$ 20,00'`, `'1.234,56'`, and `'1,234.50'` while automatically flagging comma-normalized monetary fields in `uncertain_fields` for reviewer attention (`tests/test_ai_extraction.py`).
2. **Trade Discount & Allowance Line Items (`ai_engine/validator.py`, `app/services/review_service.py`):**
   - Initially, valid invoices containing negative discount/rebate lines (`Trade Discount`, `allowance`, `credit`, `promo`, `adjustment`, `deduction`, `rebate`) with positive quantity were rejected as `INVALID_NUMBER` and remained stuck in `Invalid / Needs Review` after manual edits.
   - Added `_is_discount_adjustment_line()` in `ai_engine/validator.py` so labeled negative adjustment lines (`unit_price`/`amount`) validate cleanly against `subtotal`, verified in `test_trade_discount_line_item_allowed_for_valid_invoice`.
3. **Manual Save Re-Validation & Cross-Cache Invalidation (`app/services/review_service.py`):**
   - Verified `ReviewService.apply_correction()` normalizes totals/line items under `expected_version` optimistic locking (`409 VERSION_CONFLICT` on stale writes), recomputes document-level `needs_manual_review`, optionally runs reconciliation, and deletes Redis `doc:detail:{id}:`, `docs:list:`, and `search:` prefixes so UI refreshes never receive stale cached data.
4. **Image OCR Deskewing & Degraded Scan Guard (`document_pipeline/image_ocr.py`):**
   - Added bounded upscaling (`min_width_px=1000`, `max_scale=3.0`), `fastNlMeansDenoising`, Gaussian adaptive thresholding, and `minAreaRect` angle normalization (`[-45°, +45°]`) for rotated receipts (`test_rotated_png_ocr_deskew`).
5. **Spreadsheet Delimiter Sniffing & Zip-Bomb / CSV Formula Protection (`document_pipeline/`, `app/services/export_service.py`):**
   - Added `csv.Sniffer` + character-frequency fallback across `, ; \t |` and multi-encoding fallback (`utf-8-sig`, `utf-8`, `cp1252`, `latin-1`) (`test_semicolon_delimited_csv_parsing`).
   - Added XLSX decompression-ratio and entry-count checks in `ingestion_guard.py`, and neutralized CSV export cells starting with `=`, `+`, `-`, `@`, `\t`, `\r` (`sanitize_csv_cell` in `export_service.py`).
6. **Concurrency, Distributed Locks & Production Fail-Fast (`app/core/redis.py`, `app/core/security.py`, `app/core/config.py`):**
   - Implemented Lua compare-and-delete/extend distributed locks with `WATCH/MULTI` CAS fallback and background TTL heartbeat renewal (`tests/test_concurrency_and_workers.py`).
   - Implemented single-use SHA-256 hashed password reset tokens, session revocation, tenant-scoped `AccessScope`, `ON DELETE RESTRICT` immutable `audit_logs`, and strict `Settings.validate_production_security()` fail-fast checks (`tests/test_security_and_config.py`, `tests/test_admin_reset_recon_exports.py`).
7. **Frontend BFF Auth & Logo Assets (`frontend/`):**
   - Kept refresh tokens in `HttpOnly` server-route cookies (`/api/session/*`), paired with silent refresh mutexing and React Query cache invalidation on mutations, plus unique `useId()` SVG gradient IDs in `BrandLogo.tsx` so multiple logos on one view render cleanly.

---

## 4. Credential & Privacy Compliance

- No API keys, JWT secrets, database passwords, or `.env` runtime credentials were copied into documentation, tests, or git-tracked fixtures.
- `app/core/logging.py` redacts URL query `key=...`, `x-goog-api-key`, `X-API-Key`, and `Bearer ...` headers across HTTP/LLM error messages (`test_gemini_httpx_client_uses_header_and_sanitizes_errors`).
