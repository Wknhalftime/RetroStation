# Commands
- Dev: 	d:\PythonStuff\RetroStation\scripts\start.ps1
- Build: npm run build (from frontend/)
- Test Single: uv run pytest tests/path/to/test.py::test_name
- Test All: uv run pytest
- Test Frontend: npm test (from frontend/); one file: npm test -- src/path/to/file.test.tsx
  (in a new worktree, run `npm ci` in frontend/ first)
- Typecheck Backend: uv run mypy backend --strict
- Typecheck Frontend: npm run typecheck (from frontend/)
- Lint: uv run ruff check .
- Dependency Managment: Runtime managed by uv (uv sync, uv run)
- Dev dependencies (pytest, mypy, ruff) are in [project.optional-dependencies] dev
- Worktree venvs: run `uv sync --all-extras` (not just `uv sync`) to install dev dependencies

# Cloud Sessions
Only when `CLAUDE_CODE_REMOTE` is `true` (a Claude cloud VM, Linux); skip this on the PC.
- Use the `RetroStation` cloud environment: its setup script installs pgvector and ffmpeg and
  creates the `retrostation_test` database, and it sets `DATABASE_URL`
- Before running tests, in every session: `service postgresql start` (the VM keeps the database
  files, not the running server)
- Before the first Python command: `uv sync --all-extras`; before the first frontend command:
  `npm ci` in frontend/
- If one of these fails, report it; do not skip the database tests silently

# Architecture
- Read ARCHITECTURE.md (repo root) before changing backend code. If the code and the note
  disagree, fix one of them in the same PR. Background jobs are a command pipeline (AUD-R015).

# Code Standards
- Maximum Line Lenght 100 charatures
- Dataclasses for all domain models (no Pydantic models in the domain layer)
- Domain models split by subdomain, one file each in backend/domain/ (no monolithic models.py)
- frozen=True on immutable domain models (PlayEvent, MusicBrainzCache)
- ABCs (abc.ABC + @abstractmethod) for all repository interfaces
- In-memory fakes in tests/fakes/ implement the same ABCs (no mocking the repo layer in unit tests)
- from __future__ import annotations used in files with forward references
- Enums are StrEnum subclasses; values are lowercase (except LogLevel which stays UPPERCASE to match Python logging conventions)
- Logging: structlog (JSON in production, ConsoleRenderer in DEBUG); sys.stdout/stderr reconfigured to UTF-8 on Windows before any logging

# Testing Standards
- Framework: pytest>=8.0 with pytest-asyncio (asyncio_mode = "auto")
- No sleep-based ordering tests — use explicit timestamps instead (per the QA plan)
- Integration tests marked with @pytest.mark.integration (require real PostgreSQL)
- Slow tests marked with @pytest.mark.slow (>1s, large fixtures, etc.)
- Fast CI split: run pytest -m "not integration and not slow" for quick feedback
- Full suite takes 15-25 min; during iteration use targeted runs: `uv run pytest tests/domain/ tests/services/`
- Use `pytest --lf` (last-failed) after fixing a known issue; `pytest -x` (fail-fast) to catch first break quickly
- Integration tests use real DB with a retrostation_test database, cleaned via DROP SCHEMA public CASCADE
- Test databases are created in the `retrostation_test_ts` tablespace when it exists (fast disk);
  a `-n 0` run creates its database if missing, falling back to the default tablespace otherwise
- Test fakes live in tests/fakes/, one file per repository
- MusicBrainz response contracts are checked against recorded real responses (pytest-recording)
  in tests/services/test_mb_client_cassettes.py; replay is offline, and a missing cassette fails
  rather than hitting the network. Re-record after changing a request, or periodically to catch
  API drift (single-process, to honour the rate limit):
  `uv run pytest tests/services/test_mb_client_cassettes.py -n 0 --record-mode=rewrite`

# Workflow
- Create Feature Branch from master (the default branch is named `master`, not `main`)
- Before saying done or committing: run the typecheck for the side you changed,
  `uv run ruff check .`, and the targeted tests (`npm test` for a frontend change).
  Show the command and its output.
- NEVER commit directly to master
- PR titles follow conventional commits format

# Database Migrations
- Migration runner (`backend/db/migrations.py`) wraps each .sql file in `conn.transaction()` — never use BEGIN/COMMIT in migration files
- Rollback scripts go in `backend/db/` (not `backend/db/migrations/`) — the runner globs all `*.sql` in the migrations dir
- Use `ALTER TABLE ... RENAME TO` for table renames; PostgreSQL auto-updates FK constraints but NOT named indexes (explicit `ALTER INDEX` required)

# Do Nots
- Never use 'any' type - use unknown and narrow
- Never skip error handling