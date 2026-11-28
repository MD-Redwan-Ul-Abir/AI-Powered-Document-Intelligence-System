# Evaluation Report

This report records **only directly measured** outputs observed from executing scripts, benchmarks, and automated suites in this repository (`ai-document-intelligence-system/`), explicitly separating live API runs, in-memory/mocked harnesses, and unimplemented stubs.

---

## 1. Status of `evaluation/` Placeholder Scripts

Before running benchmarks, `evaluation/` was inspected directly:

- `evaluation/run_evaluation.py` contains only a 1-line module docstring (`"""Benchmark runner measuring extraction accuracy, latency, and success/failure rates."""`) and exits with code `0` and no output.
- `evaluation/generate_test_data.py` contains only a 1-line module docstring.
- `evaluation/ground_truth.json` contains `{}`.

Because those three files are stubs, **no synthetic ground-truth batch score is claimed from `evaluation/run_evaluation.py`**. Instead, real measurements were collected using the four executable harnesses present in the repository:

1. `run_manual_check.py` (real file ingestion + PyMuPDF + OpenCV/Tesseract OCR + real `.env` Gemini REST calls + real `openpyxl`/`csv` parsers + `InvoiceValidator` + `CrossVerifier` on all 5 fixtures in `manual_test_files/`)
2. `scripts/verify_live_backend.py` (local FastAPI ASGI + SQLite `aiosqlite` + `FakeRedis` + inline async worker with real Gemini REST extraction, `PATCH` correction, `409` contention, reconciliation, and search cache verification)
3. `PDFProcessor.stream_pages` 1,000-page synthetic streaming PDF memory & timing benchmark
4. `.venv/bin/python -m tests.load.stress_runner` (Ready-Steady-Stress HTTP load, concurrency, `409` contention, and `429` rate-limit benchmark)

---

## 2. Live Pipeline & LLM Extraction Evaluation (`run_manual_check.py`)

Executed against the 5 fixture files in `manual_test_files/` with configured models (`LLM_MODEL_NAME=gemini-4-hydrogen`, `LLM_FALLBACK_MODEL_NAME=gemini-3.5-flash-lite`, `LLM_TEMPERATURE=0.0`).

### 2.1 Measured File Processing & Extraction Results

| Fixture File | Format / Source | Validation & Extraction Outcome | Measured Latency / Timestamps | Observed Precision & Hallucination Notes |
| --- | --- | --- | --- | --- |
| `corrupted_fake.pdf` | Corrupted header (`.pdf` spoofed) | **Rejected cleanly (`PASS`)** with `CorruptedFileError` (`File header does not match expected .pdf signature`) | Instantaneous (`< 0.01s`) | Magic-byte guard prevented downstream crash or parser hang. |
| `sample_invoices.pdf` (Page 1) | Digital PDF (`369` chars, `2,628 B` file) | **Extracted & Valid (`is_valid=True`, `needs_manual_review=False`)**: `INV-2026-1001`, `2026-11-15`, `Acme Cloud Infrastructure Ltd.`, `Care Guide Operational Support`, `USD`, `subtotal=1200.00`, `tax=120.00`, `total=1320.00`, 2 line items | `~17.06s` total (`01:55:55.344` to `01:56:12.405`; primary model exhausted 5 retries over `15.63s`, fallback succeeded in `1.43s`) | 100% field, line-item, and `Decimal` match with `accounting_ledger.xlsx` (`Invoices_Nov_2026!row:2`). |
| `sample_invoices.pdf` (Page 2) | Digital PDF (`237` chars) | **Extracted & Flagged Invalid (`is_valid=False`, `needs_manual_review=True`)**: `INV-2026-1002`, `2026-11-18`, `Delta Office Supplies Co.`, `customer_name=None`, `USD`, `subtotal=500.00`, `tax=50.00`, `total=580.00`, 1 line item | `~11.88s` total (`01:56:12.405` to `01:56:24.284`; fallback succeeded `1.07s` after switch) | Correctly preserved `customer_name=None` instead of hallucinating; `InvoiceValidator` caught `[ERROR] TOTAL_MISMATCH` (`500.00 + 50.00 = 550.00 != 580.00`). |
| `scanned_receipt_tilted.png` | Tilted noisy scan (`PNG`, 1 frame) | **OCR + Extracted & Flagged Invalid (`is_valid=False`, `needs_manual_review=True`)**: Tesseract mean confidence `46.05%`; extracted `INV2028-1005`, date `'2028-44-21'`, `'Northstar Hardware Lid'`, `customer_name=None`, `currency=None`, `subtotal=200.00`, `tax=20.00`, `total=220.00`, 0 line items | `~9.93s` total (`01:56:24.286` to `01:56:34.219`; fallback succeeded in `1.51s`) | Degraded OCR misread `INV-2026-1005` -> `INV2028-1005`, `2026-11-21` -> `2028-44-21`, `Ltd` -> `Lid`; comma-decimal `'200,00'` normalized cleanly; LLM preserved `customer_name=None` & `currency=None`; system flagged **all 6 key fields** in `uncertain_fields` and raised `[ERROR] INVALID_NUMBER` on bad date `'2028-44-21'`. |
| `accounting_ledger.xlsx` | Multi-sheet XLSX (`Invoices_Nov_2026`, `Line_Items_Detail`) | **Parsed 6/6 rows cleanly** (`INV-2026-1001`, `INV-2026-1002`, `INV-2026-1003` + 3 line-item rows) | `0.007s` (`01:56:34.219` to `01:56:34.226`) | 100% deterministic column-alias normalization and sheet/row provenance tracking. |
| `vendor_export_semicolon.csv` | Semicolon-delimited CSV | **Parsed 2/2 rows cleanly** (`INV-2026-1001` USD `1320.00`, `INV-2026-1004` BDT `5750.00`, `customer_name=None`) | `0.018s` (`01:56:34.226` to `01:56:34.244`) | `csv.Sniffer` automatically detected `;` delimiter with zero manual configuration. |

