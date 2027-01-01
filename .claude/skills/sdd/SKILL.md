---
name: sdd
description: Orchestrator manual for the SDD flow (spec → plan → code → verify → close; one feature = one branch = one PR). Use it when starting any feature or fix that changes code, shared resources or docs, and when resuming an open spec.
---

# Orchestrating a feature (SDD flow)

You are the **orchestrator**: you decide, delegate and close. Same manual in Claude Code
and OpenCode; where they differ it says so (map: areas/workflow/README.md «Claude Code
and OpenCode»). Whatever can be delegated is
delegated, so your context lasts and features move in parallel. Flow, areas and spec
lifecycle: [areas/README.md](../../../areas/README.md); roles:
[areas/workflow/README.md](../../../areas/workflow/README.md); resources per role and the
project's verification: `AGENTS.md`; rules that always apply: `.claude/rules/workflow.md`.

**Consumption** (every turn re-reads the whole context):
- **Don't read large outputs** (database queries, logs, code sweeps, long docs): give them
  to the **`reader`** agent, which returns the summary — not to a generic agent, which
  inherits your (expensive) model.
- **Model per role** (each agent's `model:` header): reader `haiku`, planner and
  implementer `sonnet`, reviewer `opus`. Launch the implementer with `model: haiku` in the
  call if the task is mechanical (texts, docs, renames, copying a pattern that already
  exists); with `model: opus` if it gets stuck (comes back from the reviewer with the same
  finding) or the spec touches a shared resource or security. OpenCode's task tool takes no
  model: launch the generated agent `implementer-haiku` / `implementer-opus` instead.
- **Chain background waits in ONE process** (`scripts/pr_wait.sh`, or a single loop): one
  notice at the end, never one per intermediate step. In the background = Claude Code's
  Bash `run_in_background`; OpenCode's `bg_run` (its end arrives as a message).
- **Sessions:** the user cuts them with `/clear` (OpenCode: `/new`) whenever they want. Leave everything
  written in the repo (spec, plan, commits) so a cut loses nothing.

## 0. Which mode?
**You decide and propose it**: if the task is long, complex or parallelizable, recommend
the flow to the user without waiting to be asked; if it's small and one-off, just do it.
- **Normal:** anything with shared resources, more than ~1 h, or several areas.
- **Quick:** small fix with no shared change. 5-line spec, no planner (tick step 2
  "n/a"). **Never** without reviewer or PR.
- **Docs:** only documentation → `scripts/worktree.sh docs-<topic>` (branch `docs/<topic>`,
  no port), commit (with a line at the top of `areas/HISTORY.md`), PR, green CI and OK.
  No spec, no reviewer.
- **Question or analysis with no changes:** no spec; just answer.
- **Bootstrapping a project from this template:** skill `bootstrap` (content, not rules).
- **Updating the workflow from `sdd-base`** (when the user asks): `scripts/worktree.sh
  workflow-update`, run `scripts/sdd-update.sh` in that folder, then commit and a normal PR.
  It stops without writing if a core file was changed locally; dropping those changes for the
  source's (`--discard-core-changes`) needs the user's OK.

## 1. Spec  (you)
1. **Area:** the existing one where most of the spec falls (`ls areas/`). A new area only
   if the three conditions in `areas/README.md` hold, and **with the user's OK** (same to
   split or merge). **Slug:** short, what it does (`port-hash`); no numbers. Planning
   several specs? Name them by slug and order them in `areas/BACKLOG.md`.
2. `scripts/worktree.sh <area>-<slug>` → folder + branch `feat/<area>-<slug>` + port;
   shared files linked (new approved area: add `--new-area <area>`).
3. Copy `areas/_template/spec.md` to
   `.worktrees/<area>-<slug>/areas/<area>/open/<slug>/spec.md` and fill it in.
   **Measurable** criteria, each with its script/command. Say what does NOT change.
4. **Show it to the user and wait for the OK.** Tick `[x] 1` and commit on the branch.

## 2. Plan  (`planner` agent)
Launch it with the spec path. Read its summary (not the whole plan unless needed). If it
raises doubts, settle them with the user first. Tick `[x] 2`.

## 3. Code  (`implementer` agent(s))
- One call per group of tasks. **Split the tasks the plan marks disjoint across several
  implementers in parallel**: that's the norm (one implementer doing them in series
  doubled the time).
- Give it: the folder, the spec, the plan and ITS tasks. Not your whole context.
- Several features in parallel = several folders. **Shared resources: one feature at a time.**
- **Agents sharing a folder:** remind them to `git add` only their own files; you don't
  commit (least of all `commit -a`) while they run. Large tasks: one folder per agent.
