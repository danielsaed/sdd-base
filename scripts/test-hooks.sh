#!/usr/bin/env bash
# Self-test of the workflow hooks. It protects an invariant (agent permissions, the
# closeout rules and the areas layout the hooks parse), so it earns its place in CI: if
# someone loosens a rule or moves a path the hooks read, this fails.
#
# Everything except the guard runs in a THROWAWAY git repo built from this working tree
# (uncommitted changes included), so feature folders, branches and commits never touch
# the real checkout. It also runs inside projects made from the template, so what is the
# project's (areas, specs, HISTORY, sdd.config.json, AGENTS.md, remote) is replaced there.
set -uo pipefail
cd "$(dirname "$0")/.."
fails=0
bad() { echo "✗ $1"; fails=$((fails+1)); }

# Subagent guard: its own self-test (cases + mutation per rule), in scripts/verify/.
python3 scripts/verify/guard_selftest.py | tail -3 || fails=$((fails+1))

# ── Throwaway repo: this working tree, committed on `main` ──
T="$(mktemp -d "${TMPDIR:-/tmp}/sdd-hooks-XXXXXX")"; B="$(mktemp -d "${TMPDIR:-/tmp}/sdd-hooks-bak-XXXXXX")"; trap 'rm -rf "$T" "$B"' EXIT
git ls-files -z --cached --others --exclude-standard | while IFS= read -r -d '' f; do
  [ -e "$f" ] && printf '%s\0' "$f"; done | tar --null -T - -cf - | tar -xf - -C "$T"
export GIT_AUTHOR_NAME=selftest GIT_AUTHOR_EMAIL=selftest@example.com
export GIT_COMMITTER_NAME=selftest GIT_COMMITTER_EMAIL=selftest@example.com
export CLAUDE_PROJECT_DIR="$T" SDD_MAIN_BRANCH=main
g() { git -C "$1" "${@:2}" >/dev/null 2>&1; }
g "$T" init -q && g "$T" symbolic-ref HEAD refs/heads/main
# Hermetic: the project's areas, specs, history, settings and facts don't decide any result.
find "$T/areas" -mindepth 1 -maxdepth 1 -type d ! -name _template ! -name workflow -exec rm -rf {} +
find "$T/areas/workflow" -mindepth 1 -maxdepth 1 ! -name README.md -exec rm -rf {} +
printf '# History\n' > "$T/areas/HISTORY.md"
echo '{}' > "$T/sdd.config.json"
todo="TO""DO"   # in two halves: sdd-core.mjs rejects placeholders in core files
printf '# Sample project\n\n## What it is\n%s: one paragraph.\n' "$todo" > "$T/AGENTS.md"
mkdir -p "$T/areas/data" "$T/areas/data-sync"   # two areas, one prefix of the other
cp "$T/areas/_template/README.md" "$T/areas/data/README.md"; cp "$T/areas/_template/README.md" "$T/areas/data-sync/README.md"
g "$T" add -A && g "$T" commit -qm base || bad "can't build the throwaway repo"
H="$T/.claude/hooks"; WT="$T/.worktrees"
remind() { (cd "$T" && echo '{}' | python3 "$H/reminder.py"); }
length() { python3 -c 'import sys; print(len(sys.stdin.read()))'; }
# close <pass|block> <json> <case> [text the notice must contain]
close() { local err; err=$(cd "$T" && echo "$2" | python3 "$H/closeout.py" 2>&1 >/dev/null); local rc=$?
  local got=$([ "$rc" = 2 ] && echo block || echo pass)
  [ "$got" = "$1" ] || bad "closeout: $3 → $got (expected $1): ${err:0:200}"
  [ -z "${4:-}" ] || echo "$err" | grep -qF -- "$4" || bad "closeout: $3 → the notice doesn't say «$4»"; }
wt() { (cd "$T" && bash scripts/worktree.sh "$@" 2>&1); }

# ── reminder: «not bootstrapped» (a TODO in AGENTS.md, or none at all), never in sdd-base ──
notice() { remind | grep -qF "Not bootstrapped"; }
notice || bad "no remote + AGENTS.md with a placeholder: the reminder doesn't say it isn't bootstrapped"
printf '# Sample\n\nRun: `%s`\n' "$todo" > "$T/AGENTS.md"; notice || bad "a backticked placeholder doesn't count as not bootstrapped"
rm "$T/AGENTS.md"; notice || bad "no AGENTS.md doesn't count as not bootstrapped"
printf '# Sample\n' > "$T/AGENTS.md"; notice && bad "AGENTS.md without TODOs: the notice is still there"
g "$T" checkout -q -- AGENTS.md
g "$T" remote add origin https://github.com/danielsaed/sdd-base
notice && bad "sdd-base (the template itself) is told to bootstrap"
g "$T" remote remove origin

