---
name: bootstrap
description: Start, initialize or bootstrap a project from this template (sdd-base). Use it when the user asks to start / initialize / bootstrap / set up a new project here, or when the reminder says the project isn't bootstrapped. Asks a few questions, fills only the project's files and proposes the first areas.
---

# Bootstrap a project from the template

You (the main session) write these changes yourself: subagents can't edit `sdd.config.json`.
Fill **content**; the rules, flow, hooks, guard and agents stay as they are.

## 0. Check where you are
- Read `AGENTS.md`, `.claude/rules/workflow.md` and `areas/README.md`. No TODO placeholder left in
  `AGENTS.md` = already bootstrapped: say so and stop.
- `python3 .claude/hooks/sdd_config.py is-base` exits 0 when `origin` is still `sdd-base`
  (a plain clone, or the template itself): core unlocked and no reminder. Stop and ask; for a
  new project the user points `origin` to its repo (or removes it) first.
- If there is already code, read its manifests, scripts and CI, and only confirm what you found.
  Its `CLAUDE.md`, if any, hides `AGENTS.md` from Claude Code: move its facts there and delete it
  (or leave a line `@AGENTS.md` in it).

## 1. Ask (one message, grouped, in the user's language; skip what you already know)
1. **Product and author:** what it is, for whom, what matters most; your background, how to
   explain things to you, which language.
2. **Stack:** languages, frameworks, database, hosting; main folders.
3. **Run and check:** dev server, database access, env files, install/sync command; type
   check, lint, test and build commands.
4. **Care:** what agents must never touch or run (the user's processes and ports, scripts
   that change a database, infra or production); how deploys happen and how to check them.

An unknown answer is written as such (e.g. «no tests yet»), never invented nor left as a TODO.

## 2. Branch and spec
The first change follows the same rule as any other: branch + PR, never directly on the main
branch (a brand-new repo needs only its initial commit there). Run
`scripts/worktree.sh workflow-bootstrap` and work in that folder. Delete `sdd-base`'s
leftovers: what's under `areas/workflow/open/` and `areas/workflow/done/`, and its lines in
`areas/HISTORY.md`, `areas/BACKLOG.md` and `docs/STATUS.md` (keep their headers). Then write
a quick-mode spec, `areas/workflow/open/bootstrap/spec.md` (from the template; OK from the user).

## 3. Fill the project files
| File | With |
|---|---|
| `AGENTS.md` | every TODO from the answers; remove the template notice; keep the «Workflow rules» line exactly as is |
| `sdd.config.json` | `main_branch`; `worktree.shared_files` (secret files to link), `dep_dirs`, `base_port`; `baseline.command`; `pr_wait.*` (deploy and production check); `opencode.models`; `docs.limits`; `guard.protected` (regex of scripts that change shared state), `commands` and `never_edit` (same shape as in `.claude/permissions.json`; they only add denials) |
| `docs/CHECKS.md` | the project's check scripts and read-only commands |
| `docs/STATUS.md` | one sentence and one row per area |
| `docs/*.md` | only what ANY task needs, with «Answers / Update when»; list it in `AGENTS.md` «Project docs» |
| `README.md` | the project's own |
| `.github/workflows/ci.yml` | the project's jobs, matching «Verification» (replace the placeholder job) |
| `areas/BACKLOG.md` | the first specs, if the user named any |

Then **propose the first areas** (name, one line each; few to start) and **wait for the OK**.
Create each from `areas/_template/README.md` as `areas/<area>/README.md`.

## Never touch
- The files listed in `.claude/core.lock.json`, and the lock.
- The core's entries in `.claude/settings.json`, `.mcp.json` and `.gitignore` (adding is fine), nor
  switch them off (`disableAllHooks`, `claudeMdExcludes` over the rules): CI fails.
- `.opencode/agents/` and `opencode.json` by hand: `node scripts/sync-opencode.mjs` writes them
  (run it if you changed models or any of its sources).
- `.env` files, dependencies, product code.

A rule that doesn't fit the project goes to `AGENTS.md` «Exceptions» with its why.

## 4. End
1. `grep -n TODO AGENTS.md` prints nothing; then `node scripts/check-docs.mjs`,
   `node scripts/sync-opencode.mjs --check`, `bash scripts/test-hooks.sh`,
   `node scripts/sdd-core.mjs --check` and the project's «Verification» commands, all green.
2. `reviewer` agent, then close as any spec (HISTORY line, spec → `done/`), PR, green CI,
   merge with the user's OK (skill `sdd`).
3. Tell the user they can make the CI check required on GitHub (repo setting; private repos
   need a paid plan).
