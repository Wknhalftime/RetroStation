---
paths:
  - "backend/**/*.py"
---

## Design Pattern Selection Signals

When you see these patterns, apply the corresponding solution:

- **if/elif chain dispatching on type/enum (3+ branches)** → Strategy pattern. Define a Protocol with one method; register concrete handlers in a dict keyed by type. New type = new class, zero edits to dispatch.
- **Logging/metrics/audit calls sprinkled in domain functions** → Observer pattern. Domain calls self.notify(event); observers are registered at the composition root. Domain code never imports logging infrastructure.
- **Direct DB queries in service/use-case code** → Repository pattern (already standard in this project via ABCs + fakes).
- **Function that modifies state AND returns computed data** → CQRS violation. Write commands that return nothing (or just an ID); write queries as pure reads with no side effects.
- **Singleton metaclass or module-level `_instance = None`** → Replace with module-level state or inject a shared instance at the composition root. Singletons break test isolation and async safety.
