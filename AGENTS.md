# <Project name> — project context

> **Entry point for ANY agent/AI/editor** (`AGENTS.md` standard, no `CLAUDE.md` needed): the
> project's facts, which agents edit freely. **Limit: 150 lines** (`scripts/check-docs.mjs`).

> **Workflow rules:** [.claude/rules/workflow.md](.claude/rules/workflow.md) (read before any task; Claude Code and OpenCode load it by themselves).

> **Template, not yet a project.** Asked to start, bootstrap or initialize a project from it,
> run skill `bootstrap` (it fills the project files and removes this notice).

## What it is
TODO: one paragraph — what the product is, for whom, and what matters most.

## About the author
TODO: background, how explanations should be pitched, language for communication.

## Stack
TODO: languages, frameworks, database, hosting — and where the "why" lives
(e.g. `docs/ARCHITECTURE.md`).

## Repo layout
The project's folders (the workflow's: rules «Docs: where things live»):
```
TODO: your source folders
```

## How to run
TODO: dev server (in a feature folder use the port in `.port`), database access,
environment files, and the command that re-syncs dependencies after a merge that changed
a lockfile (e.g. `npm ci`, `uv sync`).

## Verification (after ANY change)
The agents run exactly this list, plus «Always» in the workflow rules.
1. Type check / compile: `TODO`
2. Lint with zero warnings: `TODO`
3. Tests: `TODO`
4. Build, if routes/config/caching changed: `TODO`

## Resources per role
Agents start and stop only **their own** (rule: `areas/workflow/README.md`). `P` = `.port`.

| Who | Reserved (example) | How |
|---|---|---|
| implementer | port `P`, its folder | `TODO` (dev server / job) |
| reviewer | `P`+200, `$TMPDIR/<project>-reviewer-*` | `TODO` |
| baseline of `main` | `P`+300, `scripts/baseline.sh` folder | `TODO` (`baseline.command` in `sdd.config.json`) |
| user | `TODO` (e.g. a fixed port, the GPU, the main checkout) | **nobody else uses or stops it** |

## Project docs
Read what the task needs: [docs/CHECKS.md](docs/CHECKS.md) (the project's checks).
TODO: other `docs/*.md` that ANY task needs (e.g. ARCHITECTURE, CONVENTIONS).

## Exceptions
Where this project differs from the workflow rules, each with its why. They change how
agents work, never the guard, the lock or the OKs the user gives.
- None.