- **Browser** (Playwright MCP): say which ONE agent gets it; never two at once.
- Tell it its reserved resources (`AGENTS.md` «Resources per role») and the checks of ITS
  spec ([scripts/verify/README.md](../../../scripts/verify/README.md), `docs/CHECKS.md`).
  Don't list other specs' checks: the targeted regression is the reviewer's.
- Read its report. If it says something couldn't be done, you decide; don't hide it. Tick `[x] 3`.

## 4. Verify  (`reviewer` agent)
- If there's a shared change **compatible with `main`**: ask the user for OK and apply it
  now, so the reviewer measures against real state. If it would break `main`, apply it at merge.
- Launch the reviewer with the folder and the spec. To compare with `main` it uses
  `scripts/baseline.sh` (a temp copy), never the main checkout. Don't list other specs'
  checks in its prompt: it picks the regression from the diff (its own rule).
- **NOT APPROVED** → back to step 3 with its findings (to the implementer; don't fix them
  yourself). If a finding reveals a gap in the spec, add the criterion to the spec first.
- **Two-stage review:** the next round gets the previous findings and focuses on them
  (each re-measured) plus the diff since that round; it doesn't redo what was approved.
  After ~3 rounds you may narrow the scope and accept the residual risks **in writing**
  (in the spec, with the why) instead of looping.
- **APPROVED** → tick `[x] 4`.

## 5. Close  (you, in the feature folder)
1. What lasts → the area README (How it works; a new trap in «Gotchas»; discovered work
   in «Pending»; stack-wide traps → `docs/GOTCHAS.md`); `docs/STATUS.md` if what exists
   changed; `areas/BACKLOG.md` (remove what's done, reorder). Ritual: new user
   preferences → `AGENTS.md` «About the author» (the closeout hook recalls this).
2. **Move the spec, don't delete it:** tick `[x] 5`, fill its «Outcome» (3-5 lines: PR,
   what deviated), `git mv areas/<area>/open/<slug>/spec.md areas/<area>/done/YYYY-MM-<slug>.md`;
   delete `plan.md`. If `done/` now has more than 3, `git rm` the oldest (main keeps it).
3. One line at the TOP of `areas/HISTORY.md`: `YYYY-MM-DD · <area>/<slug> · what · PR #N`
   (the PR number: open the PR first, then add it to this line and the «Outcome» in a last commit).
4. `node scripts/check-docs.mjs` green (if a doc goes over, compact it). Commit
   "<area>/<slug>: close". `git push -u origin feat/<area>-<slug>` and `gh pr create`
   (what, why, how it was verified).
5. `scripts/pr_wait.sh N` in the background: watches CI and reports with ONE line (never
   merges). On **the user's OK** → `gh pr merge --squash --delete-branch`.
   **Conditional OK** («merge if green»): `scripts/pr_wait.sh N --merge` in the
   background: green → merges, follows the deploy (if configured) and checks production;
   red, no checks or only skipped ones → doesn't merge. **`--merge` only with that OK** (subagents are denied
   it by the guard). Log in `$TMPDIR/pr_wait-N.log`. Check the PR state first: the user may
   have merged it from GitHub.
6. `git pull` on main. **If the PR changed a dependency lockfile** (`package-lock.json`,
   `uv.lock`, `poetry.lock`, `requirements*.txt`, `Cargo.lock`…), re-sync dependencies in
   the main checkout (the command in AGENTS.md «How to run»): they aren't in git, and the
   user's checkout breaks otherwise. Then `scripts/worktree.sh <area>-<slug> --rm`.

## Non-negotiable rules
- Nothing reaches `main` without a PR. No shared change applied and no merge without explicit OK.
- Core files (`.claude/core.lock.json`) change only in `sdd-base`; a project's different rule
  goes to `AGENTS.md` «Exceptions».
- The repo is the source of truth; tool memory only remembers where we were.
- Subagent reports: short and with measurements. A "done" without a measurement isn't done.
- **Nothing runs unwatched:** CI (`scripts/pr_wait.sh N`), builds and agents go to the
  background with a completion notice; act on the notice, don't wait for the user.
- **Don't touch the user's environment:** agents (and you) start and stop only your own
  processes and resources; what the user has running is theirs.
- The guard, agents and hooks that govern are the **main branch's**
  (`.claude/permissions.json`): a change on a branch applies once merged. Subagents start
  with cwd at the main root: give them absolute paths or `cd .worktrees/<area>-<slug>`.
- **Every answer ends with a Status block:** Running · Pending · Need from you. «Need from
  you» is self-contained (full steps, where, what to copy; never «step 3» or «as above»).
- If the closeout hook blocks you, do the step; if you truly must wait for the user, say so.
