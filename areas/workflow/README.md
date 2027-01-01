# Workflow

> **Answers:** who may do what (roles, the permission guard), which files are core and how
> they update, how feature folders share files, and how Claude Code and OpenCode run the same
> workflow. **Update when:** a role, a permission, the core, a resource rule or a hook
> changes. The flow itself: [../README.md](../README.md). Core file (sdd-base only).

## How it works

### Roles and permissions

| Role (model) | Does | Cannot |
|---|---|---|
| **orchestrator** (main session) | writes the spec, delegates, merges the PR, applies shared changes, closes docs | apply shared changes or merge without the user's OK; code what it can delegate |
| **reader** (`haiku`) | reads large outputs (logs, sweeps, long docs, query results) and returns ≤ ~15 lines with `file:line` | edit anything; same terminal rules as the reviewer |
| **planner** (`sonnet`) | reads the repo, writes `areas/<area>/open/<slug>/plan.md` | edit anything else, use the terminal |
| **implementer** (`sonnet`; `haiku` if the task is mechanical; `opus` if it gets stuck, or on a shared resource/security) | code + commits on ITS branch, in ITS folder; runs checks | push, merge, touch `main`, read `.env`, add dependencies, run protected commands |
| **reviewer** (`opus`) | runs the checks and the acceptance criteria | edit anything, install dependencies |

Each agent's `model:` header sets its default; the orchestrator may pass `model: haiku`
(mechanical task: texts, docs, renames, copying an existing pattern) or `model: opus`
(delicate task, implementer stuck) on the call — in OpenCode, whose task tool takes no
model, it launches the generated `implementer-haiku` / `implementer-opus` instead.

Permissions are enforced, not just written: each agent's `tools:` (`.claude/agents/`),
the `deny` rules in `.claude/settings.json` and the `agent_guard.py` hook, which reads
**`.claude/permissions.json`** (what each role edits and which commands it's denied, each
rule with its why; self-test with mutation in CI: `scripts/verify/guard_selftest.py`).
It stops mistakes by cooperative agents, not an attacker. The `reader` shares the
reviewer's read-only rules. **One fixed rule applies to everyone, the main session
included:** this repo's main checkout never leaves `main` — every session loads hooks,
guard, agents and scripts from it, so a `git switch`/`checkout` of another branch there
(also via `cd` or `git -C`) is blocked; switching back to `main`, `checkout -- <file>` and
anything inside a worktree stay allowed; other repos aren't affected. A branch = its folder
(`scripts/worktree.sh`). `main` means `main_branch` of `sdd.config.json` (read through
`.claude/hooks/sdd_config.py`, the only reader of that file).

Two more guard rules. **Core files** (below), outside `sdd-base`: writing or deleting one is
blocked for everyone, main session and feature folders included. **`sdd.config.json`**:
subagents can't write it, and its `guard` block only ADDS denials (protected scripts,
commands, never-edit paths); an invalid one denies every subagent.

### Core, project and shared files
Which is which: [rules](../../.claude/rules/workflow.md#core-project-and-shared-files).
- **Lock:** `.claude/core.lock.json` lists the core files with their fingerprints, the shared
  entries and one short **core id** (same id = same rules). `node scripts/sdd-core.mjs
  --check` (CI) names every core file changed or missing and any shared entry removed, altered
  (hooks count with all their fields) or undone (`!line` in `.gitignore`); `--write` renews the
  lock, only in `sdd-base`. The list of core files is `CORE_FILES` in that script.
- **Also fails `--check`**, because it switches the rules off with the core intact:
  `disableAllHooks`; `env.CLAUDE_CODE_DISABLE_CLAUDE_MDS` switched on in the
  settings; a `claudeMdExcludes` pattern that could match the rules or `AGENTS.md`
  (absolute patterns count for any parent folder: start yours with `**/`); a `CLAUDE.md`,
  `.claude/CLAUDE.md` or `CLAUDE.local.md` that doesn't import `@AGENTS.md` (Claude Code then
  stops reading it); the «Workflow rules» line of `AGENTS.md` gone or inside an HTML comment.
  Writing them isn't blocked (`settings.json` is shared): CI catches it.
- **Am I `sdd-base`?** Decided by the `origin` remote; no remote = no (locked).
- **Update:** `scripts/sdd-update.sh`, in a feature folder, brings the core from
  `sdd-base`'s `main`: replaces and deletes core files, adds missing shared entries, runs the
  sync and self-tests. Never writes a project file; stops before writing if a core file was
  changed locally, a new core file collides with one of the project's or a file it would
  write has uncommitted changes. Ends in a normal PR.
- **A core file was changed here and committed?** `scripts/sdd-update.sh --discard-core-changes`
  puts the source's back (the lock included) and lists what it dropped, which stays in git.
- **Rules loading:** Claude Code reads `.claude/rules/*.md` by itself; OpenCode through
  `instructions` in the generated `opencode.json`.

Hooks (in OpenCode, run by `.opencode/plugins/sdd.js`: «Claude Code and OpenCode» below):
`reminder.py` re-injects each open spec's step on every message, trimmed to stay under 600
characters (the rest of the rules live in the rules file and skill `sdd`), and shows a ⚠ when
the project isn't bootstrapped (placeholders left in `AGENTS.md`, outside `sdd-base`) or
the main checkout is on another branch (also seen from a worktree); `closeout.py` won't
let a turn end on a skipped step or an incomplete close, and recalls the close ritual (new
user preferences → `AGENTS.md`, pending → `BACKLOG.md`); both read `sdd_state.py`.
Self-test of all of them: `scripts/test-hooks.sh` (CI). `scripts/pr_wait.sh N [--merge]`
chains the CI/merge/deploy waits for a PR into ONE background notice instead of one per
step (self-test: `scripts/verify/pr_wait_selftest.sh`; its options, in
[scripts/verify/README.md](../../scripts/verify/README.md)); the guard denies subagents
`--merge` (rule `pr-wait-merge`).

