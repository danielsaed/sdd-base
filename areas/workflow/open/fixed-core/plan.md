# workflow/fixed-core · Plan

<!-- Written by the planner. Short: a task list, not an essay. Deleted at close. -->

## Tasks
One task = one commit. All in `.worktrees/workflow-fixed-core` (absolute paths, `git add`
only your files). **1 first. Then 2, 3, 4, 5, 6 in parallel (disjoint files). 7 last.**
The contracts (C1-C9, below) are fixed: implementers code against them, not against each
other's unfinished files. A self-test that copies the working tree may see another agent's
half-done file: a task's own test must pass; the full run is task 7's.

| # | Task | Files | Parallel with |
|---|---|---|---|
| 1 | Config loader + "am I the base?" + config file; `MAIN_BRANCH` moves there (C1, C3) | new `.claude/hooks/sdd_config.py`, new `sdd.config.json`, `.claude/hooks/sdd_state.py` | none (blocks all) |
| 2 | Scripts read the config; `instructions` for OpenCode; new limits; reminder notice; hermetic tests (C1, C7) | `scripts/worktree.sh`, `baseline.sh`, `setup.sh`, `pr_wait.sh`, `check-docs.mjs`, `sync-opencode.mjs`, `test-hooks.sh`, `scripts/verify/pr_wait_selftest.sh`, `.claude/hooks/reminder.py` | 3 4 5 6 |
| 3 | Guard: core rule, config rule, add-only config (C4, C5) | `.claude/hooks/agent_guard.py`, `.claude/permissions.json`, `scripts/verify/guard_selftest.py`, `scripts/verify/opencode_selftest.mjs` | 2 4 5 6 |
| 4 | Rules file, slim `AGENTS.md`, skills, texts (C9) | new `.claude/rules/workflow.md`, `AGENTS.md`, new `.claude/skills/bootstrap/SKILL.md`, `.claude/skills/sdd/SKILL.md`, `.claude/agents/*.md`, `areas/README.md`, `areas/_template/*.md`, `areas/workflow/README.md`, `scripts/verify/README.md`, new `docs/CHECKS.md`, `README.md` | 2 3 5 6 |
| 5 | Lock, check, update (C2, C6) | new `scripts/sdd-core.mjs`, `scripts/sdd-update.sh`, `scripts/verify/core_selftest.sh` | 2 3 4 6 |
| 6 | Real-binary checks | new `scripts/verify/claude_e2e.mjs`, `scripts/verify/opencode_e2e.mjs` | 2 3 4 5 |
| 7 | Integrate: CI split, regenerate, lock, full run, STATUS | new `.github/workflows/sdd.yml`, `.github/workflows/ci.yml`, `opencode.json`, `.opencode/agents/*`, new `.claude/core.lock.json`, `docs/STATUS.md` | none (last) |

- Task 2 and 4 do **not** run or commit `sync-opencode.mjs` output; task 7 does.
- Task 7, in order: `node scripts/sync-opencode.mjs` → `node scripts/sdd-core.mjs --write` →
  every command under Verification. Any later fix to a core file repeats `--write`.
- `sdd.yml`: keeps the job id `workflow` and today's steps of `ci.yml`, plus
  `node scripts/sdd-core.mjs --check` and `bash scripts/verify/core_selftest.sh`.
  `ci.yml` keeps the triggers and one placeholder job `project` (a workflow needs a job).

## Decisions of the orchestrator (planner's doubts)
1. `scripts/verify/README.md` is core; a project's own checks live in `docs/CHECKS.md`.
2. An agent's `model:` for Claude Code is core: same models in every project (OpenCode's
   provider names stay in the config). A different need = a change in sdd-base.
3. Shared entries are checked by VALUE, `.mcp.json` servers included (see C2, C6).
4. The example `terraform|kubectl` rule and the example protected name stay locked: they only deny.

## Contracts

