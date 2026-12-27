---
paths:
  - "backend/routers/**/*.py"
---

## API Endpoint Discipline

- Endpoints do exactly 3 things: (1) parse/validate input via Pydantic, (2) call ONE domain use-case or service function, (3) map domain exceptions to HTTP responses. Any business logic, calculations, or direct DB calls in an endpoint is a violation.
- Endpoints catch domain exceptions only (e.g., NotFoundError → 404). Never catch driver exceptions (psycopg.OperationalError, psycopg.errors.UniqueViolation) in a router — that translation belongs in the repository/adapter layer.
- Concrete adapters are wired to ports in three places today: main.py, dependencies.py and services/repository_factory.py (a known gap in ARCHITECTURE.md). Do not add a fourth.