# ── worktree.sh: <area>-<slug>, stable port, unknown area rejected, docs mode ──
base=$(python3 "$H/sdd_config.py" get worktree.base_port)
port() { echo $((base + $(printf '%s' "$1" | cksum | cut -d' ' -f1) % 100)); }
out=$(wt workflow-demo) || bad "worktree.sh workflow-demo failed: $out"
[ "$(git -C "$WT/workflow-demo" branch --show-current 2>/dev/null)" = feat/workflow-demo ] || bad "workflow-demo isn't on feat/workflow-demo"
[ "$(cat "$WT/workflow-demo/.port" 2>/dev/null)" = "$(port workflow-demo)" ] || bad "workflow-demo port isn't the hash of its name"
out=$(wt nosuch-demo) && bad "worktree.sh accepted an unknown area"
echo "$out" | grep -q "no area matches" || bad "unknown area: no clear message ($out)"
[ -d "$WT/nosuch-demo" ] && bad "unknown area left a folder"
out=$(wt data-sync-fix); echo "$out" | grep -q "area data-sync · spec data-sync/fix" || bad "longest area match (data-sync, not data)"
wt docs-x >/dev/null; [ "$(git -C "$WT/docs-x" branch --show-current 2>/dev/null)" = docs/x ] || bad "docs-x isn't on docs/x"
[ -e "$WT/docs-x/.port" ] && bad "docs mode got a port"
p1=$(cat "$WT/data-sync-fix/.port"); wt data-sync-fix --rm >/dev/null; wt data-sync-fix >/dev/null
[ "$(cat "$WT/data-sync-fix/.port")" = "$p1" ] || bad "port not stable across --rm and re-create"
echo x > "$WT/data-sync-fix/note.txt"; g "$WT/data-sync-fix" add note.txt; g "$WT/data-sync-fix" commit -qm note  # unmerged now
remind | grep -q "data-sync/fix closed or not written yet" || bad "reminder doesn't split <area>-<slug> by the longest area"
wt billing-refunds --new-area billing >/dev/null; [ -f "$WT/billing-refunds/areas/billing/README.md" ] || bad "--new-area didn't create the area README"

# ── reminder + closeout over an open spec at areas/workflow/open/demo ──
D="$WT/workflow-demo"; S="$D/areas/workflow/open/demo"; mkdir -p "$S"
sed 's|<area>/<slug> · Short title|workflow/demo · selftest|' "$T/areas/_template/spec.md" > "$S/spec.md"
tick() { for n in "$@"; do sed -i.bak "s/- \[ \] $n/- [x] $n/" "$S/spec.md"; done; rm -f "$S/spec.md.bak"; }
remind | grep -q "spec workflow/demo (feat/workflow-demo) → next step: 1" || bad "reminder doesn't list the open spec"
# At this point there's already 1 open spec (workflow/demo) + 1 pending PR (data-sync-fix,
# closed earlier): the exact scenario the reminder's length cap is measured against.
MAX=600
len1=$(remind | length); [ "$len1" -le $MAX ] || bad "reminder with 1 open spec + 1 pending PR: $len1 characters (cap $MAX)"
echo "· reminder with 1 open spec + 1 pending PR: $len1 characters (cap $MAX)"
close pass '{}' "fresh spec"
# Dirty main is a state line too: it must survive in the reminder, not just block closeout.
echo x > "$T/stray.txt"
remind | grep -q "⚠ Uncommitted changes on main" || bad "reminder doesn't warn about uncommitted changes on main"
close block '{}' "uncommitted changes on main" "worktree.sh"
(cd "$T" && echo '{}' | python3 "$H/closeout.py" 2>&1) | grep -qF "git switch -c" \
  && bad "closeout still recommends git switch -c (the main checkout never leaves main)"
rm "$T/stray.txt"
# ── ⚠ the main checkout off the main branch (seen from a worktree too) ──
remind | grep -qF "Main checkout on «" && bad "reminder warns about the main checkout while it's on main"
g "$T" switch -q -c other-branch
remind | grep -qF "Main checkout on «other-branch»" || bad "reminder doesn't warn about the main checkout off main"
len2=$(remind | length); [ "$len2" -le $MAX ] || bad "reminder with 1 open spec + 1 pending PR + main checkout off main: $len2 characters (cap $MAX)"
notice || bad "the cap was measured without the «not bootstrapped» line"
echo "· same + main checkout off main + «not bootstrapped»: $len2 characters (cap $MAX)"
(cd "$D" && echo '{}' | CLAUDE_PROJECT_DIR="$D" python3 "$H/reminder.py") | grep -qF "Main checkout on «other-branch»" \
  || bad "from a worktree, the reminder doesn't warn about the main checkout off main"
