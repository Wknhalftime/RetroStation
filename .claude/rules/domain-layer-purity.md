---
paths:
  - "backend/domain/**/*.py"
---

## Domain Layer Purity

- ZERO framework imports. Any `from fastapi`, `from psycopg`, `from httpx`, or `raise HTTPException` in a domain file is an architecture violation. Domain functions raise domain exceptions only.
- Repository ports (ABCs) live in backend/repositories/, their Pg adapters in backend/db/repositories/. The domain imports neither. The dependency arrow always points inward.
- Value Objects: primitives with domain meaning (e.g., a station call sign, a MusicBrainz ID) should be frozen dataclasses that validate in __post_init__. This makes invalid state unrepresentable.
