# The project's checks

> **Answers:** which of the project's scripts measures what, and when to use it (the
> workflow's own: [scripts/verify/README.md](../scripts/verify/README.md), with the
> conventions every script keeps). **Update when:** a check is added, changes or dies.

One entry per script, grouped by area (output, data, performance, security…), so the
planner can name one per acceptance criterion and the reviewer can run it:
- **`name.ext`** — what it measures (one line). When to use it.
  `typical command --with --flags` · notable options.

Also list here the read-only or rollback commands the reviewer and the reader may use on
shared state (a database, an API).
