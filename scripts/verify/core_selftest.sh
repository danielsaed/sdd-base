#!/usr/bin/env bash
# Self-test of the locked core: scripts/sdd-core.mjs (--check, --write, --apply) and
# scripts/sdd-update.sh. It protects two invariants: a project can't silently drift from
# the core, and an update never writes a project file nor loses anybody's work.
#
# It builds, in a temp folder, a BASE copy of this tree's core (origin sdd-base, lock
# written there: the committed lock is never trusted) and DERIVED projects from it. Only
# core and shared files are copied, so it runs the same inside a derived project. No
# network: updates come from a folder or a file:// URL.
# It never stubs a core file: one that is missing makes --write fail, naming it.
# Built-in mutation: with each check of --check, and the preflight refusals, removed (the
# line tagged [m:…]), its case changes.
# Usage: bash scripts/verify/core_selftest.sh   (exits 1 if something fails)
set -uo pipefail
cd "$(dirname "$0")/../.." || exit 1
SRC="$PWD"
fails=0; cases=0
bad() { echo "✗ $1"; fails=$((fails+1)); }

T="$(mktemp -d "${TMPDIR:-/tmp}/sdd-core-XXXXXX")" || exit 1
trap 'rm -rf "$T"' EXIT
T="$(cd "$T" && pwd -P)"
export GIT_AUTHOR_NAME=selftest GIT_AUTHOR_EMAIL=selftest@example.com
export GIT_COMMITTER_NAME=selftest GIT_COMMITTER_EMAIL=selftest@example.com
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE SDD_MAIN_BRANCH CLAUDE_PROJECT_DIR NODE_OPTIONS
BASE_URL="https://github.com/danielsaed/sdd-base.git"
PROJ_URL="https://github.com/someone/proj.git"

g() { git -C "$1" "${@:2}" >/dev/null 2>&1; }
commit() { g "$1" add -A && g "$1" commit -qm "${2:-change}" || bad "fixture: can't commit in $1 (${2:-change})"; }
core() { local d="$1"; shift; node "$d/scripts/sdd-core.mjs" "$@" 2>&1; }
# run <cmd…>: output in $out, exit code in $rc
run() { out="$("$@" 2>&1)"; rc=$?; }
expect() { # <exit code> <text the output holds, or ""> <case>
  cases=$((cases+1))
  [ "$rc" = "$1" ] || { bad "$3 → exit $rc (expected $1): ${out:0:400}"; return; }
  [ -z "$2" ] || printf '%s' "$out" | grep -F -- "$2" >/dev/null || bad "$3 → the output doesn't say «$2»: ${out:0:400}"
}
same() { cases=$((cases+1)); [ "$1" = "$2" ] || bad "$3"; }
# Fingerprint of a folder's files (names, contents, exec bits), .git aside.
cat > "$T/snap.py" <<'PY'
import hashlib, os, sys
h = hashlib.sha256()
for base, dirs, files in os.walk(sys.argv[1]):
    dirs[:] = sorted(d for d in dirs if d not in (".git", ".worktrees", "__pycache__"))
    for f in sorted(files):
        p = os.path.join(base, f)
        if f == ".git":
            continue
        h.update(f"{os.path.relpath(p, sys.argv[1])} {os.stat(p).st_mode & 0o111 > 0} ".encode())
        with open(p, "rb") as fh:
            h.update(hashlib.sha256(fh.read()).digest())
