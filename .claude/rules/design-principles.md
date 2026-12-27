---
paths:
  - "backend/**/*.py"
---

## Design Principles (Cross-Cutting)

- Functions first, classes second. A class with one method and no state is a function. A class with only staticmethods is a module.
- Composition over inheritance. Use inheritance only when Child genuinely IS-A Parent and satisfies Liskov. Otherwise hold a collaborator as an attribute.
- "One sentence, no AND" — if you need "and" to describe a function or class, split it. This is the single-responsibility litmus test.
- Pass only what a function consumes. If it only uses `location.geolocations[0]`, accept `geolocation: GeoLocation`, not the entire parent object.
- Protocol before third-party import: before importing an external library into a business class, define a Protocol specifying only the methods you call. Wire the concrete at the composition root.
- Count reasons to change: if more than one external system can force edits to a class, it has too many dependencies.

For function-shape thresholds (param count, line count, nesting), see `refactoring-workflow.md`. For exception-catch discipline, see `error-handling.md`.
