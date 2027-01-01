# workflow/pr-wait-skipped · A PR with only skipped checks isn't green

<!-- The closeout hook reads this list. Tick [x] each step as you finish it, in order. -->
- [x] 1 spec approved by the user (asked for this fix, described in BACKLOG)
- [x] 2 plan (n/a: quick mode)
- [x] 3 code (implementer, commits on feat/<area>-<slug>)
- [x] 4 verified (reviewer: all criteria green; shared change applied with OK if compatible)
- [x] 5 close: area README + STATUS + BACKLOG + HISTORY; this spec → done/ with Outcome, delete plan.md → PR (merged with OK)

**Mode:** quick   **Shared change:** no   **Branch:** feat/workflow-pr-wait-skipped

## Why
`scripts/pr_wait.sh` calls a CI green when every check is *pass* or *skipping*: with nothing but
skipped checks, `--merge` merges though nothing ran. It also stops waiting for checks at the
first one, skipped or not, so a real check that registers later isn't seen.

## What changes
Green needs at least one check that passed. While only skipped ones have shown up, it keeps
waiting (same limit as with no checks); then it reports «ONLY SKIPPED CHECKS», exit 1, no merge.
A skipped check next to a passed one stays green, as today.

## Acceptance criteria
- [x] Only skipped → no merge, exit 1, one line saying so; `pass skipping` still merges; a real
      check that arrives after a skipped one decides; mutation of each → `scripts/verify/pr_wait_selftest.sh`

## Outcome
PR #PENDING. Approved on the first review, no deviations. If the watch itself fails with only
skipped checks, the summary says RED instead of ONLY SKIPPED CHECKS: same exit 1, no merge.