### C1 · `sdd.config.json` (project file; template values = today's)
```json
{
  "main_branch": "main",
  "worktree": { "shared_files": [".env"], "dep_dirs": ["node_modules"], "base_port": 3100 },
  "baseline": { "command": "" },
  "setup": { "playwright_browser": "chromium" },
  "pr_wait": { "deploy": "none", "deploy_paths": "", "check": "", "version_cmd": "" },
  "opencode": {
    "models": { "haiku": "anthropic/claude-haiku-5-5", "sonnet": "anthropic/claude-sonnet-5-5", "opus": "anthropic/claude-opus-5-5" },
    "variants": { "implementer": ["haiku", "opus"] }
  },
  "docs": { "default_limit": 200, "limits": {} },
  "guard": { "protected": [], "commands": [], "never_edit": [] }
}
```
`.claude/hooks/sdd_config.py` is the ONLY reader and the only home of the defaults:
```python
SOURCE = "danielsaed/sdd-base"
class ConfigError(Exception): ...
def load(root, path=None) -> dict   # DEFAULTS deep-merged; lists replace; unknown keys ignored.
                                    # Missing file/key -> default. Bad JSON or wrong type -> ConfigError.
                                    # env SDD_MAIN_BRANCH overrides main_branch.
def repo_of(url) -> str             # "owner/repo" lowercase, or ""
def is_base(root) -> bool
# CLI: python3 .claude/hooks/sdd_config.py [--root DIR] json | get a.b.c | is-base
#   get: scalar as is; list = one per line; object = JSON. Broken config: stderr + exit 2.
#   is-base: exit 0 yes, 1 no. --root defaults to the script's repo.
```
- **node** (`check-docs.mjs`, `sync-opencode.mjs`, `sdd-core.mjs`): `execFileSync("python3", [sdd_config.py, "--root", ROOT, "json"])`.
- **bash**: `v="$(python3 "$here/.claude/hooks/sdd_config.py" get x)"` as its own statement
  (so `set -e` sees the failure); lists with `while IFS= read -r` skipping empty lines,
  expanded as `${a[@]+"${a[@]}"}` (no `mapfile`: macOS bash 3.2).
- Root is the script's own repo, as today (`worktree.sh`: its `dirname/..`; `baseline.sh`: `$here`).
- `baseline.command`: `(cd "$dir" && bash -c "$cmd" baseline "$dir")`; `""` = nothing.
- `pr_wait.sh`: `PR_WAIT_X="${PR_WAIT_X-$(cfg pr_wait.x)}"` (`-`, not `:-`: a set env wins even
  if empty, and python isn't called), after its `cd`. Timeouts stay env-only.
- `sync-opencode.mjs`: `MODELS`/`VARIANTS` from config; `merged.instructions` =
  unique `[".claude/rules/*.md", ...(cfg.instructions ?? [])]`.
- `check-docs.mjs`: core `LIMITS` stay, plus `.claude/rules/workflow.md: 100`; then
  `docs.limits` adds/overrides; `docs.default_limit`. Only if `is-base`: also fail when
  rules + `AGENTS.md` > 138 lines.
- `sdd_state.py`: `MAIN_BRANCH` from `sdd_config.load(ROOT-of-HERE)["main_branch"]`,
  `"main"` on `ConfigError`. Nobody parses `worktree.sh` any more.

### C2 · `.claude/core.lock.json` and the ONE list of core files
The list is `CORE_FILES` in `scripts/sdd-core.mjs`, explicit paths (no globs: a new agent,
skill, rule or script is the project's). Only `--write` reads it; everything else (guard,
`--check`, update) reads the lock's `files` keys.
```
.claude/rules/workflow.md  .claude/permissions.json  .opencode/plugins/sdd.js
.claude/hooks/{agent_guard,closeout,reminder,sdd_config,sdd_state}.py
.claude/agents/{implementer,planner,reader,reviewer}.md
.claude/skills/{sdd,bootstrap}/SKILL.md
scripts/{worktree,baseline,setup,pr_wait,test-hooks,sdd-update}.sh  scripts/{check-docs,sync-opencode,sdd-core}.mjs
scripts/verify/{README.md,guard_selftest.py,opencode_selftest.mjs,opencode_e2e.mjs,claude_e2e.mjs,pr_wait_selftest.sh,core_selftest.sh}
areas/README.md  areas/_template/{README,spec,plan}.md  areas/workflow/README.md  .github/workflows/sdd.yml
```
```json
{
  "why": "GENERATED by scripts/sdd-core.mjs --write in sdd-base. Don't edit.",
  "source": "danielsaed/sdd-base",
  "core_id": "<12 hex>",
  "files": { ".claude/hooks/agent_guard.py": "<sha256 hex>" },
  "shared": {
    ".claude/settings.json": { "deny": ["Read(./.env)"], "hooks": [ { "event": "PreToolUse", "matcher": "Bash|Edit|Write|MultiEdit|NotebookEdit", "command": "python3 \"$CLAUDE_PROJECT_DIR/.claude/hooks/agent_guard.py\"" } ] },
    ".mcp.json": { "servers": { "playwright": { "command": "npx", "args": ["…"] } } },
    ".gitignore": { "lines": [".env"] }
  },
  "agents_line": "> **Workflow rules:** [.claude/rules/workflow.md](.claude/rules/workflow.md) (read before any task; Claude Code and OpenCode load it by themselves)."
}
```
- `--write` takes `shared` from the base's own three files (all deny rules, all hooks, all
  servers with their full value, all non-comment `.gitignore` lines). `matcher` omitted when absent.