print(h.hexdigest())
PY
snap() { python3 "$T/snap.py" "$1"; }
# edit_json <file> <python statement over `d`>
edit_json() { python3 -c 'import json,sys
p=sys.argv[1]; d=json.load(open(p)); exec(sys.argv[2]); open(p,"w").write(json.dumps(d,indent=2)+"\n")' "$1" "$2"; }
# replace <file> <exact text> <new text>
replace() { python3 -c 'import sys
p,a,b=sys.argv[1:4]; s=open(p).read(); assert a in s, a; open(p,"w").write(s.replace(a,b,1))' "$1" "$2" "$3" || bad "fixture: «$2» not in $1"; }
# mutant <tag> [dir]: that dir's sdd-core.mjs without the line tagged [m:tag] (in scripts/_mutant.mjs)
mutant() {
  local d="${2:-$B}"; M="$d/scripts/_mutant.mjs"
  sed "s|^.*// \[m:$1\]\$|if (false) {} // removed|" "$d/scripts/sdd-core.mjs" > "$M"
  [ "$(grep -c '^if (false) {} // removed$' "$M")" = 1 ] || bad "mutation $1: the tagged line isn't there exactly once"
  node --check "$M" >/dev/null 2>&1 || bad "mutation $1: the mutant doesn't parse"
}

# ── The base: this tree's core ──
B="$T/base"; mkdir -p "$B/docs"
git ls-files -z --cached --others --exclude-standard -- .claude .opencode scripts .mcp.json .gitignore \
  areas/README.md areas/_template areas/workflow/README.md .github/workflows/sdd.yml |
  while IFS= read -r -d '' f; do [ -e "$f" ] && printf '%s\0' "$f"; done |
  tar --null -T - -cf - | tar -xf - -C "$B"
rm -f "$B/.claude/core.lock.json"
line="$(sed -n 's/^const AGENTS_LINE = "\(.*\)";$/\1/p' "$SRC/scripts/sdd-core.mjs")"
[ -n "$line" ] || bad "can't read AGENTS_LINE from sdd-core.mjs"
printf '# Base\n\n%s\n' "$line" > "$B/AGENTS.md"
echo '{}' > "$B/sdd.config.json"
g "$B" init -q && g "$B" symbolic-ref HEAD refs/heads/main && g "$B" remote add origin "$BASE_URL" || bad "can't init the base"
run core "$B" --write; expect 0 "" "--write in the base"
[ "$rc" = 0 ] || { echo "$out"; echo "✗ without a lock there is nothing else to test"; exit 1; }
commit "$B" base
run core "$B" --check; expect 0 "" "--check in the base"
first="$(cat "$B/.claude/core.lock.json")"; core "$B" --write >/dev/null
same "$first" "$(cat "$B/.claude/core.lock.json")" "--write twice doesn't give the same lock"
ID="$(core "$B" --id)"
printf '%s' "$ID" | grep -E '^[0-9a-f]{12}$' >/dev/null || bad "--id → «$ID»"

# ── Am I the base? (the same function the guard uses) ──
cfgpy="$B/.claude/hooks/sdd_config.py"
is_source() { python3 -B -c 'import sys; sys.path.insert(0, sys.argv[1]); import sdd_config as c; sys.exit(0 if c.repo_of(sys.argv[2]) == c.SOURCE else 1)' "$B/.claude/hooks" "$1"; }
for url in "$BASE_URL" https://github.com/danielsaed/sdd-base https://github.com/DanielSaed/SDD-Base/ \
  git@github.com:danielsaed/sdd-base.git ssh://git@github.com/danielsaed/sdd-base.git http://user@127.0.0.1:8080/git/danielsaed/sdd-base; do
  run is_source "$url"; expect 0 "" "repo_of($url) is the base"
done
run is_source https://github.com/someone/sdd-base; expect 1 "" "a fork is not the base"
mkdir "$T/plain"; cp -R "$B/.claude" "$B/scripts" "$T/plain/"
run python3 "$cfgpy" --root "$T/plain" is-base; expect 1 "" "not a repo → not the base"
run core "$T/plain" --write; expect 2 "only runs in sdd-base" "--write outside a repo"
g "$T/plain" init -q
run python3 "$cfgpy" --root "$T/plain" is-base; expect 1 "" "no remote → not the base"
run core "$T/plain" --write; expect 2 "only runs in sdd-base" "--write with no remote"

# ── A derived project ──
derive() { # <dir> <name>: a project made from $B, with its own project files
  local d="$1"
  cp -R "$B" "$d"; rm -f "$d/scripts/_mutant.mjs"; g "$d" remote set-url origin "$PROJ_URL"
  mkdir -p "$d/areas/$2" "$d/docs" "$d/.claude/agents" "$d/.github/workflows"
  printf '# %s\n\nA project called %s.\n%s\n' "$2" "$2" "$line" > "$d/AGENTS.md"
  printf '{ "worktree": { "base_port": %s } }\n' "$((3100 + ${#2}))" > "$d/sdd.config.json"
  echo "# $2" > "$d/README.md"; echo "# $2 area" > "$d/areas/$2/README.md"; echo "- $2" > "$d/areas/BACKLOG.md"
  echo "# $2 checks" > "$d/docs/CHECKS.md"
  echo "name: $2" > "$d/.github/workflows/ci.yml"
  printf -- '---\nname: mine\n---\nMy own agent.\n' > "$d/.claude/agents/mine.md"
  commit "$d" "project $2"
}
D="$T/derived"; derive "$D" shop
derive "$T/other" blog
run core "$D" --check; expect 0 "$ID" "--check in a derived project"
same "$(core "$D" --id)" "$(core "$T/other" --id)" "two projects with different files show different core ids"
before="$(cat "$D/.claude/core.lock.json")"
run core "$D" --write; expect 2 "only runs in sdd-base" "--write in a derived project"
same "$before" "$(cat "$D/.claude/core.lock.json")" "--write in a derived project changed the lock"

# Every project file edited, an agent and own shared entries added: still green.
echo "more" >> "$D/AGENTS.md"; echo '{ "main_branch": "trunk" }' > "$D/sdd.config.json"
echo more >> "$D/README.md"; echo more >> "$D/docs/CHECKS.md"; echo more >> "$D/areas/BACKLOG.md"
echo more >> "$D/.github/workflows/ci.yml"; echo more >> "$D/.claude/agents/mine.md"; echo "mine/" >> "$D/.gitignore"
edit_json "$D/.claude/settings.json" 'd["permissions"]["deny"].append("Bash(make deploy*)"); d["hooks"]["Stop"].append({"hooks":[{"type":"command","command":"echo mine"}]})'
edit_json "$D/.mcp.json" 'd["mcpServers"]["mine"]={"command":"mine"}'
run core "$D" --check; expect 0 "" "--check after editing every project file"
commit "$D" "project edits"

# ── --check: one broken thing each, and the same with that check removed ──
clean_d() { g "$D" reset -q --hard && g "$D" clean -qfd; }
broken() { # <tag> <file it names> <message> <case> <shell that breaks $D>
  clean_d
  (cd "$D" && eval "$5") || bad "$4: can't break the fixture"
  run core "$D" --check; expect 1 "$3" "$4"
  printf '%s' "$out" | grep -F -- "$2" >/dev/null || bad "$4 → doesn't name $2"
  mutant "$1"; run node "$M" --check --root "$D"
  # Alone, so without its check all is green (a deleted file is also a changed one).
  [ "$1" = missing ] || expect 0 "" "mutation: $4 passes without [m:$1]"
  cases=$((cases+1))
  printf '%s' "$out" | grep -F -- "$3" >/dev/null && bad "$4: still reported without the [m:$1] check (the case doesn't prove it)"
}
R=.claude/rules/workflow.md
broken changed "$R" "core file changed" "a rule edited" "echo 'no more rules' >> $R"
broken missing "$R" "core file missing" "a rule deleted" "rm $R"
broken coreid core.lock.json "edited by hand" "the lock edited by hand" \
  "edit_json .claude/core.lock.json 'd[\"files\"].pop(\".claude/rules/workflow.md\")'"
broken hook .claude/settings.json "PreToolUse hook removed" "a hook deleted" "edit_json .claude/settings.json 'd[\"hooks\"].pop(\"PreToolUse\")'"
broken deny .claude/settings.json "deny entry «Read(./.env)» removed" "a deny entry removed" \
  "edit_json .claude/settings.json 'd[\"permissions\"][\"deny\"].remove(\"Read(./.env)\")'"
broken server .mcp.json "server «playwright» removed or changed" "a core server changed" \
  "edit_json .mcp.json 'd[\"mcpServers\"][\"playwright\"][\"args\"].append(\"--x\")'"
broken ignore .gitignore "line «.env» removed" "a .gitignore line removed" "grep -vx '.env' .gitignore > i; mv i .gitignore"
broken agents AGENTS.md "line pointing to the rules is gone" "the AGENTS.md line removed" \
  "grep -vF '.claude/rules/workflow.md' AGENTS.md > a; mv a AGENTS.md"
clean_d
awk '{ printf "%s\r\n", $0 }' "$D/$R" > "$T/crlf" && cp "$T/crlf" "$D/$R"
run core "$D" --check; expect 0 "" "a CRLF checkout of a core file is the same file"
rm "$D/.claude/core.lock.json"; run core "$D" --check; expect 2 "missing" "no lock"
echo '{' > "$D/.claude/core.lock.json"; run core "$D" --check; expect 2 "not valid JSON" "broken lock"
clean_d

# Checks only sdd-base runs.
in_base() { # <tag> <message> <case> <shell that breaks a copy of the base>
  rm -rf "$T/b2"; cp -R "$B" "$T/b2"; rm -f "$T/b2/scripts/_mutant.mjs"
  (cd "$T/b2" && eval "$4") || bad "$3: can't break the fixture"
  run core "$T/b2" --check; expect 1 "$2" "$3"
  mutant "$1" "$T/b2"; run node "$M" --check
  cases=$((cases+1))
  printf '%s' "$out" | grep -F -- "$2" >/dev/null && bad "$3: still reported without the [m:$1] check"
}
in_base keys "aren't CORE_FILES" "base: a lock that lacks a core file" \
  "replace scripts/sdd-core.mjs '  \"areas/README.md\",' '  \"areas/README.md\", \"scripts/extra.sh\",'"
in_base stale "shared entries are stale" "base: a deny rule added without --write" \
  "edit_json .claude/settings.json 'd[\"permissions\"][\"deny\"].append(\"Bash(new*)\")'"
a="CUSTOMIZE"; b="PER PROJECT"; t="TODO"
for p in "$a $b" "$t:" "\`$t\`"; do
  printf '\n%s\n' "$p" > "$T/placeholder"
  in_base placeholder "can't hold «$p»" "base: «$p» in a core file" "cat '$T/placeholder' >> $R && node scripts/sdd-core.mjs --write >/dev/null"
done

# ── Update from an older core ──
# The older variant: a rule and an agent with other text, a hook script the new core drops,
# without a core file the new one adds, and older shared entries.
O="$T/older"; cp -R "$B" "$O"; rm -f "$O/scripts/_mutant.mjs"
echo "old rule" >> "$O/$R"; echo "old reader" >> "$O/.claude/agents/reader.md"
echo "print('old')" > "$O/.claude/hooks/old_helper.py"
replace "$O/scripts/sdd-core.mjs" '  ".opencode/plugins/sdd.js",' '  ".opencode/plugins/sdd.js", ".claude/hooks/old_helper.py",'
replace "$O/scripts/sdd-core.mjs" '"claude_e2e.mjs",' ''
rm "$O/scripts/verify/claude_e2e.mjs"
edit_json "$O/.claude/settings.json" 'd["permissions"]["deny"].remove("Bash(rm -rf ~*)"); d["hooks"]["Stop"][0]["hooks"].append({"type":"command","command":"python3 old_helper.py"})'
edit_json "$O/.mcp.json" 'd["mcpServers"]["playwright"]["args"][1]="@playwright/mcp@0.0.1"'
grep -vx '.DS_Store' "$O/.gitignore" > "$O/i"; mv "$O/i" "$O/.gitignore"
run core "$O" --write; expect 0 "" "fixture: lock of the older core"
commit "$O" older
B_keep="$B"; B="$O"; P="$T/old-proj"; derive "$P" legacy; B="$B_keep"
# The project's own entries, in the files it shares with the core.
edit_json "$P/.claude/settings.json" 'd["permissions"]["deny"].insert(0,"Bash(make deploy*)"); d["hooks"]["Stop"][0]["hooks"].insert(0,{"type":"command","command":"echo mine"})'
edit_json "$P/.mcp.json" 'd["mcpServers"]["mine"]={"command":"mine"}'
echo "mine/" >> "$P/.gitignore"; commit "$P" "own entries"
W="$P/.worktrees/up"; g "$P" worktree add -q "$W" -b up || bad "fixture: worktree"
start="$(git -C "$W" rev-parse HEAD)"
reset_w() { g "$W" reset -q --hard "$start" && g "$W" clean -qfdx; }
update() { bash "$W/scripts/sdd-update.sh" --from "${1:-$B}" --no-tests; }
OLD_ID="$(core "$W" --id)"
[ "$OLD_ID" != "$ID" ] || bad "fixture: the older core has the same id"
PROJECT="AGENTS.md sdd.config.json README.md areas/BACKLOG.md areas/legacy/README.md docs/CHECKS.md .claude/agents/mine.md .github/workflows/ci.yml"
sums() { (cd "$W" && cksum $PROJECT); }
project_before="$(sums)"

run update; expect 0 "core $OLD_ID → $ID" "update from an older core"
same "$(core "$W" --id)" "$ID" "after the update the id isn't the base's"
same "$project_before" "$(sums)" "the update changed a project file"
run core "$W" --check; expect 0 "" "--check after the update"
[ ! -e "$W/.claude/hooks/old_helper.py" ] || bad "a core file the new core dropped is still there"
[ -f "$W/scripts/verify/claude_e2e.mjs" ] || bad "a core file the new core adds isn't there"
cmp -s "$W/$R" "$B/$R" || bad "the rules weren't replaced"
[ -x "$W/scripts/sdd-update.sh" ] || bad "the exec bit was lost"
cat > "$T/shared.py" <<'PY'
import json, sys
w = sys.argv[1]
s = json.load(open(w + "/.claude/settings.json"))
m = json.load(open(w + "/.mcp.json"))["mcpServers"]
cmds = [h["command"] for g in s["hooks"]["Stop"] for h in g["hooks"]]
assert "echo mine" in cmds and "python3 old_helper.py" not in cmds, cmds
deny = s["permissions"]["deny"]
assert deny[0] == "Bash(make deploy*)" and "Bash(rm -rf ~*)" in deny, deny
assert list(s) == ["$schema", "permissions", "hooks"], list(s)
assert m["mine"] == {"command": "mine"} and "@playwright/mcp@0.0.1" not in m["playwright"]["args"], m
lines = open(w + "/.gitignore").read().split("\n")
assert "mine/" in lines and ".DS_Store" in lines, lines
PY
run python3 "$T/shared.py" "$W"
expect 0 "" "shared entries: the core's added or replaced, the old hook gone, the project's kept"
commit "$W" updated
done_snap="$(snap "$W")"
run update; expect 0 "nothing written" "a second update"
same "$done_snap:" "$(snap "$W"):$(git -C "$W" status --porcelain)" "a second update wrote something"

# Nothing missing in the shared files → byte-identical (their compact lines survive).
N="$T/near"; derive "$N" near
echo "older text" >> "$N/.claude/agents/reader.md"
g "$N" remote set-url origin "$BASE_URL"; core "$N" --write >/dev/null; g "$N" remote set-url origin "$PROJ_URL"
commit "$N" "older reader"
g "$N" worktree add -q "$N/.worktrees/up" -b up
run bash "$N/.worktrees/up/scripts/sdd-update.sh" --from "file://$B" --no-tests
expect 0 "$ID" "update from a cloned URL (file://)"
for f in .claude/settings.json .mcp.json .gitignore AGENTS.md; do
  cmp -s "$N/$f" "$N/.worktrees/up/$f" || bad "$f was rewritten with nothing missing in it"
done

# ── Refusals: exit, and not one byte written ──
refused() { # <exit> <message> <case> [source]
  local s; s="$(snap "$W")"
  run update "${4:-$B}"; expect "$1" "$2" "$3"
  same "$s" "$(snap "$W")" "$3: it wrote something"
}
# Without its refusal the same update goes through: the case really proves it.
unguarded() { # <tag> <case> [source]
  mutant "$1"; run node "$M" --apply "${3:-$B}" --root "$W"; expect 0 "" "mutation: $2 passes without [m:$1]"
}
reset_w; echo "local" >> "$W/$R"; commit "$W" "local change"
refused 1 "$R: core file changed here" "a core file changed here"
same "" "$(git -C "$W" status --porcelain)" "a refused update leaves git status dirty"
unguarded local "a local core change"
reset_w; rm "$W/$R"; commit "$W" "rule deleted"
refused 1 "core file deleted here" "a core file deleted here"
reset_w; echo "// mine" > "$W/scripts/verify/claude_e2e.mjs"; commit "$W" "own file"
refused 1 "has its own file there" "a new core file where the project has one"
unguarded collision "a collision"
reset_w; echo "wip/" >> "$W/.gitignore"
refused 1 "uncommitted changes" "uncommitted work in a shared file"
unguarded dirty "uncommitted work"
reset_w; echo '{' > "$W/.mcp.json"; commit "$W" "broken json"
refused 1 ".mcp.json: not valid JSON" "a shared file that can't be parsed"
reset_w; rm "$W/.claude/core.lock.json"; commit "$W" "no lock"
refused 2 "missing" "a project without a lock"
reset_w; cp -R "$B" "$T/b3"; rm -f "$T/b3/scripts/_mutant.mjs"; echo "tampered" >> "$T/b3/$R"
refused 1 "doesn't match its own lock" "a source that fails its own hashes" "$T/b3"
unguarded sourcehash "a tampered source" "$T/b3"
reset_w; cp -R "$B" "$T/b4"; rm -f "$T/b4/scripts/_mutant.mjs"
replace "$T/b4/scripts/sdd-core.mjs" '  "areas/README.md",' '  "areas/README.md", "docs/base-only.md",'
mkdir -p "$T/b4/docs"; echo "- base" > "$T/b4/docs/base-only.md"; core "$T/b4" --write >/dev/null
refused 1 "is a project file" "a source whose lock claims a project file" "$T/b4"
unguarded projectfile "a core that claims a project file" "$T/b4"
reset_w; echo "scripts/verify/claude_e2e.mjs" >> "$W/.gitignore"; commit "$W" "ignores a new core file"
refused 1 "would keep it out of the commit" "a new core file the project ignores"
reset_w; edit_json "$W/.claude/core.lock.json" 'd["files"].pop(".claude/rules/workflow.md")'; commit "$W" "lock edited"
refused 1 "was edited by hand" "a hand-edited local lock"
reset_w; mv "$W/.claude/agents" "$T/agents-out"; ln -s "$T/agents-out" "$W/.claude/agents"
refused 1 ".claude/agents: expected a folder there" "a core folder replaced by a symlink"

# Where it runs.
reset_w; s="$(snap "$P")"
run bash "$P/scripts/sdd-update.sh" --from "$B" --no-tests; expect 1 "main checkout" "sdd-update.sh in the main checkout"
run node "$B/scripts/sdd-core.mjs" --apply "$B" --root "$P"; expect 1 "main checkout" "--apply on the main checkout"
same "$s" "$(snap "$P")" "a refusal in the main checkout wrote something"
mutant maincheckout; run node "$M" --apply "$B" --root "$P"; expect 0 "" "mutation: the main checkout passes without [m:maincheckout]"
g "$B" worktree add -q "$T/base-wt" -b feature
run bash "$T/base-wt/scripts/sdd-update.sh" --from "$B" --no-tests; expect 1 "this is sdd-base" "sdd-update.sh in the base"
run node "$B/scripts/sdd-core.mjs" --apply "$O" --root "$T/base-wt"; expect 1 "this is sdd-base" "--apply on the base"
mutant base; run node "$M" --apply "$O" --root "$T/base-wt"; expect 0 "" "mutation: the base passes without [m:base]"

# A failure halfway (simulated) says so, and what it prints puts everything back.
cat > "$T/fail.cjs" <<'JS'
const fs = require("node:fs");
const { renameSync, rmSync } = fs;
const stop = () => { throw new Error("simulated failure"); };
fs.renameSync = (a, b) => (process.env.FAIL === "lock" && String(b).endsWith("core.lock.json") ? stop() : renameSync(a, b));
fs.rmSync = (p, o) => (process.env.FAIL === "delete" && String(p).endsWith("old_helper.py") ? stop() : rmSync(p, o));
require("node:module").syncBuiltinESMExports();
JS
for at in delete lock; do
  reset_w; s="$(snap "$W")"
  run env FAIL="$at" NODE_OPTIONS="--require $T/fail.cjs" bash "$W/scripts/sdd-update.sh" --from "$B" --no-tests
  expect 1 "FAILED HALFWAY" "a failure at the $at"
  [ "$(snap "$W")" != "$s" ] || bad "fixture: the failure at the $at came before any write"
  restore="$(printf '%s\n' "$out" | grep -E '^  (git -C|rm) ')"
  eval "$restore" >/dev/null 2>&1 || bad "the printed restore commands fail ($at)"
  same "$s:" "$(snap "$W"):$(git -C "$W" status --porcelain)" "the printed restore commands don't leave it as it was ($at)"
done

if [ "$fails" = 0 ]; then echo "✓ core_selftest: $cases checks passed."; else echo "$fails failure(s)."; exit 1; fi
