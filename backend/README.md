# PS21 Smart Exam Paper Generation & Difficulty Analysis — Backend (Phase 1 Foundation)

Online-first FastAPI backend backed by Supabase PostgreSQL with `pgvector`.

## Architecture Notes

- **Online-first**: Connects directly to Supabase PostgreSQL via the **Pooler** connection string (`DATABASE_URL`). No SQLite or offline storage.
- **Server-side DB access only**: The browser never talks to Supabase directly. `SUPABASE_SERVICE_ROLE_KEY` lives exclusively on the server.
- **Zero seed data**: Migrations create schema, constraints, triggers, indexes, and RLS only. No sample rows or default users are inserted.

## Row Level Security (RLS) & Database Roles

- Row Level Security is enabled on **every table** in `migrations/001_init.sql`, with **no permissive policies** defined for `anon` or `authenticated` roles.
- As a result, any direct query made through Supabase's public `anon` key or client `authenticated` JWT returns zero rows and cannot mutate any table.
- The FastAPI backend connects through `DATABASE_URL` using the Supabase PostgreSQL pooler role (`postgres` / `service_role`-privileged connection string), which has `BYPASSRLS` (or table ownership) and therefore bypasses RLS on the server side while enforcing all application-level access controls in Phase 2+.

## Local Setup (Python only)

1. Copy `.env.example` to `.env` and fill in your Supabase pooler `DATABASE_URL` (and server-side Supabase keys):
   ```powershell
   Copy-Item .env.example .env
   ```
2. Install dependencies:
   ```powershell
   pip install -r requirements.txt
   ```
3. Apply migrations in order (`migrations/001_init.sql`, then `migrations/002_auth_security.sql`) to your Supabase PostgreSQL database using Python (or the Supabase SQL Editor):
   ```powershell
   python -c "import pathlib, psycopg2; from app.config import get_settings; conn = psycopg2.connect(get_settings().database_url); conn.autocommit = True; cur = conn.cursor(); [cur.execute(p.read_text()) for p in sorted(pathlib.Path('migrations').glob('*.sql'))]; conn.close()"
   ```
4. Start the server:
   ```powershell
   uvicorn app.main:app --reload
   ```
5. Verify health endpoint:
   ```powershell
   python -c "import httpx; r = httpx.get('http://127.0.0.1:8000/health'); print(r.status_code, r.json())"
   ```
6. Run tests:
   ```powershell
   pytest
   ```

## Bootstrapping the First Super Admin (One-Time Manual CLI)

Because the database starts with zero seed data, no Super Admin account exists after migrations. Run `scripts/create_user.py` **manually once** to create your initial `super_admin` (it is never invoked automatically and refuses duplicate usernames):

```powershell
python scripts/create_user.py
```

## Phase 2 Environment Variables

- `JWT_SECRET`: Secret signing key for session and Security Mode JWTs.
- `ADMIN_REGISTRATION_CODE`: Shared registration code required by `POST /auth/register` (if unset/empty, registration returns `403`).
- `FRONTEND_ORIGIN`: Single allowed CORS origin (defaults to no cross-origin access when unset).
- `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `ALERT_EMAIL_TO`: Optional SMTP configuration for Super Admin security alert emails (if unset or unreachable, alerts remain stored with `status = "email_not_sent"`).

## Phase 3 Environment Variables

- `UPLOAD_MAX_MB`: Max file upload size in MB (default `10`).
- `LLM_PROVIDER`: `groq` (default) or `gemini`.
- `LLM_API_KEY_PRIMARY`, `LLM_API_KEY_SECONDARY`: Primary and secondary LLM API keys (falls back to `SECONDARY` only on HTTP `429` or `5xx`; `LLM_API_KEY` is retained internally as a backward-compatible alias for `LLM_API_KEY_PRIMARY`). When empty, all tasks use deterministic rules with no network calls.
- `LLM_MODEL`: Optional model name override.
- `CHUNKING_MODE`: `structure` (default) or `fixed`.
- `TOP_N_CHUNKS`, `CONTEXT_BUDGET_RATIO`, `MAX_CONTEXT_TOKENS`, `MAP_REDUCE_ENABLED`: Two-tier PDR retrieval and Map-Reduce budgeting settings.

## Phase 4 Environment Variables

- `PAPER_HMAC_KEY`: Secret key (minimum 32 characters) used to compute and verify HMAC-SHA256 signatures on draft and final paper PDFs. Generate one with:
  ```powershell
  python -c "import secrets; print(secrets.token_hex(32))"
  ```
- `SOLVER_TIMEOUT_SECONDS`: Maximum seconds allowed for PuLP CBC before falling back to greedy selection (default `10`).

## Deployment (Render / Railway)

- Set all environment variables from `.env.example` in your hosting dashboard (`DATABASE_URL` using the Supabase Pooler URL with `?sslmode=require`, `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, `APP_ENV=production`).
- Start command:
  ```bash
  uvicorn app.main:app --host 0.0.0.0 --port $PORT
  ```