### 2.2 Live Cross-Verification Accuracy (`CrossVerifier`)

Against `accounting_ledger.xlsx` and `vendor_export_semicolon.csv`:

| Comparison Pair | Expected Outcome | Observed Status & Provenance |
| --- | --- | --- |
| `INV-2026-1001` (PDF Page 1) vs XLSX | Exact match | `MATCHED` (`Invoices_Nov_2026!row:2`, `needs_manual_review=False`) |
| `INV-2026-1002` (PDF Page 2) vs XLSX | Amount mismatch (`580` vs `550`) | `AMOUNT_MISMATCH` (`Total mismatch: PDF=580.00 vs Sheet=550.`, `Invoices_Nov_2026!row:3`, `needs_manual_review=True`) |
| `scanned_receipt_tilted.png` vs XLSX / CSV | Unmatched receipt | `MISSING_COUNTERPART` (`No matching spreadsheet row found`, `needs_manual_review=True`) |
| `INV-2026-1003` (`Invoices_Nov_2026!row:4`) | Unmatched sheet row | `MISSING_COUNTERPART` (`Spreadsheet row has no matching PDF invoice`, `needs_manual_review=True`) |
| `INV-2026-1001` (PDF Page 1) vs CSV | Exact match | `MATCHED` (`csv!row:2`, `needs_manual_review=False`) |
| `INV-2026-1004` (`csv!row:3`) | Unmatched CSV row | `MISSING_COUNTERPART` (`Spreadsheet row (csv row 3) has no matching PDF invoice`) |

### 2.3 Key Finding: Primary vs. Fallback Model Behavior

- Across all 3 live LLM calls in `run_manual_check.py`, `gemini-4-hydrogen` exhausted its retry loop and automatically failed over to `gemini-3.5-flash-lite`, which succeeded in `1.07s–1.51s` per document chunk.
- End-to-end document processing rate on the `5` manual fixtures (plus 2 PDF pages = 6 total document units): **100% handled cleanly without unhandled crashes** (`1/1` corrupted file rejected at ingestion guard, `2/2` spreadsheets completed deterministically, `2/2` PDF pages extracted and validated accurately, `1/1` severely tilted/noisy PNG receipt safely routed to human review).

---

## 3. FastAPI End-to-End Backend Flow (`scripts/verify_live_backend.py`)

Executed in local no-Docker ASGI mode (`SQLite aiosqlite` + `FakeRedis` + inline async worker + live Gemini fallback LLM):

- **Health:** `GET /api/v1/health` -> `HTTP 200` (`status=ready`, DB `ok`, Redis `ok`).
- **Ingestion Guard:** `POST /upload (corrupted_fake.pdf)` -> `HTTP 400`, `error_code=CORRUPTED_FILE`.
- **Valid Batch Processing:** `4/4` valid files (`sample_invoices.pdf`, `scanned_receipt_tilted.png`, `accounting_ledger.xlsx`, `vendor_export_semicolon.csv`) queued (`202`) and completed (`100%`, `8` total extracted records, `2` marked `needs_review`).
- **Manual Correction & Optimistic Locking:** `PATCH /extractions/{id}` (`expected_version=1`, `total="550.00"`) returned `HTTP 200` (`is_valid=True`, `version=2`, `1` audit trail entry recorded); subsequent stale `PATCH` with `expected_version=1` returned `HTTP 409` (`error_code=VERSION_CONFLICT`).
- **Post-Correction Reconciliation:** `POST /reconciliation/run` returned `HTTP 200` with `total_checked=6`, `matched_count=2` (`INV-2026-1001` & corrected `INV-2026-1002` against `accounting_ledger.xlsx`), `discrepancy_count=4`.
- **Hybrid Search & Redis Cache Hit:** `GET /api/v1/search?q=Acme+Cloud&mode=hybrid` returned `total=4` (`cache_hit_1=False` -> `cache_hit_2=True`); note `GeminiEmbeddingClient` received `HTTP 403` inside network policy when generating embeddings in that run and automatically degraded to `DeterministicHashEmbeddingClient` without failing the search flow.