- Hashes: sha256 of the content with CRLF → LF. Keys sorted.
- `core_id` = first 12 hex of sha256 of (`"path hash\n"` per file, sorted) + JSON of
  `shared` + `agents_line`. The lock never lists or hashes itself.
- `.opencode/agents/*` and `opencode.json` depend on the project's models: **not in the
  lock, not in the core rule**; `sync-opencode.mjs --check` covers them (and the existing
  subagent rules `guard-files-*`).
- `areas/workflow/{open,done}`, `HISTORY`, `BACKLOG`, `docs/`, `README.md`, `AGENTS.md`,
  `sdd.config.json`, `ci.yml` are not core, so an update can't copy them.

### C3 · Am I sdd-base?
`repo_of(git -C root remote get-url origin)`: strip trailing `/`, then `.git`; split on `/`
and `:`; last two segments, lowercase. `is_base` = it equals `SOURCE`. Covers https, ssh,
`git@host:o/r`, proxy URLs ending in `owner/repo`.
**No remote, not a repo, or git fails → NOT the base (locked).** Why: a project made by
copying or `git init` must not be unlocked by accident; whoever maintains sdd-base always
has an origin. A fork counts as derived. Guard, reminder and `sdd-core.mjs` all use this
function. Tests give their throwaway repos an explicit origin, or the guard flag `--base`.

### C4 · Guard: core rule (everyone, main session included)
```python
def core_files(root) -> set | None        # lock "files" keys + ".claude/core.lock.json"
def project_rel(abs_path, root) -> str    # relative to root / main_checkout(root), ".worktrees/<n>/" stripped; "" outside
def written(c: Cmd) -> list[(path, kind)] # what a simple command writes or deletes
def core_write(d, root) -> str | None     # reason, or None
def decide(d, perms, root, main_rule=True, base=None)   # base None = is_base(root)
# flags (self-test only): --base yes|no   --config PATH
```
Order in `decide`: main-checkout rule → **core rule if not base** → return for the main
session → `perms is None` → config rule (C5) → today's rules. No lock file → only the lock
path is protected (project not migrated; CI says so). Invalid lock → everything under
`.claude/` is protected.

- Edit/Write/MultiEdit/NotebookEdit: `project_rel(realpath)` in the set (exact file).
- Bash (reuse `commands()`, so `cd`, `bash -c`, variables work), blocked when:

| Writer | Path judged |
|---|---|
| `>` `>>` `>|` `&>` | target |
| `sed -i`/`--in-place`, `perl|ruby -i` | file arguments (never without `-i`) |
| `tee`, `truncate`, `touch`, `dd of=` | targets |
| `rm`, `unlink`, `shred`, `mv` (source and dest), `git rm`, `git mv` | the path; a **folder holding a core file** counts; wildcards matched against the set |
| `cp`, `ln`, `install`, `rsync` | destination only (last arg or `-t`); if a folder: `dest/basename(src)`; recursive into a folder holding core counts |
| `git checkout <rev> -- p`, `git restore --source <rev> p` | `p`, when `<rev>` isn't `HEAD`, the main branch or `origin/<main>` |

Pass: reads (`cat`, `grep`, `sed -n`, `diff`, `cp core /tmp/x`), `git add/commit/merge/pull/
switch/stash`, `git checkout -- f` and `git restore f` (the remedy), removing a whole
`.worktrees/<name>` (empty rel), `scripts/sdd-update.sh`, paths outside the project,
unreadable paths/commands for the main session. `chmod` isn't judged (content unchanged).
Reason text: `«<rel>» is a core file, locked in this project. Change it in sdd-base
(danielsaed/sdd-base) and bring it with scripts/sdd-update.sh; if only this project needs a
different rule, write it in AGENTS.md «Exceptions».`
New accepted risks (in `permissions.json`): inline code, `find -delete`, `xargs rm`,
`git apply`, changing `origin`.

