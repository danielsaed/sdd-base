#!/usr/bin/env bash
# Brings the workflow's core from sdd-base's main into this project.
#
#   scripts/sdd-update.sh                        from the lock's `source` on GitHub
#   scripts/sdd-update.sh --from <dir|git-url>   from another place (tests, a fork)
#   --discard-core-changes                       replace too the core files changed here (in a
#                                                commit, which keeps them) and list them
#   --no-tests                                   don't run the sync and self-tests after
#
# Run it in a feature folder (scripts/worktree.sh) and end in a normal PR. It replaces core
# files and adds missing shared entries; it never writes a project file, and writes nothing
# if a core file was changed here (unless --discard-core-changes), a new one collides with the
# project's, or a file it would write has uncommitted changes.
#
# WHY the source is only the lock's or an explicit --from: what it downloads is code that
# runs on this machine. The work is done by the SOURCE's sdd-core.mjs, so a fix to the
# updater itself takes effect in the same update.
set -euo pipefail

# The whole body is a function called on the last line: the update replaces this file.
main() {
  here="$(cd "$(dirname "$0")/.." && pwd -P)"
  from=""; tests=1; discard=""; tmp=""
  usage="usage: scripts/sdd-update.sh [--from <dir|git-url>] [--discard-core-changes] [--no-tests]"
  while [ $# -gt 0 ]; do
    case "$1" in
      --from) [ -n "${2:-}" ] || { echo "$usage"; exit 2; }; from="$2"; shift 2 ;;
      --discard-core-changes) discard="$1"; shift ;;
      --no-tests) tests=0; shift ;;
      *) echo "$usage"; exit 2 ;;
    esac
  done

  # Refuse before downloading anything (sdd-core.mjs --apply checks all of this again).
  if python3 "$here/.claude/hooks/sdd_config.py" --root "$here" is-base; then
    echo "✗ this is sdd-base: the core is changed here, not brought from elsewhere."; exit 1
  fi
  dirs="$(git -C "$here" rev-parse --path-format=absolute --git-dir --git-common-dir)" \
    || { echo "✗ $here is not a git repo"; exit 1; }
  if [ "$(printf '%s\n' "$dirs" | sort -u | wc -l | tr -d ' ')" = 1 ]; then
    echo "✗ this is the main checkout, which stays on its main branch: run the update in a feature folder (scripts/worktree.sh)."; exit 1
  fi

  if [ -z "$from" ]; then
    source="$(python3 -c 'import json,re,sys
s = json.load(open(sys.argv[1], encoding="utf-8"))["source"]
assert re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", s), s
print(s)' "$here/.claude/core.lock.json" 2>/dev/null)" \
      || { echo "✗ .claude/core.lock.json: missing or without a valid «source» (owner/repo): give the source with --from"; exit 1; }
    from="https://github.com/$source"
  fi
  if [ -d "$from" ]; then
    src="$(cd "$from" && pwd -P)"
  else
    tmp="$(mktemp -d "${TMPDIR:-/tmp}/sdd-update-XXXXXX")"
    trap 'if [ -n "$tmp" ]; then rm -rf "$tmp"; fi' EXIT
    echo "· cloning $from (main)…"
    git clone -q --depth 1 --branch main -- "$from" "$tmp/src" || { echo "✗ can't clone $from"; exit 1; }
    src="$tmp/src"
  fi
  [ -f "$src/scripts/sdd-core.mjs" ] || { echo "✗ $from has no scripts/sdd-core.mjs: not a source of the core"; exit 1; }

  node "$src/scripts/sdd-core.mjs" --apply "$src" --root "$here" ${discard:+"$discard"} || exit $?
  if [ "$tests" = 0 ]; then echo "· --no-tests: sync and self-tests not run."; return 0; fi

  cd "$here"
  failed=""
  for step in "node scripts/sync-opencode.mjs" "node scripts/sdd-core.mjs --check" "bash scripts/test-hooks.sh" \
              "bash scripts/verify/pr_wait_selftest.sh" "node scripts/verify/opencode_selftest.mjs"; do
    echo "· $step"
    # Unquoted on purpose: each step is a command with its arguments, none with spaces.
    $step || failed="$failed
  $step"
  done
  if [ -n "$failed" ]; then
    echo "✗ the core is in place but the PR isn't ready. Failed:$failed"; return 1
  fi
  echo "✓ core updated and verified. Review with git diff, commit and open the PR."
}

main "$@"; exit
