# Validation report

Validated successfully on September 6, 2026:

- Every Python source and test file parses successfully under Python 3.11.
- The inline JavaScript in `dashboard.html` compiles successfully under Node.js 24.
- `docker compose config --quiet` accepts `docker-compose.yml` with Docker
  Compose 5.5.0.
- No real credentials were used or included.

Not executable in the Codex host environment:

- The Docker image build could not start because Docker Desktop's engine was
  not running.
- Dependency installation and pytest execution could not run because this
  host blocked Python's outbound connection to PyPI and did not already have
  the application dependencies installed.
- Supabase, Redis, RQ, SerpApi, and end-to-end ingestion require the user's
  own credentials/services and therefore were not contacted.

Run the commands in `README_COPY_STEPS.md` in VS Code to complete the live
integration check in the intended environment.