### C5 · Guard: config and permissions
- `load(path, cfg)`: `protected` = core regex `|` each `cfg.guard.protected`;
  `commands` / `never_edit` = core + config's (same schema; ids prefixed `config:`). Config
  can't touch `roles` or `accepted_risks`: append-only, so it only adds denials. Invalid
  config or regex → `None` → every subagent denied, message naming `sdd.config.json`.
- `git-main`: `"any": ["main|{main_branch}"]` (`re.escape`): `main` stays denied, the
  configured name is added.
- **Subagents can't write `sdd.config.json`**, root or feature folder: same engine as C4
  with `{"sdd.config.json"}` (Edit tools and Bash), active also in sdd-base.
- **Keep `guard-files-write` and `guard-files-redirect`**: not redundant. The core rule is off
  in sdd-base and doesn't cover `settings.json`, `.mcp.json`, `opencode.json`, generated or
  project-added agents. Only extend both regexes with `rules/|core\.lock\.json$`.
  Nothing else in today's permissions changes.
- `permissions.json` `why`/`protected_why`: drop `CUSTOMIZE PER PROJECT`, point to `sdd.config.json`.
- `guard_selftest.py`: per-role cases run with `--base yes --config <temp {}>` (so they're
  hermetic and `guard-files-*` keep their mutation). New section with a throwaway **derived**
  repo (fixture lock: a few keys; origin `.../x/proj`) and a **base** one: each table row
  blocked for main and implementer, at root and `.worktrees/x/`; the same on project files
  passes; base: feature folder editable; no remote = locked. Mutation: rule removed,
  always-base, worktree prefix not stripped, and each writer row removed → a case changes.
- `opencode_selftest.mjs`: write `{}` config, fixture lock and derived origin in `T`; main
  session `edit`, `apply_patch`, `bash sed -i` on a core file blocked, project file passes;
  base origin → passes. The existing `MUTANTS` stay.

