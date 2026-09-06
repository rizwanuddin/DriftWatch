# DriftWatch copy-paste bundle

This folder is a complete replacement set. It was generated outside the
repository and does not contain secrets.

## Replace or add these files

Copy the files into the same paths in your VS Code checkout:

- `app/__init__.py`
- `app/db.py`
- `app/ingest.py`
- `app/main.py`
- `app/scoring.py`
- `app/worker.py`
- `dashboard.html`
- `.env.example`
- `.dockerignore`
- `Dockerfile`
- `docker-compose.yml`
- `requirements.txt`
- `requirements-dev.txt`
- `requeue.py`
- `tests/`

`Dockerfile.worker` is obsolete because Compose uses the same image for the
API and worker. You may delete it from your checkout.

## Database

- Fresh local Docker database: `migrations/001_init.sql` runs automatically.
- Existing Supabase database that already ran the old migration: run
  `migrations/002_harden_existing.sql` once in the Supabase SQL editor.
- Fresh Supabase database: run `migrations/001_init.sql` once.

Back up an existing database before running any migration. The hardening
migration removes invalid rows and duplicate non-empty source URLs so it can
create the new constraints.

## Local Docker run

1. Copy `.env.example` to `.env`.
2. Put only your real `SERPAPI_KEY` in `.env`. Compose supplies local database
   and Redis URLs to the containers.
3. Run `docker compose up --build`.
4. Open `http://127.0.0.1:8000`.

To rerun the fresh database migration from an empty local database, use
`docker compose down -v` first. That command permanently deletes only the
Compose-managed local PostgreSQL and Redis volumes.

## VS Code / venv run

```powershell
py -3.11 -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m pytest -q
.venv\Scripts\python -m uvicorn app.main:app --reload --port 8000
```

In a second terminal:

```powershell
.venv\Scripts\python -m app.worker
```

For non-Docker runs, `.env` must contain real `DATABASE_URL`, `REDIS_URL`, and
`SERPAPI_KEY` values.

## Intentional existing behavior

The supplied dashboard still calls `/reset` on page load, and creating an
entity still replaces the previous entity. This preserves the repository's
documented single-subject demo behavior. Remove the `/reset` call before using
this as a persistent multi-user service.

