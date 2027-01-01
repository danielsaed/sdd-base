# workflow/fixed-core · Fixed rules out of AGENTS.md, locked and updatable

<!-- The closeout hook reads this list. Tick [x] each step as you finish it, in order. -->
- [x] 1 spec approved by the user
- [x] 2 plan (planner; in quick mode tick it as "n/a")
- [x] 3 code (implementer, commits on feat/<area>-<slug>)
- [x] 4 verified (reviewer: all criteria green; shared change applied with OK if compatible)
- [x] 5 close: area README + STATUS + BACKLOG + HISTORY; this spec → done/ with Outcome, delete plan.md → PR (merged with OK)

**Mode:** normal   **Shared change:** no   **Branch:** feat/workflow-fixed-core

## Why
`AGENTS.md` mixes the workflow's rules with the project's facts, and agents must edit it to
do their job (the close ritual even sends new preferences there). Nothing notices a deleted
rule: CI only counts lines, and the guard's file rules skip the main session and the
feature folders. 9 core files also hold per-project values or TODOs, and a project created
from the template never gets its later improvements. Result: 3 projects, 3 workflows.

## What changes
Two kinds of file, never mixed. **Core**: the same in every project, changed only in
`sdd-base`. **Project**: agents edit it freely.

| | Core (locked) | Project |
|---|---|---|
| Rules / facts | `.claude/rules/workflow.md` (new) | `AGENTS.md`: what it is, author and preferences, stack, layout, how to run, verification commands, resources per role, exceptions |
| Settings | — | `sdd.config.json` (new): every value of today's `CUSTOMIZE PER PROJECT` blocks |
| Workflow | `.claude/hooks`, `agents`, `permissions.json`, skills `sdd` + `bootstrap`, `.opencode/plugins`, template `scripts/`, `areas/README.md`, `areas/_template/`, `areas/workflow/README.md`, `.github/workflows/sdd.yml` (new) | the rest of `areas/` and `docs/` (with the project's own checks, today in `scripts/verify/README.md`), `README.md`, `ci.yml` (own jobs), any NEW agent, skill, rule or script |
| Shared | `settings.json`, `.mcp.json`, `.gitignore`: the core's entries must be there | the project may add its own entries |

1. **Loading.** Claude Code loads `.claude/rules/*.md` by itself; OpenCode gets it through
   `instructions` in `opencode.json` (written by `sync-opencode.mjs`). `AGENTS.md` keeps
   one line pointing to the rules, for other editors.
2. **Lock.** `.claude/core.lock.json` lists the core files with their fingerprints and one
   short **core id**: two projects showing the same id run the same rules.
   `scripts/sdd-core.mjs --check` (CI) fails on a core file changed or missing, a shared
   entry removed, or the `AGENTS.md` line gone, and says which. `--write` renews the lock
   and refuses to run outside `sdd-base` (told apart by the `origin` remote).
3. **Guard.** Outside `sdd-base`, writing or deleting a core file is blocked for
   EVERYONE, main session and feature folders included; the message says where to go
   (`sdd-base`, or an exception in `AGENTS.md`). `sdd.config.json` can only ADD denials to
   the guard, and subagents can't edit it.
4. **Update.** `scripts/sdd-update.sh`, run in a feature folder, brings the core from
   `sdd-base`'s `main`: replaces core files, deletes the ones the core dropped, adds missing
   shared entries, runs the sync and the self-tests, prints a summary. It never writes a
   project file, and stops before writing if a core file was changed locally. It ends in a
   normal PR.
5. **Start.** Skill `bootstrap`: asks what the project is, for whom, stack, how it runs and
   is checked, language; then fills only project files and proposes the first areas (user
   OK). Until it's done, the reminder says so on every message.

**Exceptions:** a project that needs a different rule writes it in `AGENTS.md`
«Exceptions», with its why. They change how agents work, never the guard, the lock or the
OKs the user gives.

**Does NOT change:** the flow, its steps and OKs, roles, models, today's permissions, how
areas and specs work, or what either tool can do.

## Already measured (2026-12-31, both tools against a local fake model)
- Claude Code 2.1.358 (`claude -p`): the rules file reached the main session and a subagent
  with `AGENTS.md` full, empty and deleted.
- OpenCode 1.19.5 with `instructions`: it reached the main session, reader and reviewer; the
  existing e2e stayed green.
- Trap: Claude Code loads neither `AGENTS.md` nor rules in a repo under `/tmp/claude-*`.

## Acceptance criteria
- [x] No rule is lost: each rule in today's `AGENTS.md` is in the rules file or, if it's a
      project fact, in `AGENTS.md` → reviewer's table, old line → new home
- [x] No core file holds a `CUSTOMIZE PER PROJECT` block or a project `TODO`; changing a
      value in `sdd.config.json` changes the script that uses it → `sdd-core.mjs --check` +
      `scripts/test-hooks.sh`
- [x] With `AGENTS.md` emptied, the rules reach the main session and a subagent in both tools
      → `scripts/verify/opencode_e2e.mjs` (extended) and `scripts/verify/claude_e2e.mjs` (new);
      not in CI: they need the real binaries
- [x] In a throwaway derived project, `--check` fails, naming the file, for each of: a rule
      edited, a hook deleted, a deny entry removed, the `AGENTS.md` line removed; and passes
      after editing every project file and adding an agent → `scripts/verify/core_selftest.sh` (CI)
- [x] There, Edit, Write, `sed -i`, `>` and `rm` on a core file are blocked for the main
      session and an implementer, at the root and in a feature folder; the same on project
      files pass; in `sdd-base`, feature folders stay editable →
      `scripts/verify/guard_selftest.py` (mutation per rule, CI)
- [x] OpenCode blocks the same through the plugin → `scripts/verify/opencode_selftest.mjs`
- [x] Update from an older core: ends with the new id, project files byte-identical, a
      dropped core file gone; with a core file changed locally it stops and writes nothing
      → `core_selftest.sh`
- [x] Two derived projects with different `AGENTS.md`, config and areas show the same core
      id → `core_selftest.sh`
- [x] After a bootstrap run on a sample project: no `TODO` left in `AGENTS.md`, `--check`
      green, the reminder's notice gone and still ≤ 600 characters → reviewer + `test-hooks.sh`
- [x] Context loaded at start (rules + `AGENTS.md` template) ≤ today's 120 lines + 15%;
      limits: rules 100, `AGENTS.md` 150 → `scripts/check-docs.mjs`
- [x] (review 1) `--check` fails on what switches the rules off without touching a core file:
      `disableAllHooks`, a core hook entry altered in any field, `claudeMdExcludes` hitting the
      rules, a `CLAUDE.md` that hides `AGENTS.md`, the rules line inside a comment → `core_selftest.sh`
- [x] (review 1) A project's own deny entry never breaks the sync; a committed core change has a
      documented way back that keeps the project's work → `core_selftest.sh`
- [ ] CI green, all existing self-tests included → `scripts/pr_wait.sh N`

## Out of scope
- Moving projects that already exist onto the locked core (one spec per project).
- Updating automatically: the user decides when each project updates.
- Making agents answer identically: this keeps the rules equal, not each decision.
- An agent evading the guard on purpose (as in `accepted_risks`). A script that rewrites a
  core file does get past the guard: CI catches it.
- Making the CI check mandatory on GitHub (a setting of each repo, done by the user; private
  repos need a paid plan). Without it, `pr_wait.sh --merge` still refuses a red PR.

## Residual risks accepted (review 2)
Each takes an unusual edit, and the rules still load or CI still catches the result:
- `--check` passes with `@AGENTS.md` inside an indented code block, `<details>` or multi-line
  inline code, and fails on an indirect import or some excludes that are harmless (its message
  says what to write instead).
- A later `!.env*` or `!.env.local` in `.gitignore` isn't noticed (only the exact `!line` is).
- Guard: `cp -rT` onto a core folder, or a core file placed in the source by the same command,
  pass; CI catches both.
- (review 3) `--check` passes with a code fence left unclosed above `@AGENTS.md` in a `CLAUDE.md`,
  and fails with an unclosed `<!--` inside a code block above the rules line (move the line up).

## Outcome
PR #PENDING. Approved on the third review. Deviations from the spec:
- `--check` also covers what switches the rules off without touching a core file (hooks disabled
  or altered, rules excluded, a `CLAUDE.md` hiding `AGENTS.md`), and `sdd-update.sh` gained
  `--discard-core-changes` to recover from a committed core change.
- Shared entries are compared by value, so the pinned Playwright version reaches every project.
- Found on the way: an internal error in the guard let everything through; now it blocks subagents.
- Not tested: an update downloaded from GitHub (needs this on `main`), macOS, and the bootstrap
  as a full run with its branch and PR (its steps were followed by hand in a copy).