### C6 · `sdd-core.mjs` and `sdd-update.sh`
```
node scripts/sdd-core.mjs --check | --write | --id | --apply <sourceDir> [--root DIR]
scripts/sdd-update.sh [--from <dir|git-url>] [--no-tests]
```
- `--check` (base and derived): every lock file exists and matches; `core_id` recomputes;
  shared entries present; `agents_line` is a line of `AGENTS.md`. Names each failure; exit 1;
  missing/invalid lock exit 2. If base, also: lock keys == `CORE_FILES`, and no core file has
  `CUSTOMIZE PER PROJECT`, `TODO:` or a backticked TODO (build those strings so the checker
  doesn't match itself).
- `--write`: exit 2 outside the base.
- `sdd-update.sh`: whole body in `main() { … }; main "$@"; exit` (it replaces itself).
  Refuses in the base or in the main checkout. Source: default
  `https://github.com/<lock.source>`, `git clone --depth 1 --branch main` into `mktemp -d`,
  `trap … EXIT` removes it; `--from <dir>` is read in place (tests). Then runs the
  **source's** `sdd-core.mjs --apply <src> --root <here>`.
- `--apply`: **preflight, writes nothing if it fails**: source passes its own hashes; each
  local core file matches the local lock (or already the new one), missing = changed; a new
  core path that exists locally with other content = collision; files to be written (core +
  the 3 shared) have no uncommitted changes. Then: replace files via temp file + `rename`
  (keep exec bit); delete those the core dropped; add missing shared entries (`.mcp.json`: the core's
  servers are compared and replaced BY VALUE, so a new pinned version reaches every project;
  the project's own servers stay); remove **hook entries the old lock required
  and the new one doesn't** (a hook pointing to a deleted `.py` makes python exit 2, which
  blocks every tool); write the source lock. Never writes `AGENTS.md`/config: if
  `agents_line` changed, print it.
- Then (unless `--no-tests`): `sync-opencode.mjs`, `--check`, `test-hooks.sh`,
  `pr_wait_selftest.sh`, `opencode_selftest.mjs`. Summary: old → new id, updated / added /
  removed, shared entries, failures (exit 1; files stay, the PR isn't ready).
- `core_selftest.sh`: from the working tree build a **base** copy (origin sdd-base, `--write`
  there, never trusting the committed lock) and a **derived** copy under `~/.cache` or
  `$TMPDIR` with explicit git identity. Cases: criteria 4, 7, 8; `--write` refused in
  derived; `repo_of` URL forms and no remote; "older core" = derived whose lock and files
  are an older variant including one extra file the new core drops; project files compared
  byte for byte; local core change → exit 1 and `git status` clean. It must work when run
  inside a derived project (ignore its areas, config, docs).

### C7 · Reminder and hermetic tests
- Notice when **not base** and `AGENTS.md` is missing or matches ``TODO:|`TODO` ``:
  `· ⚠ Not bootstrapped (TODOs in AGENTS.md): run skill bootstrap.` A state line, never
  trimmed. To stay ≤ 600, shorten the header (keep the prefix `[SDD reminder`; the plugin
  self-test matches it) and the two fixed lines.
- `test-hooks.sh`, in `T`: remove the project's areas (keep `_template`, `workflow/README.md`),
  every `open/` and `done/`; write `sdd.config.json` `{}` and a template-like `AGENTS.md`
  with a `TODO:`; port base from the config. Cases: notice shown with no remote, gone without
  TODO, never with the base origin; ≤ 600 with notice + 1 spec + 1 PR + main off; a config
  with another `base_port`, `shared_files`, `dep_dirs`, `main_branch` changes what
  `worktree.sh` does; `baseline.command` runs.
- `pr_wait_selftest.sh`: export the four `PR_WAIT_*` neutral at the top and re-export them
  where it now `unset`s (lines 135, 179), so a project's config can't leak into it (its
  mutant copy of the script has no loader next to it either).

### C8 · e2e
- `claude_e2e.mjs`: throwaway repo under `~/.cache` (**never `/tmp/claude-*`**, where Claude
  Code loads no rules), `AGENTS.md` emptied, clean `HOME`, local fake Anthropic server,
  `ANTHROPIC_BASE_URL` + dummy `ANTHROPIC_API_KEY`, `claude -p`. Assert a phrase of
  `workflow.md` in the main request and in a subagent's. Exit 2 if `claude` is missing.
- `opencode_e2e.mjs`: empty `AGENTS.md` in `T`; assert the same phrase in main, reader and
  reviewer `sys`; move `T` to `~/.cache` too.

### C9 · Texts (task 4)
`workflow.md` ≤ 82 lines and `AGENTS.md` ≤ 56 (sum ≤ 138). `workflow.md` starts with a
heading and holds the phrase `one branch = one PR` (the e2e marker). New `AGENTS.md`:
title, what it is for, `agents_line` **verbatim**, template notice (2 lines: run skill
`bootstrap`), What it is, About the author (language, preferences), Stack, Repo layout
(project folders), How to run, Verification (items 1-4), Resources per role (table),
Project docs, Exceptions (each with its why; they never change the guard, lock or OKs).
Keep `TODO:` / backticked TODO only in this file as placeholders; no core file uses them.

| Today's `AGENTS.md` lines | New home |
|---|---|
| 1 title; 3-6 entry point, 150 limit | `AGENTS.md` |
| 4-5 context lives in the repo, not tool memory; no dated entries | `workflow.md` «Docs» |
| 8-13 template notice | `AGENTS.md` short notice; "bootstrap changes only project files" → `workflow.md` + skill `bootstrap` |
| 15-19 what it is, author, language | `AGENTS.md` |
| 20-24 Status block, watched waits, self-contained | `workflow.md` «Answers» |
| 26-28 stack | `AGENTS.md` |
| 30-40 core layout | `workflow.md` «Where things live» (compact) |
| 41 your source folders | `AGENTS.md` «Repo layout» |
| 44-53 flow, one spec = one branch = one PR, 5 steps | `workflow.md` «Flow» |
| 55-59 hard rules (shared, PR, area OK, main checkout) | `workflow.md` «Hard rules» |
| 60-65 skill `sdd`, hooks, `reader`, one wait, `/clear`, ritual | `workflow.md` (preferences → `AGENTS.md` «About the author») |
| 67-73 two tools, sources, sync, setup | `workflow.md` |
| 75-76 read area README + GOTCHAS first | `workflow.md` |
| 78-81 how to run | `AGENTS.md` |
| 83-88 verification heading, type/lint/test/build | `AGENTS.md` «Verification» |
| 89-95 served output, tests + mutation, check-docs, sync/selftest | `workflow.md` «Always, besides the project's list» |
| 97-101, 117-120 one fact one home, limits, same PR, header, delete stale | `workflow.md` «Docs» |
| 102-106, 108-115 doc map (core rows) | `workflow.md` «Docs» |
| 107 project docs row | `AGENTS.md` «Project docs» (+ `docs/CHECKS.md`) |

Other texts:
- `scripts/verify/README.md` (core): its «TODO: your project's checks» moves to `docs/CHECKS.md`
  (with «Answers / Update when»); add entries for `sdd-core.mjs`, `sdd-update.sh`,
  `core_selftest.sh`, `claude_e2e.mjs`. `reader.md`/planner point to `docs/CHECKS.md` for project checks.
- `areas/workflow/README.md` (core): «Resources per role» keeps the rule and links to
  `AGENTS.md`'s table; «Pending» says a project's pending workflow work goes to `BACKLOG.md`;
  document core/project/shared, lock, update, new guard rules; line 35-36 `MAIN_BRANCH` → config.
- Skill `bootstrap`: asks what, for whom, stack, run/check, language; writes only project
  files (`AGENTS.md`, `sdd.config.json`, `docs/`, `README.md`, `ci.yml`, `HISTORY`,
  `BACKLOG`, `STATUS`, removes sdd-base's `areas/workflow/{open,done}` leftovers); proposes
  areas and waits for OK; ends with `sdd-core.mjs --check`.
- Skill `sdd`: bootstrapping line → skill `bootstrap`; add `sdd-update.sh` (run in a feature folder, ends in a PR).
- `README.md`: getting started = `bootstrap` + `sdd.config.json`; core vs project; update.

## Shared resources
None (no DB or infra). Dependents: every hook, script and both tools read the changed files.
The guard that applies while implementing is `main`'s, so feature-folder edits are not
affected; the new rules apply only after merge. Permissions: additive only (core rule,
config rule, `git-main` alternative, two regex extensions).

## Risks
- Area Gotchas: «The guard, agents and hooks that apply are the main branch's» (measure by
  path), «OpenCode doesn't hot-reload», «Subagents start with their cwd at the main root».
- `docs/GOTCHAS.md`: «A test that SKIPS a case it can't set up lies» (e2e exit 2, never green).
- The core self-tests now also run inside derived projects with their own areas, config and
  remote: any that isn't hermetic fails there (C5, C6, C7).
- A false positive in the core rule blocks the main session itself: cover the «Pass» list.
- The 138-line budget is tight; compact wording, don't drop a rule.

## Verification
| Criterion | Command |
|---|---|
| No rule lost | reviewer walks the table in C9 against `git diff main -- AGENTS.md` |
| No CUSTOMIZE/TODO in core; config drives scripts | `node scripts/sdd-core.mjs --check` · `bash scripts/test-hooks.sh` |
| Rules reach main + subagent with `AGENTS.md` empty | `node scripts/verify/opencode_e2e.mjs` · `node scripts/verify/claude_e2e.mjs` (real binaries, not CI) |
| `--check` failures and passes; update; same id | `bash scripts/verify/core_selftest.sh` |
| Core writes blocked / project passes / base editable | `python3 scripts/verify/guard_selftest.py` |
| OpenCode blocks the same | `node scripts/verify/opencode_selftest.mjs` |
| Bootstrap on a sample project | reviewer runs the skill's steps in a copy (by hand: a skill isn't script-testable) + `test-hooks.sh` |
| Line budget and limits | `node scripts/check-docs.mjs` |
| CI green | `bash scripts/verify/pr_wait_selftest.sh` · `node scripts/sync-opencode.mjs --check` · `scripts/pr_wait.sh N` |

## Docs at close
`areas/workflow/README.md`, How it works (core vs project, lock, update, core rule: written
in task 4) and Gotchas (Claude Code loads no rules under `/tmp/claude-*`; a hook entry whose
file is gone blocks every tool; core self-tests must be hermetic). `docs/STATUS.md` workflow
line. HISTORY line.
