# AI Document Intelligence Frontend (Next.js)

Trust-centered financial document workflow UI for ingestion, OCR/LLM extraction validation, manual corrections, reconciliation runs, hybrid search, compliance exports, and RBAC user administration.

## Local Development

1. Ensure the FastAPI backend is running on `http://localhost:8000` (with `CORS_ALLOWED_ORIGINS=http://localhost:3000`).
2. Copy the environment template:

```bash
cd frontend
cp .env.example .env.local
npm install
npm run dev
```

3. Open [http://localhost:3000](http://localhost:3000) in your browser.

## Environment Variables

- `NEXT_PUBLIC_API_BASE_URL`: Public URL of the FastAPI backend reachable by the browser (`http://localhost:8000`).
- `BACKEND_INTERNAL_URL`: Server-side URL used by Next.js `/api/session/*` Route Handlers to proxy login, registration, refresh-token rotation (`HttpOnly` cookie), and logout requests.

## Verification

```bash
npm run typecheck
npm run lint
npm run build
```
