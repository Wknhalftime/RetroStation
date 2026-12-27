---
paths:
  - "backend/**/*.py"
---

## Error Handling Discipline

- No `except Exception` bare catches. All exception handling must catch a specific type. Bare catches are prohibited except at the absolute top-level error boundary.
- Never use try/except for control flow. `except TimeoutError: return fetch_backup()` is branching in disguise. Use conditional checks for predictable states; reserve exceptions for genuinely unexpected failures.
- Handle low-level exceptions at their layer. psycopg errors are caught in the repository/adapter layer and re-raised as a domain exception (e.g. UniqueViolation → DuplicateCallLettersError). No layer should know about exceptions from two levels below.
- Define a base domain exception per subdomain with typed subclasses. Never `raise Exception("msg")` — naked exceptions lose type-based catch precision and accidentally match broad catches.
- Retry only idempotent + transient-failure operations (network blips, rate limits). Never retry non-idempotent writes without idempotency keys. Never retry permanent failures (bad credentials, invalid input).
- Use decorators for cross-cutting retry/logging, not copy-pasted try/except blocks in every function.
