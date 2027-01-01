# Workflow rules (the same in every project)
> Loaded at start by Claude Code and OpenCode. **Also read [AGENTS.md](../../AGENTS.md)** (what the
> project is, how to run and verify it, resources, exceptions). Core file, limit 100 lines.

## Answers
**Every answer ends with a "Status" block** (3 lines: *Running* · *Pending* · *Need from you*):
during long features the user only reads the last message. Anything left running is watched with
a completion notice (never "waiting for you to write"). **"Need from you" is self-contained**:
full steps, where and what to copy; never "step 3" or "as above". Whatever the user must read
goes in that last message, even if said earlier.

## Flow (SDD, detail in [areas/README.md](../../areas/README.md))
**One feature = one spec = one branch = one PR.** The branch is `feat/<area>-<slug>`. No numbers:
a spec is `<area>/<slug>`. The main session is the **orchestrator**: writes the spec, asks for the
OK and delegates; it doesn't code what it can delegate.
1. **Spec** (`areas/<area>/open/<slug>/spec.md` from `areas/_template/`) → **user OK**.
2. **Plan**: `planner` agent (read-only; writes `plan.md`).
3. **Code**: `implementer` agent(s), each in its own folder (`scripts/worktree.sh`).
4. **Verify**: `reviewer` agent (no edits) against the spec's criteria.
5. **Close**: area README + spec → `done/` + HISTORY line → PR with green CI → merge (with OK).

## Hard rules
- Shared resources (single DB, infra) are **not** parallelized; only the orchestrator applies
  shared changes, with OK.
- Nothing reaches `main` without a PR. Creating, splitting or merging an area needs the user's OK.
- The main checkout **never leaves `main`** (every session loads hooks, guard and agents from it;
  the guard enforces it for everyone): branches live in worktrees (`scripts/worktree.sh`).
- **Before touching an area**, read its README (`areas/<area>/README.md`, above all «Gotchas»)
  and [docs/GOTCHAS.md](../../docs/GOTCHAS.md).

## Session
Orchestrator manual: skill `sdd`. The hooks remind the current step on every message.
**Lightweight orchestrator:** large outputs (database queries, logs, code sweeps) are read by the
`reader` agent, which returns the summary; waits go in ONE background process
(`scripts/pr_wait.sh`). The user cuts the session with `/clear` (OpenCode: `/new`) whenever they
want: everything stays written in the repo. Before that, the ritual: new user preferences →
`AGENTS.md` «About the author»; pending work → `areas/BACKLOG.md`.

## Always, besides the project's list ([AGENTS.md](../../AGENTS.md#verification-after-any-change))
- Check what is actually SERVED/produced, not what you assume (curl, a diff script…), and
  [just enough](../../scripts/verify/README.md#verify-just-enough).
- **Tests:** only if they'd catch a bug that already happened or protect an invariant, with a
  mutation check (break the code → the test fails).
- `node scripts/check-docs.mjs` if you touched docs.
- `node scripts/sync-opencode.mjs --check` if you touched `.claude/agents`, `.claude/settings.json`,
  `.mcp.json` or `sdd.config.json`; `node scripts/verify/opencode_selftest.mjs` if `.opencode/plugins`.
- In `sdd-base`, after touching a core file or shared entry: `node scripts/sdd-core.mjs --write`.

## Core, project and shared files
- **Core** (the workflow itself, this file included; list: `.claude/core.lock.json`) changes only
  in `sdd-base`: elsewhere the guard blocks everyone, main session included, and CI fails.
  Updates arrive with `scripts/sdd-update.sh` (in a feature folder; ends in a PR).
- **Project** (edit freely): `AGENTS.md`, `sdd.config.json` (subagents can't edit it), the rest of
  `areas/` and `docs/`, `README.md`, `ci.yml`, any NEW agent, skill, rule or script.
  **Shared** (`.claude/settings.json`, `.mcp.json`, `.gitignore`): keep the core's entries, add yours.
- **Don't change the rules, flow, hooks, guard or agent permissions unless the user asks**;
  bootstrapping (skill `bootstrap`) writes only project files. A project that needs a different
  rule writes it in `AGENTS.md` «Exceptions», with its why.

## Claude Code and OpenCode: one workflow
Both run the same flow, agents, guard, reminder, closeout, skill `sdd` and MCP servers. **Sources
of truth are Claude Code's** (`.claude/`, `.mcp.json`); OpenCode's agents and `opencode.json` are
generated: after editing `.claude/agents/`, `.claude/settings.json` or `.mcp.json`, run
`node scripts/sync-opencode.mjs` (CI fails if stale). New machine: `scripts/setup.sh`. Map and
differences: [areas/workflow/README.md](../../areas/workflow/README.md#claude-code-and-opencode).

## Docs: where things live
All context lives **in the repo** (`AGENTS.md`, this file, `docs/`, `areas/`, the code), never in
a tool's memory. `AGENTS.md` and this file hold invariants only: no dated entries (that's git).
**One fact, ONE home**: about to write it in two docs? Write a link. No doc carries a changelog.
Line limits in `scripts/check-docs.mjs` (CI): over it, **compact it**; only the user raises a limit.
Docs change **in the same PR** as the code. Every doc in `docs/` and every area README starts with
*what it answers* and *when to update it*. A fact that stops being true is fixed or DELETED,
never kept "just in case".
- `docs/` (only what ANY task needs): `GOTCHAS.md` stack-wide traps · `STATUS.md` what exists today
- Which check measures what, and when: `docs/CHECKS.md` (project), `scripts/verify/README.md` (workflow)
- `areas/README.md` flow, modes, areas, spec lifecycle · `areas/workflow/README.md` roles, guard, lock
- `areas/<area>/`: `README.md` how it works, gotchas, pending · `open/<slug>/` spec + plan in
  progress (= open specs) · `done/` 3 latest closed (older: git) · `areas/BACKLOG.md` next · `HISTORY.md`
  one line per closed spec or docs PR, newest first
- `.claude/` rules, agents, hooks, skills, `permissions.json` (what each subagent may do) ·
  `sdd.config.json` settings · `.mcp.json` · `.opencode/` + `opencode.json` · `scripts/`