sed 's/^\( *\)if on != MAIN_BRANCH:  # mutation: main-off$/\1if False:/' "$H/reminder.py" > "$H/reminder-mutant.py"
grep -q '^ *if False:$' "$H/reminder-mutant.py" || bad "mutation «main-off»: couldn't build the mutant"
(cd "$T" && echo '{}' | python3 "$H/reminder-mutant.py") | grep -qF "Main checkout on «" \
  && bad "mutation «main-off»: without the check the warning still shows (the test doesn't cover it)"
rm -f "$H/reminder-mutant.py"
g "$T" switch -q main
# A docs/… branch with a commit (docs mode) is a state line too, kept across the trim.
wt docs-notes >/dev/null
echo n > "$WT/docs-notes/n.txt"; g "$WT/docs-notes" add n.txt; g "$WT/docs-notes" commit -qm n
remind | grep -q "docs/notes: docs mode, PR to merge" || bad "reminder doesn't show the docs-mode state line"
tick 1 2 3 4; close block '{}' "verified but not closed" "AGENTS.md"
close pass '{"stop_hook_active":true}' "blocks only once per turn"
sed -i.bak 's/- \[x\] 2/- [ ] 2/' "$S/spec.md"; rm -f "$S/spec.md.bak"; close block '{}' "skipped step"; tick 2
mkdir -p "$D/areas/workflow/open/other"; cp "$S/spec.md" "$D/areas/workflow/open/other/"
remind | grep -q "spec workflow/other is on feat/workflow-demo" || bad "reminder doesn't flag a spec on the wrong branch"
rm -rf "$D/areas/workflow/open/other"

# ── close: spec MOVED to done/ + HISTORY line + at most 3 done ──
g "$D" add areas && g "$D" commit -qm "workflow/demo: spec" || bad "can't commit the spec"
tick 5; mkdir -p "$D/areas/workflow/done"; g "$D" mv "$S/spec.md" "$D/areas/workflow/done/2026-10-demo.md"
rm -rf "$S"
H2="$D/areas/HISTORY.md"; cp "$H2" "$B/hist.bak"
hist() { { echo "- 2026-10-01 · workflow/demo · selftest · PR #1"; cat "$B/hist.bak"; } > "$H2"; }  # content, not position, is checked
hist; close pass '{}' "closed properly"
remind | grep -q "workflow/demo closed or not written yet" || bad "reminder doesn't show the closed branch"
mkdir -p "$S"; echo x > "$S/plan.md"; close block '{}' "plan.md left behind"; rm -rf "$S"
cp "$B/hist.bak" "$H2"; close block '{}' "no HISTORY line"; hist
for m in 01 02 03; do echo x > "$D/areas/workflow/done/2026-$m-old$m.md"; done; close block '{}' "4 specs in done/"
rm -f "$D"/areas/workflow/done/2026-0[123]-old*.md
mv "$D/areas/workflow/done/2026-10-demo.md" "$B/demo.bak"; close block '{}' "spec deleted instead of moved"
mv "$B/demo.bak" "$D/areas/workflow/done/2026-10-demo.md"; close pass '{}' "closed properly (again)"

# ── reminder: >3 done in an area, >15 areas ──
mkdir -p "$T/areas/workflow/done"; for m in 01 02 03 04; do echo x > "$T/areas/workflow/done/2026-$m-x$m.md"; done
remind | grep -q "areas/workflow/done/ has 4 specs" || bad "reminder doesn't warn about 4 done specs"
rm -rf "$T/areas/workflow/done"
remind | grep -q "areas (healthy" && bad "reminder warns about too many areas with only 3"
for i in $(seq 1 13); do mkdir -p "$T/areas/fake$i"; done   # 3 real + 13 = 16
remind | grep -q "16 areas (healthy: 8-15)" || bad "reminder doesn't warn about 16 areas"

# ── Mutation: a reminder that regrows past the cap must be CAUGHT (the $MAX check isn't vacuous) ──
sed '$d' "$H/reminder.py" > "$H/reminder-mutant.py"
echo 'lines.append("x" * 700)' >> "$H/reminder-mutant.py"
tail -1 "$H/reminder.py" >> "$H/reminder-mutant.py"
nmut=$((cd "$T" && echo '{}' | python3 "$H/reminder-mutant.py") | length)
[ "$nmut" -gt "$MAX" ] || bad "mutation «length»: a reminder past the cap isn't caught by the >$MAX check (got $nmut)"
rm -f "$H/reminder-mutant.py"