### Resources per role
Agents only start and stop **their own** processes, never what the user has running.
Each role gets reserved resources so nobody steps on anyone; stop yours by its resource
(e.g. by port), never by process name. The project's table:
[AGENTS.md](../../AGENTS.md#resources-per-role). `P` comes from a stable hash of the folder
name (`scripts/worktree.sh`, `worktree.base_port`).

### Browser
The **Playwright MCP** is a project server (`.mcp.json`, pinned version, `--headless
--isolated --browser chromium`: no window, in-memory profile), generated into
`opencode.json` (OpenCode starts it as is; Claude Code asks you once to approve it);
`scripts/setup.sh` installs the exact Chromium its Playwright version needs. Who gets it:
the orchestrator, the implementer and the reviewer (an allowlist of `browser_*` tools in
`tools:`; no `browser_run_code_unsafe`, which runs code outside the page, nor
`browser_file_upload`, which reads local files); planner and reader don't. **One browser per
session**, shared by its agents: never two agents with it at once (the orchestrator says
who); `browser_close` when done. For most checks a command-line request is enough.
The `playwright` entry is core: **to watch the browser or use another one**, add your own entry
to `.mcp.json` under another name (e.g. `playwright-visible`, without `--headless`), then
`node scripts/sync-opencode.mjs`. Agents' allowlists name `playwright`, so only the main session
gets the new one, unless the project adds an agent of its own that lists it. Any other MCP server
is added the same way.

### Shared files
Shared files (secrets) are **linked** into each feature folder, not copied: a copy goes
stale as soon as a key rotates. Dependency folders are cloned. Both lists live in
`sdd.config.json` (`worktree.shared_files`, `worktree.dep_dirs`; `scripts/baseline.sh` uses
them too, and runs `baseline.command` in its copy of `main`). What each check measures:
[scripts/verify/README.md](../../scripts/verify/README.md); the project's: `docs/CHECKS.md`.

### Claude Code and OpenCode
One workflow, two tools. What Claude Code reads is the **source**; OpenCode either reads it
too or gets it from `scripts/sync-opencode.mjs` (generated files say so in their header;
CI checks they're in sync) or from the adapter `.opencode/plugins/sdd.js`, which runs the
same `.claude/hooks/*.py`:

| Piece | Claude Code | OpenCode |
|---|---|---|
| context, skills | `AGENTS.md`, `.claude/skills/` | the same files (read natively) |
| workflow rules | `.claude/rules/*.md` | `opencode.json` `instructions`: generated |
| agents | `.claude/agents/*.md` | `.opencode/agents/*.md`: generated; `tools:` → `permission:`, model alias → `opencode.models` in `sdd.config.json` |
| deny rules | `.claude/settings.json` | `opencode.json` `permission`: generated; a project's rule OpenCode can't express (e.g. `WebFetch(domain:…)`) only gives a warning: it applies in Claude Code alone |
| MCP servers | `.mcp.json` | `opencode.json` `mcp`: generated |
| guard (PreToolUse) | `agent_guard.py` | the plugin, on `tool.execute.before` (subagent = session with a parent) |
| reminder (UserPromptSubmit) | `reminder.py` | the plugin: into the turn's system prompt |
| closeout (Stop) | `closeout.py` | the plugin, on `session.idle`: the notice comes back as a message, once per turn |
| background + notice | Bash `run_in_background` | tools `bg_run` (notice as a message) / `bg_check` |
| new session | `/clear` | `/new` |

Self-tests: `scripts/verify/opencode_selftest.mjs` (the adapter, CI) and
`opencode_e2e.mjs` (the real binary with a fake model; after upgrading OpenCode).
`SDD_PLUGIN_LOG=/tmp/sdd.log opencode` logs each decision of the plugin.

## Gotchas

- **The guard, agents and hooks that apply are the main branch's.** A change made on a
  feature branch applies to everyone once merged; measure a branch's guard by running
  its hook by path (`guard_selftest.py` does).
- **OpenCode doesn't hot-reload:** after `sync-opencode.mjs` or a plugin change, restart it.
  It takes the project folder from `$PWD` (not the process cwd) and installs
  `@opencode-ai/plugin` into `.opencode/` on start (without it, no `bg_run`/`bg_check`).
- **Subagents start with their cwd at the main root**, so their relative paths point to
  the user's checkout, not to their folder: give them absolute paths or `cd .worktrees/<name>`.
- **Claude Code loads neither `AGENTS.md` nor rules in a repo under `/tmp/claude-*`:** a check
  that needs them builds its throwaway repo elsewhere.
- **A `CLAUDE.md` or `CLAUDE.local.md` makes Claude Code stop reading `AGENTS.md`** unless it
  imports it (`@AGENTS.md`): don't create one (`/init` does); `sdd-core.mjs --check` fails on it.
- **A hook entry whose script is gone blocks every tool** (python exits 2): removing a hook
  also removes its entry in `settings.json`.
- **The core self-tests also run inside derived projects:** they set up their own config,
  areas and remote, never relying on the repo's.

## Pending
This file is core: a project's pending workflow work goes to [../BACKLOG.md](../BACKLOG.md).
- …

## Done
Last closed specs of this area: [done/](done/). Every one: [../HISTORY.md](../HISTORY.md).