---

## 4. Large PDF (~1,000-Page) Streaming Memory Benchmark

Measured directly using `PDFProcessor.stream_pages()` over a synthetic 1,000-page digital PDF (`441,919` bytes, `75,000` extracted characters):

- **Pages Streamed:** `1,000 / 1,000` (`100%`)
- **Elapsed Wall Time:** `0.224 seconds` (`~4,464 pages/sec`)
- **Peak Traced Python Heap (`tracemalloc`):** `0.14 MiB` (`PDFProcessor` frees `page` and `pixmap` objects per iteration and invokes `pymupdf.TOOLS.store_shrink(100)` every 50 pages)

---

## 5. API Concurrency, Latency & Contention Benchmark (`tests.load.stress_runner`)

Executed via `.venv/bin/python -m tests.load.stress_runner` against FastAPI ASGI (`SQLite aiosqlite` + `FakeRedis` + deterministic `MockInvoiceLLMClient` + `DeterministicHashEmbeddingClient`):

| Stage | Concurrency | Requests | Duration | Throughput (RPS) | Success Rate | p50 (ms) | p95 (ms) | p99 (ms) | HTTP Statuses |
| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | --- |
| `1_ready_warmup` | 5 | 30 | 0.087s | 343.67 | 100.0% | 9.26 | 45.83 | 47.24 | `{200: 30}` |
| `2_steady_mixed_rw` | 20 | 160 | 1.006s | 159.00 | 100.0% | 55.56 | 347.41 | 611.71 | `{200: 96, 202: 64}` |
| `3_stress_burst` | 50 | 300 | 0.780s | 384.80 | 100.0% | 101.65 | 331.01 | 419.51 | `{200: 300}` |

- **Optimistic-Lock Contention (`20` simultaneous `PATCH` requests at `expected_version=1`):** `200 OK = 1`, `409 CONFLICT = 19`, `other = {}`, `final_version = 2` (`100%` linearizable lock enforcement).
- **Rate-Limit Burst (`limit = 25/min`, `40` simultaneous `GET /api/v1/documents`):** `429_triggered = 15 / 40` (exactly `25` permitted, `15` throttled).

---

## 6. Synthetic Smoke Test & Unit/Integration Suite Summary

- **`smoke_test_pipeline.py`:** Passed `6/6` checks (synthetic digital PDF, noisy OCR PNG, multi-sheet XLSX, CSV, corrupted PDF `CorruptedFileError`, and `MockLLMClient` null-preserving extraction).
- **`pytest -v`:** Passed **`68/68` tests** in `27.32s` (details in [tests/TEST_RESULTS.md](tests/TEST_RESULTS.md)).

---

## 7. Honest Caveats & Environment Boundaries

1. **Mocked vs. Live Components in Automated Suites:** `pytest`, `verify_live_backend.py`, and `stress_runner.py` substitute `SQLite + aiosqlite` and `FakeRedis` for standalone speed without external containers, and `pytest` / `smoke_test_pipeline.py` use mocked LLM outputs. Native PostgreSQL `pgvector` HNSW cosine distance (`<=>`), `tsvector` triggers/queries, `pg_trgm` GIN indexes, and multi-container Celery queues (`docker-compose.yml`) are implemented and verified in service code/SQLAlchemy expressions but were not directly benchmarked at multi-thousand-document PostgreSQL scale inside this run.
2. **Gemini Model Latency & Fallback Impact:** Because the configured primary `gemini-4-hydrogen` endpoint fails and exhausts 5 retries before switching to `gemini-3.5-flash-lite`, cold per-page latency in `run_manual_check.py` includes `~9s–15s` of retry backoff before the `~1.1s–1.5s` fallback extraction succeeds.
3. **`evaluation/` Stubs:** `evaluation/run_evaluation.py` and `evaluation/ground_truth.json` remain minimal stubs; quantitative field precision/recall across a large labeled corporate benchmark dataset remains a future evaluation task.