# ── sdd.config.json drives the scripts: every value changed, so no default can pass ──
g "$T" switch -q -c trunk
mkdir -p "$T/areas/only-trunk"; cp "$T/areas/_template/README.md" "$T/areas/only-trunk/README.md"   # an area only trunk has
g "$T" add areas/only-trunk; g "$T" commit -qm trunk; g "$T" switch -q main
mkdir -p "$T/conf" "$T/deps" "$T/node_modules"
echo K=1 > "$T/conf/local.env"; echo K=1 > "$T/.env"; echo d > "$T/deps/d"; echo n > "$T/node_modules/n"
cat > "$T/sdd.config.json" <<'JSON'
{ "main_branch": "trunk",
  "worktree": { "shared_files": ["conf/local.env"], "dep_dirs": ["deps"], "base_port": 5200 },
  "baseline": { "command": "echo \"ran in $1\" > ran.txt" } }
JSON
script() { (cd "$T" && env -u SDD_MAIN_BRANCH bash "scripts/$1" "${@:2}" 2>&1); }
base=5200; C="$WT/only-trunk-x"
out=$(script worktree.sh only-trunk-x) || bad "config: worktree.sh failed: $out"
[ -f "$C/areas/only-trunk/README.md" ] || bad "config main_branch: the folder didn't start from trunk"
[ "$(cat "$C/.port" 2>/dev/null)" = "$(port only-trunk-x)" ] || bad "config base_port: port $(cat "$C/.port" 2>/dev/null)"
[ -L "$C/conf/local.env" ] && [ "$(cat "$C/conf/local.env")" = K=1 ] || bad "config shared_files: conf/local.env isn't linked"
[ -e "$C/.env" ] && bad "config shared_files: the default .env was still linked"
[ -f "$C/deps/d" ] || bad "config dep_dirs: deps wasn't cloned"
[ -e "$C/node_modules" ] && bad "config dep_dirs: the default node_modules was still cloned"
out=$(script baseline.sh) || bad "config: baseline.sh failed: $out"
BL=$(echo "$out" | sed -n 's/^· baseline of trunk .*→ //p')
[ -n "$BL" ] || bad "config main_branch: the baseline isn't of trunk ($out)"
[ "$(cat "$BL/ran.txt" 2>/dev/null)" = "ran in $BL" ] || bad "config baseline.command didn't run in the baseline folder"
[ -L "$BL/conf/local.env" ] && [ -f "$BL/deps/d" ] || bad "config: the baseline lacks the shared file or the dependency folder"
script baseline.sh --rm >/dev/null
echo '{"baseline":{"command":"exit 3"}}' > "$T/sdd.config.json"
out=$(script baseline.sh) && bad "a failing baseline.command isn't reported"
[ -n "$BL" ] && [ -d "$BL" ] && bad "a failing baseline.command left the folder behind"
# setup.sh installs the browser its server in .mcp.json names (npm, npx… are fake: no network).
mkdir -p "$B/fakebin"
printf '#!/bin/sh\necho 1.0\n' > "$B/fakebin/npm"; printf '#!/bin/sh\necho "$@" >> "%s"\n' "$B/npx.log" > "$B/fakebin/npx"
for f in gh claude opencode; do printf '#!/bin/sh\nexit 0\n' > "$B/fakebin/$f"; done; chmod +x "$B"/fakebin/*
cp "$T/.mcp.json" "$B/mcp.bak"
for args in '"--browser", "firefox"' '"--browser=firefox"'; do
  echo "{\"mcpServers\":{\"playwright\":{\"command\":\"npx\",\"args\":[\"-y\",\"@playwright/mcp@1\",$args]}}}" > "$T/.mcp.json"
  : > "$B/npx.log"; (cd "$T" && PATH="$B/fakebin:$PATH" bash scripts/setup.sh --check >/dev/null 2>&1)
  grep -q -- "playwright@1.0 install --dry-run firefox" "$B/npx.log" || bad "setup.sh doesn't take the browser from .mcp.json ($args): $(cat "$B/npx.log")"
done
cp "$B/mcp.bak" "$T/.mcp.json"
echo '{' > "$T/sdd.config.json"
out=$(script worktree.sh workflow-broken) && bad "a broken sdd.config.json doesn't stop worktree.sh"
[ -d "$WT/workflow-broken" ] && bad "a broken sdd.config.json still created the folder"

[ $fails = 0 ] && echo "✓ hooks self-test passed" || { echo "$fails failure(s)"; exit 1; }
