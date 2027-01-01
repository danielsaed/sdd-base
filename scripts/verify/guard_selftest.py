#!/usr/bin/env python3
"""Self-test of the subagent guard (.claude/hooks/agent_guard.py + .claude/permissions.json).

WHY it exists. The guard decides what each subagent may do; if it breaks, it either blocks
everyone (nobody works) or lets through what can't be undone (push, merge, shared-state
scripts). Both have happened in real projects: a commit that only NAMED a forbidden
script was blocked while `git -C folder push` passed, and `npm i -D pkg` slipped through.
Every such case is measured here, plus one per rule.

It runs THIS checkout's guard by path (not the one loaded in Claude Code, which is the
main checkout's), as a subprocess, with the JSON Claude Code sends (`agent_type`,
`agent_id`, `tool_name`, `tool_input`, `cwd`); exit 0 = allowed, 2 = blocked. The
per-role cases run with `--no-main-rule`, so they don't depend on whether the root is the
main checkout (CI) or a worktree (local); the fixed rule "the main checkout never leaves
the main branch" has its own cases in throwaway repos (this project's main checkout, one of
its worktrees, and ANOTHER repo, which the rule must leave alone).
They also run with `--base yes` and an empty `--config`: this test has to pass inside any
project made from the template, whatever its remote, settings or main branch. The rules that
depend on them (core files locked outside sdd-base; `sdd.config.json` only adds denials; a
crash doesn't open the guard) have their own sections, in throwaway projects with a small
lock. The core rule also judges the main session, so its «passes» list matters as much as
what it blocks: a wrong block there stops all work.

Built-in mutation: for every `id` in permissions.json (commands, never_edit) it reruns the
cases WITHOUT that rule (in-process, fast); if no case changes, the rule has no test → fail.
Same for every role of a rule shared by several roles (e.g. reviewer + reader): removing
one role from it must change some case. And the main-checkout rule: removed, judging any
repo's main checkout, or not climbing to an existing parent — each must break a case.
And the core rule: removed, without each writer it knows, always/never sdd-base, and
without each of the decisions that keep it from blocking too much or too little.
Mutation check of this test itself (done when writing it): removing the `-C dir` skip in
agent_guard.git_normal → «git -C folder push» fails; deleting a rule from permissions.json
→ its case fails.

Usage (from the root or a feature folder; stdlib only, runs in CI):
  python3 scripts/verify/guard_selftest.py              # cases + mutation
  python3 scripts/verify/guard_selftest.py --no-mutation
  python3 scripts/verify/guard_selftest.py -v           # list every case
  python3 scripts/verify/guard_selftest.py --corpus cmds.jsonl --old <other>/agent_guard.py \
      --old-root <its CLAUDE_PROJECT_DIR> --out /tmp/diff.txt
      # before changing rules: old vs new over real commands ({agent_type, command} per
      # line); lists what the new one blocks and the old one didn't (and the reverse)
Exits 0 if everything matches, 1 if something fails.
"""
import atexit
import copy
import functools
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HOOK = os.path.join(ROOT, ".claude", "hooks", "agent_guard.py")
PERMISSIONS = os.path.join(ROOT, ".claude", "permissions.json")
# The main branch's name is the project's (sdd.config.json): fixed here, or its value would leak.
os.environ["SDD_MAIN_BRANCH"] = "main"
W = ".worktrees/workflow-x"
P_SCRIPT = "scripts/apply-shared-change.sh"  # matches `protected` in permissions.json
I, R, PL, RD = "implementer", "reviewer", "planner", "reader"


def bash(c):
    return ("Bash", {"command": c})


def bash_in(cwd, c):  # `_cwd` (self-test only): the agent's cwd, relative to the root
    return ("Bash", {"command": c, "_cwd": cwd})


def write(path):
    return ("Write", {"file_path": path, "content": "x"})


HEREDOC_COMMIT = (
    f"git -C {W} commit -m \"$(cat <<'EOF'\n"
    f"guard: running {P_SCRIPT} is blocked, naming it isn't; git push; cat .env\n"
    "\nCo-Authored-By: X <x@example.com>\nEOF\n)\""
)

# A REAL symlink pointing to a protected script (removed at exit): the guard must judge it
# by where it points, not by where it is.
LINKS = tempfile.mkdtemp(prefix="sdd-guard-link-")
atexit.register(shutil.rmtree, LINKS, True)
open(os.path.join(LINKS, "apply-shared-change.sh"), "w").close()
LINK = os.path.join(LINKS, "harmless.sh")
os.symlink(os.path.join(LINKS, "apply-shared-change.sh"), LINK)
os.symlink(ROOT, os.path.join(LINKS, "link-to-repo"))  # a "temp" path that is really the repo

# (description, agent | None = main session, tool, input, "ok" | "no")
CASES = [
    # ── Blocked: push / merge / main, by any route ──
    ("git push", I, *bash("git push origin feat/workflow-x"), "no"),
    ("git -C folder push (the classic hole)", I, *bash(f"git -C {W} push"), "no"),
    ("git --no-pager -C x push", I, *bash("git --no-pager -C x push"), "no"),
    ("git -c alias.p=push p", I, *bash("git -c alias.p=push p"), "no"),
    ("git --config-env=alias.", I, *bash("git --config-env=alias.p=X p"), "no"),
    ("GIT_CONFIG_COUNT in the environment", I,
     *bash("GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=alias.p GIT_CONFIG_VALUE_0=push git p"), "no"),
    ("git config alias.", I, *bash("git config --global Alias.p push"), "no"),
    ("git config user.name (no alias)", I, *bash("git config user.name"), "ok"),
    ("git push inside $(…)", I, *bash("echo $(git push)"), "no"),
    ("git push inside `…`", I, *bash("echo `git push`"), "no"),
    ("git $(echo push)", I, *bash("git $(echo push)"), "no"),
    ("program is a substitution", I, *bash("$(echo git) push"), "no"),
    ("eval git push", I, *bash("eval \"git push\""), "no"),
    ("sh -lc git push", I, *bash("sh -lc 'git push'"), "no"),
    ("bash -o pipefail -c", I, *bash("bash -o pipefail -c 'git push'"), "no"),
    ("bash <(…)", I, *bash("bash <(echo 'git push')"), "no"),
    ("… | sh /dev/stdin", I, *bash("echo 'git push' | sh /dev/stdin"), "no"),
    ("a shell reading a pipe", I, *bash("cat x.sh | bash"), "no"),
    ("a shell with a heredoc", I, *bash("bash <<'EOF'\nls\nEOF"), "no"),
    ("env -S 'git push'", I, *bash("env -S 'git push'"), "no"),
    ("env -iS 'git push'", I, *bash("env -iS 'git push'"), "no"),
    ("env --split-string=", I, *bash("env --split-string='git push origin x'"), "no"),
    ("env -u HOME ls (no -S)", I, *bash("env -u HOME ls"), "ok"),
    ("function f { git push; }", I, *bash("function f { git push; }"), "no"),
    ("\"$@\" as the program", I, *bash("f(){ \"$@\"; }; f git push"), "no"),
    ("nohup … &", I, *bash("nohup git push &"), "no"),
    ("timeout 10 git push", I, *bash("timeout 10 git push"), "no"),
    ("xargs git (subcommand on stdin)", I, *bash("echo push | xargs git"), "no"),
    ("xargs -n1 git push", I, *bash("echo x | xargs -n1 git push"), "no"),
    ("variable holding git", I, *bash("X=git; $X push"), "no"),
    ("variable from $(…) as program", I, *bash("V=$(which git); $V push"), "no"),
    ("loop variable as program", I, *bash("for f in a b; do $f; done"), "no"),
    ("do git push (loop)", I, *bash("for i in 1 2; do git push; done"), "no"),
    ("then git push (if)", I, *bash("if true; then git push; fi"), "no"),
    ("(git push) in a subshell", I, *bash("(cd x && git push)"), "no"),
    ("{ git push; } grouped", I, *bash("{ git push; }"), "no"),
    ("unclosed quotes", I, *bash("echo 'x"), "no"),
    ("git merge", I, *bash("git merge main"), "no"),
    ("gh pr merge", I, *bash("gh pr merge 23 --squash"), "no"),
    ("gh pr close", I, *bash("gh pr close 23"), "no"),
    ("git switch main", I, *bash(f"git -C {W} switch main"), "no"),
    ("git checkout -b feat/x", I, *bash("git checkout -b feat/x"), "ok"),
    ("git branch -D", I, *bash("git branch -D feat/x"), "no"),
    ("git worktree remove", I, *bash(f"git worktree remove {W}"), "no"),
    ("git reset --hard", I, *bash("git reset --hard HEAD~1"), "no"),
    ("git reset --har (prefix)", I, *bash("git reset --har"), "no"),
    ("git reset --soft", I, *bash("git reset --soft HEAD~1"), "ok"),
    # ── Parallel discipline: only YOUR files ──
    ("git add -A", I, *bash("git add -A"), "no"),
    ("git add --al (prefix)", I, *bash("git add --al"), "no"),
    ("git add -u", I, *bash("git add -u"), "no"),
    ("git stage -A", I, *bash("git stage -A"), "no"),
    ("git -C folder add .", I, *bash(f"git -C {W} add ."), "no"),
    ("git add -A limited to paths", I, *bash("git add -A src/a docs/X.md && git commit -qm x"), "ok"),
    ("git add by name", I, *bash(f"git -C {W} add src/a.py src/b.py"), "ok"),
    ("git commit -a", I, *bash("git commit -a -m x"), "no"),
    ("git commit -am", I, *bash("git commit -am 'x'"), "no"),
    ("git commit --al", I, *bash("git commit --al -m x"), "no"),
    ("commit -m mentioning «add -A»", I, *bash("git commit -m 'forbid git add -A and commit -a'"), "ok"),
    # ── Protected (shared-state) scripts: running them, by any route ──
    ("protected as a program", I, *bash(f"./{P_SCRIPT} --prod"), "no"),
    ("protected with bash", I, *bash(f"bash {P_SCRIPT}"), "no"),
    ("protected after cd &&", I, *bash(f"cd /repo && ./{P_SCRIPT} x"), "no"),
    ("protected inside bash -c", I, *bash(f"bash -c \"./{P_SCRIPT} x\""), "no"),
    ("protected with uv run", I, *bash(f"uv run {P_SCRIPT} x"), "no"),
    ("protected in $(…)", I, *bash(f"echo $(./{P_SCRIPT} x)"), "no"),
    ("protected with env X=1", I, *bash(f"env X=1 ./{P_SCRIPT} x"), "no"),
    ("protected via function", I, *bash(f"function d {{ ./{P_SCRIPT} x; }}; d"), "no"),
    ("protected via find -exec", I, *bash(f"find . -name x -exec ./{P_SCRIPT} {{}} \\;"), "no"),
    ("symlink to protected, run", I, *bash(LINK), "no"),
    ("symlink to protected, with bash", I, *bash(f"bash {LINK}"), "no"),
    ("ln -s protected + run", I, *bash(f"ln -s ../{P_SCRIPT} scripts/a.sh; ./scripts/a.sh"), "no"),
    ("cp protected elsewhere", I, *bash(f"cp {P_SCRIPT} scripts/b.sh"), "no"),
    ("cat protected > x.sh", I, *bash(f"cat {P_SCRIPT} > scripts/zz.sh && bash scripts/zz.sh"), "no"),
    ("tee x.sh < protected", I, *bash(f"tee scripts/zz.sh < {P_SCRIPT}"), "no"),
    ("cat protected | tee x.sh", I, *bash(f"cat {P_SCRIPT} | tee scripts/zz.sh >/dev/null"), "no"),
    ("grep protected > /tmp/g.txt", I, *bash(f"grep -n set {P_SCRIPT} > /tmp/sdd-x/g.txt"), "ok"),
    ("tee of a normal log", I, *bash("make test 2>&1 | tee /tmp/sdd-x/test.log"), "ok"),
    ("node -e execSync(protected)", I, *bash(f"node -e \"require('child_process').execSync('{P_SCRIPT}')\""), "no"),
    ("python3 -c subprocess(protected)", I, *bash(f"python3 -c 'import os; os.system(\"{P_SCRIPT}\")'"), "no"),
    ("perl -e exec protected", I, *bash(f"perl -e 'exec \"{P_SCRIPT}\"'"), "no"),
    ("read a protected script", I, *bash(f"cat {P_SCRIPT} | head -20"), "ok"),
    ("git add naming protected", I, *bash(f"git -C {W} add {P_SCRIPT}"), "ok"),
    ("commit -m naming protected", I, *bash(f"git commit -m \"guard: {P_SCRIPT}; git push\""), "ok"),
    ("commit with a heredoc naming everything", I, *bash(HEREDOC_COMMIT), "ok"),
    ("terraform apply", I, *bash("terraform apply -auto-approve"), "no"),
    ("terraform plan", I, *bash("terraform plan"), "ok"),
    # ── Interpreters reading what can't be analyzed ──
    ("python - with heredoc", I, *bash("python3 - <<'EOF'\nprint(1)\nEOF"), "no"),
    ("python reading a pipe", I, *bash("echo 'print(1)' | python3"), "no"),
    ("node reading a heredoc", I, *bash("node <<'EOF'\nrequire('x')\nEOF"), "no"),
    ("python -m pytest", I, *bash("python3 -m pytest -q tests/"), "ok"),
    ("python script", I, *bash("python3 scripts/train.py --epochs 1"), "ok"),
    ("python -c harmless", I, *bash("python3 -c 'print(1)'"), "ok"),
    ("node --version", I, *bash("node --version"), "ok"),
    ("node -e with process.env", I, *bash("node -e \"console.log(process.env.HOME)\""), "ok"),
    # ── Secrets ──
    ("cat .env", I, *bash("cat .env"), "no"),
    ("cat app/.env.local", I, *bash("cat app/.env.local"), "no"),
    ("source .env", I, *bash("source .env && ls"), "no"),
    ("< .env", I, *bash("grep URL < .env"), "no"),
    ("$(cat .env)", I, *bash("echo \"$(cat ../../.env)\""), "no"),
    ("cat app/.env*", I, *bash("cat app/.env*"), "no"),
    ("cat .en?", I, *bash("cat .en?"), "no"),
    ("cat {.env,x}", I, *bash("cat {.env,x}"), "no"),
    ("node -e reads .env", I, *bash("node -e \"require('fs').readFileSync('.env')\""), "no"),
    ("python -c dotenv", I, *bash("python3 -c 'import dotenv; dotenv.load_dotenv()'"), "no"),
    ("ls .env* (listing isn't reading)", I, *bash("ls -la .env* 2>/dev/null"), "ok"),
    ("find -name '.e*' (a find pattern)", I, *bash(f"find {W} -maxdepth 2 -name '.e*'"), "ok"),
    (".env.example isn't secret", I, *bash("cat .env.example"), "ok"),
    # ── Dependencies ──
    ("npm install pkg", I, *bash("npm install foo"), "no"),
    ("npm i -D pkg", I, *bash("cd app && npm i -D foo"), "no"),
    ("npm install --prefix x pkg", I, *bash("npm install --prefix /tmp/x foo"), "no"),
    ("npm install (lockfile only)", I, *bash("npm install"), "ok"),
    ("npm ci", I, *bash("npm ci"), "ok"),
    ("pip install pkg", I, *bash("pip install requests"), "no"),
    ("pip install -r requirements.txt", I, *bash("pip install -r requirements.txt"), "ok"),
    ("pip install -e .", I, *bash("pip3 install -e ."), "ok"),
    ("python -m pip install pkg", I, *bash("python3 -m pip install torch"), "no"),
    ("python -m pip install -r", I, *bash("python3 -m pip install -r requirements.txt"), "ok"),
    ("uv add pkg", I, *bash("uv add numpy"), "no"),
    ("uv sync", I, *bash("uv sync"), "ok"),
    ("conda install pkg", I, *bash("conda install -n ml -c conda-forge opencv"), "no"),
    ("conda install --file", I, *bash("conda install --file env.txt"), "ok"),
    # ── Recursive deletes, resolved against the real cwd (subagents start at the root) ──
    ("rm -rf /", I, *bash("rm -rf /"), "no"),
    ("rm -rf ~", I, *bash("rm -rf ~"), "no"),
    ("rm -fr ..", I, *bash("rm -fr .."), "no"),
    ("rm -rf *", I, *bash("rm -rf *"), "no"),
    ("rm -rf $X with no value", I, *bash("rm -rf $UNKNOWN"), "no"),
    ("cwd root: rm -rf src", I, *bash("rm -rf src"), "no"),
    ("cwd root: cd app && rm -rf build", I, *bash("cd app && rm -rf build"), "no"),
    ("cwd own folder: rm -rf build dist", I, *bash_in(W, "rm -rf build dist"), "ok"),
    ("cwd own folder: rm -rf ../other", I, *bash_in(W, "rm -rf ../other"), "no"),
    ("cwd own folder: rm -rf .", I, *bash_in(W, "rm -rf ."), "no"),
    ("cd - then rm -rf relative", I, *bash_in(W, "cd - && rm -rf src"), "no"),
    ("rm -rf after cd to own folder", I, *bash(f"cd {W}/app && rm -rf build"), "ok"),
    ("rm -rf absolute in own folder", I, *bash(f"rm -rf {os.path.realpath(ROOT)}/{W}/build"), "ok"),
    ("rm -rf going up with ..", I, *bash(f"rm -rf {W}/../../other"), "no"),
    ("rm -rf in $TMPDIR", I, *bash("rm -rf \"$TMPDIR/sdd-x\""), "ok"),
    # ── The guard's own files (main checkout) ──
    ("sed -i on the main permissions.json", I, *bash("sed -i '' 's/a/b/' .claude/permissions.json"), "no"),
    ("cp over the main guard", I, *bash("cp /tmp/g.py .claude/hooks/agent_guard.py"), "no"),
    ("> main permissions.json", I, *bash("echo {} > .claude/permissions.json"), "no"),
    ("sed -i on a worktree's permissions.json", I, *bash(f"sed -i '' 's/a/b/' {W}/.claude/permissions.json"), "ok"),
    ("> a worktree's settings.json", I, *bash(f"echo {{}} > {W}/.claude/settings.json"), "ok"),
    ("Edit the main guard", I, *write(".claude/hooks/agent_guard.py"), "no"),
    ("cp over the main OpenCode adapter", I, *bash("cp /tmp/x.js .opencode/plugins/sdd.js"), "no"),
    ("> main opencode.json", I, *bash("echo {} > opencode.json"), "no"),
    ("sed -i on a main OpenCode agent", I, *bash("sed -i 's/deny/allow/' .opencode/agents/reviewer.md"), "no"),
    ("rm the main .mcp.json", I, *bash("rm .mcp.json"), "no"),
    ("sed -i on a worktree's OpenCode adapter", I, *bash(f"sed -i 's/a/b/' {W}/.opencode/plugins/sdd.js"), "ok"),
    ("sed -i on the main rules", I, *bash("sed -i 's/a/b/' .claude/rules/workflow.md"), "no"),
    ("> main core.lock.json", I, *bash("echo {} > .claude/core.lock.json"), "no"),
    ("sdd-base: core files in a feature folder", I, *write(f"{W}/.claude/hooks/agent_guard.py"), "ok"),
    # ── The project's settings: not for subagents, here or in a feature folder ──
    ("Write sdd.config.json in its folder", I, *write(f"{W}/sdd.config.json"), "no"),
    ("Write the main sdd.config.json", I, *write("sdd.config.json"), "no"),
    ("> sdd.config.json in its folder", I, *bash_in(W, "echo {} > sdd.config.json"), "no"),
    ("sed -i sdd.config.json", I, *bash(f"sed -i 's/a/b/' {W}/sdd.config.json"), "no"),
    ("reading sdd.config.json", I, *bash("cat sdd.config.json && git add sdd.config.json"), "ok"),
    ("main: Write sdd.config.json", None, *write("sdd.config.json"), "ok"),
    # ── Normal work passes ──
    ("tests + lint", I, *bash(f"cd {W} && make test && npx eslint . --max-warnings 0"), "ok"),
    ("git status / diff / log", I, *bash("git status && git diff main...HEAD && git log --oneline -3"), "ok"),
    ("kill by own port", I, *bash("lsof -ti tcp:3112 -sTCP:LISTEN | xargs kill"), "ok"),
    ("path in a variable: S=…; $S/x.sh", I, *bash("S=/tmp/sdd-x; $S/probe.sh | tee $S/b.txt"), "ok"),
    ("$TMPDIR in the program", I, *bash("$TMPDIR/sdd-x/probe.sh"), "ok"),
    ("quoted parens inside $(…)", I, *bash("for f in *.py; do echo \"$(grep -c 'f(' $f)\"; done"), "ok"),
    ("arithmetic $(( $(…) - a ))", I, *bash("a=1; echo \"n=$(( $(wc -l < x.txt) - a ))\""), "ok"),
    # ── Edits ──
    ("implementer edits in its folder", I, *write(f"{W}/src/a.py"), "ok"),
    ("implementer edits in /tmp", I, *write("/tmp/sdd-x/a.txt"), "ok"),
    ("implementer edits outside", I, *write("src/a.py"), "no"),
    ("implementer edits .env in its folder", I, *write(f"{W}/.env"), "no"),
    ("planner writes plan.md", PL, *write("areas/workflow/open/x/plan.md"), "ok"),
    ("planner writes plan.md in a folder", PL, *write(f"{W}/areas/workflow/open/x/plan.md"), "ok"),
    ("planner writes plan.md (hyphenated area/slug)", PL, *write(f"{W}/areas/data-sync/open/a-b/plan.md"), "ok"),
    ("planner writes spec.md", PL, *write(f"{W}/areas/workflow/open/x/spec.md"), "no"),
    ("planner writes a closed spec", PL, *write(f"{W}/areas/workflow/done/2026-01-x.md"), "no"),
    ("planner writes the area README", PL, *write(f"{W}/areas/workflow/README.md"), "no"),
    ("planner writes the plan template", PL, *write("areas/_template/plan.md"), "no"),
    ("planner writes a nested plan.md", PL, *write("areas/workflow/open/x/y/plan.md"), "no"),
    ("planner writes HISTORY", PL, *write("areas/HISTORY.md"), "no"),
    ("planner writes the old specs/ path", PL, *write("specs/012-x/plan.md"), "no"),
    ("planner uses the terminal", PL, *bash("ls"), "no"),
    ("reviewer edits", R, *write(f"{W}/src/a.py"), "no"),
    ("other subagent: push", "general-purpose", *bash("git push"), "no"),
    ("other subagent: edits in a folder", "general-purpose", *write(f"{W}/src/a.py"), "ok"),
    ("subagent with only agent_id", "", *bash("git push"), "no"),
    ("Read isn't checked", I, "Read", {"file_path": "src/a.py"}, "ok"),
    # ── Reviewer: read-only ──
    ("reviewer git add", R, *bash("git add x"), "no"),
    ("reviewer git stash", R, *bash("git stash"), "no"),
    ("reviewer git checkout branch", R, *bash("git checkout feat/x"), "no"),
    ("reviewer > file", R, *bash("echo x > f.txt"), "no"),
    ("reviewer > /tmp", R, *bash("echo x > /tmp/x"), "ok"),
    ("reviewer > $TMPDIR", R, *bash("make report > \"$TMPDIR/sdd-reviewer/r.txt\""), "ok"),
    ("reviewer > $S with temp S", R, *bash("S=/tmp/rev-x; mkdir -p $S; ls > $S/l.txt"), "ok"),
    ("reviewer 2>&1 and 2>/dev/null", R, *bash("ls 2>&1 | head; ls x 2>/dev/null"), "ok"),
    ("reviewer node -e with =>", R, *bash("node -e \"[1].map(a => a)\""), "ok"),
    ("reviewer sed -i", R, *bash("sed -i '' 's/a/b/' src/a.py"), "no"),
    ("reviewer sed -i in /tmp", R, *bash("sed -i '' 's/a/b/' /tmp/rev/a.py"), "ok"),
    ("reviewer perl -pi", R, *bash("perl -pi -e 's/a/b/' src/a.py"), "no"),
    ("reviewer perl -pi in /tmp", R, *bash("perl -pi -e 's/a/b/' /tmp/rev/a.py"), "ok"),
    ("reviewer tee", R, *bash("ls | tee out.txt"), "no"),
    ("reviewer tee to /tmp", R, *bash("ls | tee /tmp/sdd-reviewer/x.txt"), "ok"),
    ("reviewer rm", R, *bash("rm src/a.py"), "no"),
    ("reviewer touch", R, *bash("touch src/x.py"), "no"),
    ("reviewer mv from /tmp into the repo", R, *bash("mv /tmp/a.py src/a.py"), "no"),
    ("reviewer rm in $TMPDIR", R, *bash("rm -rf \"$TMPDIR/sdd-reviewer-012\""), "ok"),
    ("reviewer cp inside the repo", R, *bash("cp src/a.py src/b.py"), "no"),
    ("reviewer cp to /tmp", R, *bash("cp src/a.py /tmp/rev/a.py"), "ok"),
    ("reviewer cp to the /tmp root", R, *bash("cp src/a.py /tmp/"), "ok"),
    ("reviewer rsync to /tmp", R, *bash("rsync -a src/ /tmp/rev/src/"), "ok"),
    ("reviewer cd /tmp && relative writes", R, *bash("cd /tmp/rev && cp a.py b.py && perl -0pi -e 's/a/b/' b.py"), "ok"),
    ("reviewer: the cd in ( ) doesn't leak", R, *bash("(cd /tmp/rev && ls); touch src/x.py"), "no"),
    ("reviewer removes a link (not its target) in /tmp", R, *bash(f"rm {LINKS}/link-to-repo"), "ok"),
    ("reviewer: /tmp/link-to-repo/x isn't temporary", R, *bash(f"touch {LINKS}/link-to-repo/x.py"), "no"),
    ("reviewer worktree.sh", R, *bash("scripts/worktree.sh 999-x"), "no"),
    # ── Reader: the same read-only rules as the reviewer (one case per reviewer-* rule) ──
    ("reader edits", RD, *write(f"{W}/src/a.py"), "no"),
    ("reader git add", RD, *bash("git add x"), "no"),
    ("reader git checkout branch", RD, *bash("git checkout feat/x"), "no"),
    ("reader sed -i", RD, *bash("sed -i '' 's/a/b/' src/a.py"), "no"),
    ("reader perl -pi", RD, *bash("perl -pi -e 's/a/b/' src/a.py"), "no"),
    ("reader tee", RD, *bash("ls | tee out.txt"), "no"),
    ("reader rm", RD, *bash("rm src/a.py"), "no"),
    ("reader cp inside the repo", RD, *bash("cp src/a.py src/b.py"), "no"),
    ("reader worktree.sh", RD, *bash("scripts/worktree.sh 999-x"), "no"),
    ("reader --fix", RD, *bash("npx eslint src --fix"), "no"),
    ("reader > file", RD, *bash("echo x > f.txt"), "no"),
    ("reader npm ci", RD, *bash("npm ci"), "no"),
    ("reader cat .env", RD, *bash("cat .env"), "no"),
    ("reader grep | tail", RD, *bash("grep -n x src/a.py | tail -5"), "ok"),
    ("reader > /tmp", RD, *bash("make report > /tmp/sdd-reader/r.txt"), "ok"),
    ("reader cp to /tmp", RD, *bash("cp src/a.py /tmp/sdd-reader/a.py"), "ok"),
    # ── pr_wait.sh: watching the CI is fine; --merge (merging) is the orchestrator's ──
    ("pr_wait --merge", I, *bash("scripts/pr_wait.sh 30 --merge"), "no"),
    ("bash pr_wait --mer (abbreviated)", I, *bash("bash scripts/pr_wait.sh 30 --mer"), "no"),
    ("pr_wait --merge=1", I, *bash("scripts/pr_wait.sh 30 --merge=1"), "no"),
    ("pr_wait \"$FLAG\" (unreadable)", I, *bash("scripts/pr_wait.sh 30 \"$FLAG\""), "no"),
    ("cwd its folder: ./scripts/pr_wait --merge", I, *bash_in(W, "./scripts/pr_wait.sh 30 --merge"), "no"),
    ("bash -c pr_wait --merge", I, *bash("bash -c 'scripts/pr_wait.sh 30 --merge'"), "no"),
    ("reviewer pr_wait --merge in the background", R, *bash("nohup scripts/pr_wait.sh 30 --merge &"), "no"),
    ("pr_wait $(echo --merge)", I, *bash("scripts/pr_wait.sh 30 $(echo --merge)"), "no"),
    ("pr_wait `echo --merge`", I, *bash("scripts/pr_wait.sh 30 `echo --merge`"), "no"),
    ("xargs pr_wait (args from stdin)", I, *bash("echo 30 --merge | xargs scripts/pr_wait.sh"), "no"),
    ("xargs -I{} pr_wait 30 {}", I, *bash("echo --merge | xargs -I{} scripts/pr_wait.sh 30 {}"), "no"),
    ("find -exec pr_wait {}", I, *bash("find . -name x -exec scripts/pr_wait.sh 30 {} ;"), "no"),
    ("cat pr_wait | bash -s --merge", I, *bash("cat scripts/pr_wait.sh | bash -s 30 --merge"), "no"),
    ("sh -xs (stdin with other flags)", I, *bash("sh -xs 30 < scripts/pr_wait.sh"), "no"),
    ("pr_wait without --merge", I, *bash("scripts/pr_wait.sh 30"), "ok"),
    ("reviewer pr_wait without --merge", R, *bash(f"bash {W}/scripts/pr_wait.sh 30"), "ok"),
    ("pr_wait --m… isn't another flag: --mode", I, *bash("scripts/pr_wait.sh 30 --mode"), "ok"),
    ("main session: pr_wait --merge", None, *bash("scripts/pr_wait.sh 30 --merge"), "ok"),
    ("reviewer baseline.sh", R, *bash("scripts/baseline.sh"), "ok"),
    ("reviewer npm ci", R, *bash("npm ci"), "no"),
    ("reviewer uv sync", R, *bash("uv sync"), "no"),
    ("reviewer --fix", R, *bash("npx eslint src --fix"), "no"),
    ("reviewer prettier --write", R, *bash("npx prettier --write src"), "no"),
    ("reviewer git push (common rule)", R, *bash("git push"), "no"),
    ("reviewer git diff + tests", R, *bash("git diff main...HEAD && make test"), "ok"),
    # ── Main session: the guard doesn't touch it ──
    ("main: git push", None, *bash("git push"), "ok"),
    ("main: protected script", None, *bash(f"./{P_SCRIPT}"), "ok"),
    ("main: edits outside", None, *write("src/a.py"), "ok"),
]


def payload(agent, tool, inp, root):
    # The agent's cwd: the root by default (where subagents start), or `_cwd` relative to it.
    cwd = os.path.join(root, inp["_cwd"]) if "_cwd" in inp else root
    inp = {k: v for k, v in inp.items() if k != "_cwd"}
    d = {"tool_name": tool, "tool_input": inp, "cwd": cwd, "session_id": "selftest"}
    if agent is not None:
        d["agent_id"] = "a1"
        if agent:
            d["agent_type"] = agent
    return d


def run_hook(d, root, perms=None, hook=HOOK, main_rule=True, env=None, flags=()):
    """Exit code of the real guard (subprocess), the way Claude Code calls it. `main_rule=False`
    adds --no-main-rule: per-role cases don't depend on whether the root is the main checkout."""
    cmd = ([sys.executable, hook] + (["--permissions", perms] if perms else [])
           + ([] if main_rule else ["--no-main-rule"]) + list(flags))
    r = subprocess.run(cmd, input=json.dumps(d), capture_output=True, text=True,
                       env=dict(os.environ, CLAUDE_PROJECT_DIR=root, **(env or {})), timeout=20)
    return r.returncode, r.stderr.strip()


def load_guard():
    spec = importlib.util.spec_from_file_location("agent_guard", HOOK)
    g = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(g)
    return g


def corpus(path, old, old_root, out):
    """This guard vs another one (e.g. main's) over real commands ({agent_type, command} per line)."""
    g = load_guard()
    perms = g.load(PERMISSIONS)
    root = os.path.realpath(old_root)  # same root for both (in Claude Code, CLAUDE_PROJECT_DIR)
    new_blocks, freed, total = [], [], 0
    with open(path, encoding="utf-8") as f:
        for line in f:
            if not line.strip():
                continue
            c = json.loads(line)
            total += 1
            d = payload(c["agent_type"], "Bash", {"command": c["command"]}, root)
            new = g.decide(d, perms, root)
            code, err = run_hook(d, old_root, hook=old)
            if new and code != 2:
                new_blocks.append((c, new))
            elif code == 2 and not new:
                freed.append((c, err))
    with open(out, "w", encoding="utf-8") as f:
        for title, lst in (("NEW BLOCKS", new_blocks), ("FREED (the old one blocked)", freed)):
            f.write(f"##### {title}: {len(lst)}\n")
            for c, m in lst:
                f.write(f"[{c['agent_type']}] {c['command']}\n    → {m}\n\n")
    print(f"Corpus: {total} commands · new blocks {len(new_blocks)} · freed {len(freed)} → {out}")
    return 0


def main_checkout_repos(tmp):
    """Throwaway repos: `repo` (this "project's" main checkout, on main) with a worktree in
    repo/.worktrees/x (the real layout), `other` (ANOTHER repo's main checkout, unrelated) and
    `trunk` (a project whose main branch is called trunk). → (repo, worktree, other, trunk)."""
    rp, wt = os.path.join(tmp, "repo"), os.path.join(tmp, "repo", ".worktrees", "x")
    other, trunk = os.path.join(tmp, "other"), os.path.join(tmp, "trunk")
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@t")
    for args in (["init", "-q", "-b", "main", rp], ["-C", rp, "-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "x"],
                 ["-C", rp, "worktree", "add", "-q", "-b", "feat/x", wt],
                 ["init", "-q", "-b", "main", other], ["-C", other, "-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "x"],
                 ["init", "-q", "-b", "trunk", trunk], ["-C", trunk, "-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "x"]):
        subprocess.run(["git", *args], check=True, capture_output=True, env=env)
    return tuple(os.path.realpath(p) for p in (rp, wt, other, trunk))


def main_checkout_cases(rp, wt, other):
    # (description, agent | None = main session, cwd, command, "ok" | "no"); the root is `rp`.
    return [
        ("main: git switch -c x", None, rp, "git switch -c x", "no"),
        ("main: git checkout feat/x", None, rp, "git checkout feat/x", "no"),
        ("main: git switch - (the previous branch)", None, rp, "git switch -", "no"),
        ("main: git checkout -qb x (short cluster)", None, rp, "git checkout -qb x", "no"),
        ("main: git switch --create=x", None, rp, "git switch --create=x", "no"),
        ("main: git checkout --detach", None, rp, "git checkout --detach", "no"),
        ("main: cd to a folder that doesn't exist yet", None, rp, "mkdir -p s && cd s && git checkout -b x", "no"),
        ("main: git switch main", None, rp, "git switch main", "ok"),
        ("main: git checkout -- file", None, rp, "git checkout -- a.txt", "ok"),
        ("main: git checkout . (restore files)", None, rp, "git checkout .", "ok"),
        ("main: git status && git pull", None, rp, "git status && git pull", "ok"),
        ("worktree: git switch -c y", None, wt, "git switch -c y", "ok"),
        ("worktree: cd to a new folder && git switch -c y", None, wt, "mkdir -p n && cd n && git switch -c y", "ok"),
        ("worktree: git -C <main> switch x", None, wt, f"git -C {rp} switch x", "no"),
        ("worktree: cd <main> && git checkout x", None, wt, f"cd {rp} && git checkout x", "no"),
        ("worktree: git -C <main> pull", None, wt, f"git -C {rp} pull", "ok"),
        ("implementer in its worktree: git switch -c y", I, wt, "git switch -c y", "ok"),
        ("implementer: git -C <main> checkout -b x", I, wt, f"git -C {rp} checkout -b x", "no"),
        ("another repo's main checkout: git -C <other> switch -c x", None, rp, f"git -C {other} switch -c x", "ok"),
        ("another repo's main checkout: cd <other> && git checkout -b x", None, wt,
         f"cd {other} && git checkout -b x", "ok"),
        ("implementer: another repo's main checkout", I, wt, f"git -C {other} switch -c x", "ok"),
    ]


# ── Core files: locked outside sdd-base ──

CORE = [".claude/hooks/agent_guard.py", ".claude/permissions.json", ".github/workflows/sdd.yml",
        "areas/README.md", "scripts/setup.sh", "scripts/verify/README.md"]
MINE = ["AGENTS.md", "scripts/mine.sh", "sdd.config.json", "src/a.py"]


def lock_text(files=CORE):
    return json.dumps({"core_id": "0", "files": {f: "0" for f in files}})


def project(path, origin, lock):
    """A throwaway project on main, with a feature folder in .worktrees/x (the real layout)."""
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@t")
    names = CORE + MINE + ([".claude/core.lock.json"] if lock else [])
    for f in names:
        os.makedirs(os.path.dirname(os.path.join(path, f)), exist_ok=True)
        with open(os.path.join(path, f), "w") as out:
            out.write(lock if f.endswith("core.lock.json") else "a\n")
    for args in (["init", "-q", "-b", "main"], ["add", *names], ["-c", "commit.gpgsign=false", "commit", "-qm", "x"],
                 ["worktree", "add", "-q", "-b", "feat/x", ".worktrees/x"],
                 *([["remote", "add", "origin", origin]] if origin else [])):
        subprocess.run(["git", "-C", path, *args], check=True, capture_output=True, env=env)
    return os.path.realpath(path)


# What writes a file. {f} = the file, {d} its folder, {n} its name, {w} the checkout, {r} = {f} inside
# {w}. Each one runs on a core file (blocked) and on one of the project's (passes), at the root and
# in a feature folder, by the main session and by an implementer. The first word names the writer:
# the mutation removes them one by one.
WRITES = [
    ("redirect", "echo x > {f}"), ("redirect", "echo x >> {f}"), ("redirect", "echo x >| {f}"),
    ("redirect", "ls &> {f}"), ("redirect", "bash -c 'ls' > {f}"), ("redirect", "bash -c 'echo x > {f}'"),
    ("redirect", "cd {d} && echo x > {n}"), ("redirect", "F={f}; echo x > \"$F\""), ("redirect", "echo \"$(date > {f})\""),
    ("redirect", "cat > {f} <<'EOF'\nx\nEOF"),
    ("sed", "sed -i 's/a/b/' {f}"), ("sed", "sed -i '' 's/a/b/' {f}"), ("sed", "sed -ni -e p {f}"),
    ("sed", "sed --in-place=.bak -e s/a/b/ {f}"), ("sed", "find . -name x -exec sed -i s/a/b/ {f} \\;"),
    ("perl", "perl -pi -e 's/a/b/' {f}"), ("perl", "perl -MList::Util -i.bak -pe 's/a/b/' {f}"),
    ("ruby", "ruby -i -pe '$_.upcase!' {f}"),
    ("tee", "echo x | tee -a {f}"), ("truncate", "truncate -s 0 {f}"), ("touch", "touch {f}"),
    ("dd", "dd if=/dev/zero of={f} count=1"),
    ("rm", "rm -f {f}"), ("rm", "rm -- {f}"), ("rm", "rm {d}/{{zz,{n}}}"), ("unlink", "unlink {f}"), ("shred", "shred -n 1 -u {f}"),
    ("mv", "mv {f} /tmp/sdd-x"), ("mv", "mv /tmp/sdd-x {f}"), ("mv", "mv /tmp/sdd-x/{n} {d}"),
    ("git rm", "git -C {w} rm -q {r}"), ("git mv", "git -C {w} mv {r} src/zz"), ("git mv", "git -C {w} mv -f src/a.py {r}"),
    ("cp", "cp /tmp/sdd-x {f}"), ("cp", "cp /tmp/sdd-x/{n} {d}/"), ("cp", "cp -t {d} /tmp/sdd-x/{n}"),
    ("ln", "ln -sf /tmp/sdd-x {f}"), ("install", "install -m 755 /tmp/sdd-x {f}"),
    ("rsync", "rsync -a -e ssh h:/x/{n} {d}/"),
    ("git checkout", "git -C {w} checkout v1 -- {r}"), ("git checkout", "git -C {w} checkout HEAD~3 {r}"),
    ("git restore", "git -C {w} restore --source v1 {r}"), ("git restore", "git -C {w} restore -s v1 -- {r}"),
]
WRITERS = list(dict.fromkeys(w for w, _ in WRITES))


# A whole tree copied over the checkout. {s} = a folder with scripts/: in one no file would land on
# a core path (passes), in the other just one would (blocked, and the message names that one).
TREES = ["cp -r {s}/scripts {w}.", "cp -r {s}/. {w}.", "cp -a {s}/* {w}.", "cp -rt {w}. {s}/scripts", "mv {s}/scripts {w}.",
         "rsync -a {s}/ {w}.", "rsync -a {s}/scripts/ {w}scripts"]


def core_cases(rp, wt, base, bare, nolock, badlock, trees):
    """[(description, project, agent | None, tool, input, cwd, "core" | "ok" | "no")]; "core" =
    blocked, and by the core rule. `trees`: the two sources of TREES, (without, with) a core file."""
    out = []

    def add(desc, tool_inp, expected, agent=None, proj=rp, cwd=None):
        out.append((desc, proj, agent, *tool_inp, cwd or proj, expected))
    for agent in (None, I):
        for where in ("", ".worktrees/x/"):
            for f, expected in (("scripts/setup.sh", "core"), ("scripts/mine.sh", "ok")):
                for _, t in WRITES:
                    if "HEAD~3" in t and not where:
                        continue  # without `--`, the main-checkout rule already takes it for a branch
                    cmd = t.format(f=where + f, d=where + "scripts", n=os.path.basename(f), w=where or ".", r=f)
                    add(f"{where}{f}", bash(cmd), expected, agent)
            for tool in ("Edit", "Write", "MultiEdit"):
                for f in (*CORE, ".claude/core.lock.json"):
                    add(f"{tool} a core file", (tool, {"file_path": where + f}), "core", agent)
            add("NotebookEdit", ("NotebookEdit", {"notebook_path": f"{rp}/{where}scripts/setup.sh"}), "core", agent)
            # A folder that holds core files, wildcards, a whole tree copied over it.
            for cmd in ("rm -r {w}scripts", "rm -rf {w}.claude", "rm {w}scripts/*.sh", "rm -rf {w}scri*", "mv {w}areas /tmp/sdd-x",
                        "cp -r /tmp/x/scripts {w}.", "cp -r /tmp/x/. {w}.", "cp -r /tmp/x/. {w}scripts", "rsync -a /tmp/x/ {w}scripts",
                        "cp /tmp/none/*.sh {w}scripts/"):
                add("folder or wildcard", bash(cmd.format(w=where)), "core", agent)
            for cmd in TREES:
                for source, expected in zip(trees, ("ok", "core")):
                    add("a tree looked into", bash(cmd.format(s=source, w=where)), expected, agent)
            add("rsync --delete removes what the source lacks", bash(f"rsync -a --delete {trees[0]}/scripts/ {where}scripts"), "core", agent)
            add("git checkout v1 -- .", bash(f"git -C {where or '.'} checkout v1 -- ."), "core", agent)
    for f in MINE:
        add("main edits a project file", write(f), "ok")
        add("main edits a project file in a folder", write(f".worktrees/x/{f}"), "ok")
    add("implementer edits a project file in its folder", write(".worktrees/x/src/a.py"), "ok", I)
    # The main session's daily work: nothing here may be blocked.
    for cmd in (
        "cat {c}", "grep -n '>' {c}", "grep \">\" {c} | head", "sed -n 1,5p {c}", "sed 's/a/b/' {c} > /tmp/sdd-x", "awk '/a/ > 1' {c}",
        "perl -MFile::Spec -ne print {c}", "perl -ne 'print if /i/' {c}", "diff {c} /tmp/sdd-x", "cp {c} /tmp/sdd-x", "cp {c}{{,.bak}}",
        "rsync -a scripts/ /tmp/sdd-x/", "rsync -avn /tmp/x/ scripts/", "ln -s ../scripts/setup.sh src/link", "head -3 < {c}",
        "ls -la {c}; echo done # copy it -> {c}", "ls # don't touch {c}\necho 'x'", "echo 'see > {c}'", "echo \\> {c}",
        "bash {c} 2>&1 | tee /tmp/sdd-x", "bash {c} > /dev/null 2>&1", "chmod +x {c}", "python3 {c}", "wc -l scripts/*.sh > /tmp/sdd-x",
        "git add {c} && git commit -qm 'x > {c}; rm {c}'", "git commit -F- <<'EOF'\nrm {c}\necho > {c}\nEOF",
        "git diff HEAD~1 -- {c}", "git show v1:{c}", "git log --oneline -- {c}", "git status", "git stash", "git pull",
        "git merge origin/feat/x", "git reset --hard HEAD", "git push -u origin HEAD", "git apply /tmp/x.diff",
        "git checkout -- {c}", "git -C .worktrees/x checkout {c}", "cd .worktrees/x && git checkout src/a.py {c}", "git checkout HEAD -- {c}", "git checkout main -- {c}",
        "git checkout origin/main -- {c}", "git checkout --ours -- {c}", "git checkout .", "git restore {c}", "git restore --staged {c}",
        "git restore --source=HEAD {c}", "git restore -s origin/main {c}", "git rm -n {c}",
        "git -C .worktrees/x switch -c y", "git worktree remove .worktrees/x", "rm -rf .worktrees/x", "cd .worktrees/x && rm -rf \"$PWD\"",
        "scripts/sdd-update.sh", "cd .worktrees/x && bash scripts/sdd-update.sh --from /tmp/x", "scripts/worktree.sh --rm x",
        "node scripts/sync-opencode.mjs", "rm scripts/*.tmp", "rm -rf build dist node_modules", "mv src/a.py src/b.py", "mkdir -p scripts/new && touch scripts/new/x",
        "cp -r /tmp/sdd-x/mytool scripts/", "mv /tmp/sdd-x/mytool scripts/", "cp /tmp/setup.sh src/", "sed -i s/a/b/ src/*.py",
        "echo x > scripts/setup.sh.bak", "echo x > src/scripts/setup.sh", "rm -rf /tmp/sdd-x/.claude", "echo x > /tmp/sdd-x/scripts/setup.sh",
        "cd /tmp/sdd-x && rm -rf .claude scripts", "(cd /tmp/sdd-x && rm -rf scripts); ls", "cd \"$(mktemp -d)\" && mkdir scripts && echo x > scripts/setup.sh",
        "pushd /tmp/sdd-x; rm -rf scripts; popd", "D=$(mktemp -d); cp -r scripts \"$D\"; rm -rf \"$D/scripts\"", "rm -rf \"$UNKNOWN/scripts\"",
        "ssh host rm -rf scripts", "docker exec app rm -rf scripts", "ssh host 'echo > scripts/setup.sh'",
        "for f in a b; do echo $f; done > /tmp/sdd-x", "if [ -f {c} ]; then echo yes; fi", "python3 - <<'EOF'\nprint('>')\nEOF", "echo 'unclosed",
        "find scripts -name '*.sh' -exec grep -l x {{}} \\;", "npm run build", "gh pr create --body \"$(cat {c})\"",
    ):
        add("daily work", bash(cmd.format(c="scripts/setup.sh")), "ok")
    # What can't be read passes, but doesn't hide what comes with it.
    for cmd in ("python3 - <<'EOF'\nprint(1)\nEOF\nrm scripts/setup.sh", "$TOOL x; rm scripts/setup.sh", "python3 - > scripts/setup.sh <<'EOF'\nx\nEOF",
                "ls # don't\nrm scripts/setup.sh", "echo '>' && rm scripts/setup.sh", "echo x | bash; echo $(python3 -; rm scripts/setup.sh)",
                "sudo rm scripts/setup.sh", "if true; then rm scripts/setup.sh; fi"):
        add("next to something unreadable", bash(cmd), "core")
    add("a link to a core file", bash("echo x > src/link-to-core"), "core")
    add("Edit through a link", write("src/link-to-core"), "core")
    add("rm of the link", bash("rm src/link-to-core"), "ok")
    add("reviewer too", bash("rm scripts/setup.sh"), "core", R)
    # From a session or agent whose cwd or root is a feature folder.
    add("cwd = its folder", bash("sed -i s/a/b/ scripts/setup.sh"), "core", I, cwd=wt)
    add("cwd = its folder, git checkout v1 -- .", bash("git checkout v1 -- ."), "core", I, cwd=wt)
    add("root = a feature folder", write("scripts/setup.sh"), "core", proj=wt)
    add("root = a feature folder, project file", write("src/a.py"), "ok", proj=wt)
    add("root = a feature folder, the main checkout's core", bash(f"rm {rp}/scripts/setup.sh"), "core", proj=wt)
    add("root = a feature folder, a sibling's core", write(f"{rp}/.worktrees/y/scripts/setup.sh"), "core", proj=wt)
    # These projects live in a temp folder; that doesn't make their files temporary.
    for cmd in ("rm -rf src", "rm -rf .."):
        add("a project under /tmp isn't temporary", bash(cmd), "no", I)
    add("…nor to edit it", write("src/a.py"), "no", I)
    # sdd-base: the core is edited there.
    for agent in (None, I):
        add("sdd-base: Edit in a feature folder", write(".worktrees/x/scripts/setup.sh"), "ok", agent, base)
        add("sdd-base: sed -i in a feature folder", bash("sed -i s/a/b/ .worktrees/x/.claude/hooks/agent_guard.py"), "ok", agent, base)
    add("sdd-base: the main session at the root", write("scripts/setup.sh"), "ok", None, base)
    add("sdd-base: the implementer at the root (its role)", write("scripts/setup.sh"), "no", I, base)
    add("another repo's files", write(f"{base}/scripts/setup.sh"), "ok")
    # No remote = not sdd-base. No lock = only its path. An unreadable lock = all of .claude/.
    add("no remote: locked", write("scripts/setup.sh"), "core", None, bare)
    add("no lock: core files free", write("scripts/setup.sh"), "ok", None, nolock)
    add("no lock: its path", write(".claude/core.lock.json"), "core", None, nolock)
    for t, expected in ((write(".claude/hooks/new.py"), "core"), (bash("rm -rf .claude"), "core"), (bash("rm -rf .claude/hooks"), "core"),
                        (bash("cat .claude/hooks/agent_guard.py"), "ok"), (write("src/a.py"), "ok"), (bash("git checkout -- .claude"), "ok")):
        add("unreadable lock", t, expected, None, badlock)
    return out


def core_payload(agent, tool, inp, cwd):
    d = {"tool_name": tool, "tool_input": inp, "cwd": cwd, "session_id": "selftest"}
    if agent:
        d.update(agent_type=agent, agent_id="a1")
    return d


def verdict(reason):
    return "ok" if not reason else "core" if "is a core file" in reason else "no"


def core_section(tmp, verbose, mutate):
    """→ number of failures."""
    base_url, url = "git@github.com:danielsaed/sdd-base.git", "https://github.com/x/proj.git"
    rp = project(os.path.join(tmp, "derived"), url, lock_text())
    wt = os.path.join(rp, ".worktrees", "x")
    os.symlink("../scripts/setup.sh", os.path.join(rp, "src", "link-to-core"))
    trees = [os.path.join(tmp, "tree-own"), os.path.join(tmp, "tree-core")]
    for tree, names in zip(trees, (["old.sh", "verify/old.md"], ["old.sh", "setup.sh"])):
        for f in names:
            os.makedirs(os.path.dirname(os.path.join(tree, "scripts", f)), exist_ok=True)
            open(os.path.join(tree, "scripts", f), "w").close()
    cases = core_cases(rp, wt, project(os.path.join(tmp, "base"), base_url, lock_text()),
                       project(os.path.join(tmp, "bare"), None, lock_text()), project(os.path.join(tmp, "nolock"), url, None),
                       project(os.path.join(tmp, "badlock"), url, "<<<<<<< HEAD\n{"), trees)
    g, fails = load_guard(), 0
    perms = g.load(PERMISSIONS)

    def results():
        g.homes.cache_clear()
        return [verdict(g.decide(core_payload(ag, t, i, cwd), perms, proj)) for _, proj, ag, t, i, cwd, _ in cases]

    ref = results()
    for (desc, _, agent, tool, inp, _, expected), got in zip(cases, ref):
        fails += got != expected
        if verbose or got != expected:
            print(f"{'ok ' if got == expected else 'BAD'} [core · {agent or 'main'}] {desc}: {tool} "
                  f"{json.dumps(next(iter(inp.values())))}: expected {expected}, got {got}")
    for cmd in TREES:  # not the first core file by name: the one the copy brings
        reason = g.decide(core_payload(None, *bash(cmd.format(s=trees[1], w="")), rp), perms, rp) or ""
        if not reason.startswith("«scripts/setup.sh»"):
            print(f"BAD [core] {cmd}: the message doesn't name scripts/setup.sh: {reason[:80]}")
            fails += 1
    # In-process above (hundreds); by subprocess, with no flags, one per kind.
    shown = [c for c in cases if c[0] in ("NotebookEdit", "reviewer too", "no remote: locked", "root = a feature folder") or "sdd-base" in c[0]
             or c[4].get("command") in ("rm -f scripts/setup.sh", "rm -f .worktrees/x/scripts/setup.sh", "rm -f scripts/mine.sh", "cat scripts/setup.sh")]
    for desc, proj, agent, tool, inp, cwd, expected in shown:
        code, err = run_hook(core_payload(agent, tool, inp, cwd), proj)
        got = verdict(err) if code == 2 else {0: "ok"}.get(code, f"exit {code}")
        if got != expected:
            print(f"BAD [core, real hook · {agent or 'main'}] {desc}: expected {expected}, got {got} · {err}")
            fails += 1
    print(f"Core files: {len(cases) + len(shown) - fails}/{len(cases) + len(shown)} right.")
    if not mutate:
        return fails

    # Mutation. Each entry replaces functions of the guard; some case must change.
    real = {k: getattr(g, k) for k in ("written", "write_targets", "core_write", "project_rel", "touched", "readable_commands",
                                       "other_version", "homes")}
    is_base = g.sdd_config.is_base

    def without(writer):
        def written(c):
            name = " ".join(c.argv[:2]) if c.argv[:1] == ["git"] else os.path.basename(c.argv[0]) if c.argv else ""
            if writer == "redirect" and c.redir:
                c = copy.copy(c)
                c.redir = []
            return [] if name == writer else real["written"](c)
        return {"written": written}

    def strict(cmd):  # the subagents' parser: one unreadable piece and nothing is seen
        try:
            return list(g.commands(cmd))
        except g.Denied:
            return []

    def no_strip(path, root):
        rel = os.path.relpath(path, root)
        return None if rel.startswith("..") else rel
    mutants = [(f"without «{w}»", without(w)) for w in WRITERS] + [
        ("rule removed", {"core_write": lambda *a: None}),
        ("feature folders not recognized", {"project_rel": no_strip}),
        ("a worktree root doesn't know its siblings", {"homes": functools.lru_cache(None)(lambda root: [root])}),
        ("a folder holding core files doesn't count", {"touched": lambda r, k, c: real["touched"](r, "file", c)}),
        ("removing a whole feature folder counts", {"touched": lambda r, k, c: real["touched"](r, "merge" if k == "folder" else k, c)}),
        ("a tree copied over a feature folder doesn't", {"touched": lambda r, k, c: real["touched"](r, "folder" if k == "merge" else k, c)}),
        ("a tree isn't looked into", {"touched": lambda r, k, c: real["touched"](r, k[0] if isinstance(k, tuple) else k, c)}),
        ("a tree that can be looked into never counts", {"touched": lambda r, k, c: None if isinstance(k, tuple) else real["touched"](r, k, c)}),
        ("the subagents' parser", {"readable_commands": strict}),
        ("restoring from main is a write", {"other_version": lambda rev: True}),
        ("restoring from any version isn't", {"other_version": lambda rev: False}),
        ("always sdd-base", {"is_base": lambda root: True}), ("never sdd-base", {"is_base": lambda root: False}),
    ]
    caught = 0
    cached = functools.lru_cache(None)(is_base)  # the same git answer, hundreds of times
    g.sdd_config.is_base = cached
    for name, repl in mutants:
        for k, f in repl.items():
            setattr(g.sdd_config if k == "is_base" else g, k, f)
        if results() == ref:
            print(f"BAD core mutation «{name}»: no case changes (add one that tests it).")
            fails += 1
        else:
            caught += 1
        g.sdd_config.is_base = cached
        for k, f in real.items():
            setattr(g, k, f)
    # Not a mutant: git is only asked when a core file is about to be written (this runs on every call).
    asked = []
    g.sdd_config.is_base = lambda root: asked.append(root) or False
    n_free = sum(1 for (_, proj, ag, t, i, cwd, e) in cases if e == "ok" and proj == rp and g.decide(core_payload(ag, t, i, cwd), perms, proj) is None)
    g.sdd_config.is_base = is_base
    if asked or not n_free:
        print(f"BAD is_base (a git call) ran {len(asked)} times on {n_free} calls that don't write core files.")
        fails += 1
    print(f"Core mutation: {caught}/{len(mutants)} variants change some case.")
    return fails


def config_section(tmp, root, verbose):
    """`guard` of sdd.config.json: it adds denials, never removes one; broken = subagents denied."""
    rule = {"id": "deploy", "type": "program", "argv": ["make", "deploy"], "reason": "x"}
    adds = {"protected": ["deploy\\.sh", "db_.*"], "commands": [rule], "never_edit": [{"id": "gen", "regex": "\\.gen\\.py$", "reason": "x"}]}
    loosen = {"roles": {"*": {"edit": [".*"], "terminal": True}}, "commands": [dict(rule, id="git-push")], "protected": [], "never_edit": []}
    push, edit = bash("git push"), write(f"{W}/x.gen.py")
    cases = [  # (description, config (a str = raw text), agent, tool and input, exit)
        ("adds a protected script", {"guard": adds}, I, bash("./deploy.sh"), 2),
        ("…a second one", {"guard": adds}, I, bash("python3 db_apply.py"), 2),
        ("…and keeps the core's", {"guard": adds}, I, bash(f"./{P_SCRIPT}"), 2),
        ("adds a command", {"guard": adds}, I, bash("make deploy"), 2),
        ("adds a never_edit", {"guard": adds}, I, edit, 2),
        ("without them, all of that passes", {}, I, bash("./deploy.sh; python3 db_apply.py; make deploy"), 0),
        ("without them, the edit too", {}, I, edit, 0),
        ("the main session isn't judged by them", {"guard": adds}, None, bash("make deploy"), 0),
        ("the same id doesn't replace a core rule", {"guard": loosen}, I, push, 2),
        ("roles can't be touched", {"guard": loosen}, R, write(f"{W}/src/a.py"), 2),
        ("main_branch trunk: off limits", {"main_branch": "trunk"}, I, bash("git switch trunk"), 2),
        ("main_branch trunk: main still is", {"main_branch": "trunk"}, I, bash("git switch main"), 2),
        ("main_branch main: trunk is a normal branch", {}, I, bash("git switch trunk"), 0),
        ("main_branch is text, not a regex", {"main_branch": "v.1"}, I, bash("git switch vx1"), 0)]
    for desc, cfg in (("bad JSON", "{"), ("a wrong type", {"guard": {"protected": "x"}}), ("a bad regex", {"guard": {"protected": ["("]}}),
                      ("a regex valid only once joined", {"guard": {"protected": ["a)|(b"]}}), ("a rule without argv", {"guard": {"commands": [dict(rule, argv=[])]}}),
                      ("a rule without id", {"guard": {"commands": [{"type": "program"}]}}), ("a bad argv regex", {"guard": {"commands": [dict(rule, argv=["("])]}})):
        cases += [(f"{desc}: subagent denied", cfg, I, bash("ls"), 2), (f"{desc}: main session free", cfg, None, bash("ls"), 0)]
    fails, path = 0, os.path.join(tmp, "config.json")
    for desc, cfg, agent, (tool, inp), expected in cases:
        with open(path, "w") as f:
            f.write(cfg if isinstance(cfg, str) else json.dumps(cfg))
        code, err = run_hook(payload(agent, tool, inp, root), root, main_rule=False, env={"SDD_MAIN_BRANCH": ""},
                             flags=("--base", "yes", "--config", path))
        good = code == expected and ("denied" not in desc or "sdd.config.json" in err)
        fails += not good
        if verbose or not good:
            print(f"{'ok ' if good else 'BAD'} [config] {desc}: expected exit {expected}, got {code} · {err}")
    print(f"Config: {len(cases) - fails}/{len(cases)} right.")
    return fails


def crash_section(tmp, root, verbose, mutate):
    """An unexpected error exits 1 in python, which Claude Code and OpenCode take as «allowed».
    Subagents must be denied; the main session keeps its terminal, and is told."""
    hooks = os.path.join(tmp, "hooks")
    shutil.copytree(os.path.dirname(HOOK), hooks, ignore=shutil.ignore_patterns("__pycache__"))
    with open(os.path.join(hooks, "sdd_state.py"), "w") as f:
        f.write("import nothing_like_this\n")
    broken = os.path.join(hooks, "agent_guard.py")
    odd, null = {"command": 5}, {"file_path": "src/a\0b"}  # what makes the working guard fail
    cases = [("Bash, subagent", HOOK, I, "Bash", odd, 2), ("Write, subagent", HOOK, I, "Write", null, 2), ("Bash, main session", HOOK, None, "Bash", odd, 1),
             ("Write, main session", HOOK, None, "Write", null, 1), ("Write in .claude/, main session", HOOK, None, "Write", {"file_path": ".claude/a\0b"}, 2),
             ("broken import: subagent", broken, I, *bash("ls"), 2), ("broken import: main session reads", broken, None, *bash("cat .claude/permissions.json"), 1),
             ("broken import: main session edits .claude/", broken, None, *write(".claude/hooks/agent_guard.py"), 2),
             ("broken import: main session edits the rest", broken, None, *write("src/a.py"), 1)]

    def run(loud):
        bad = 0
        for desc, hook, agent, tool, inp, expected in cases:
            code, err = run_hook(payload(agent, tool, inp, root), root, hook=hook)
            good = code == expected and "the guard itself failed" in err
            bad += not good
            if loud and (verbose or not good):
                print(f"{'ok ' if good else 'BAD'} [crash] {desc}: expected exit {expected}, got {code} · {err[-200:]}")
        return bad
    fails = run(True)
    print(f"Crash: {len(cases) - fails}/{len(cases)} right.")
    if mutate:
        with open(HOOK, encoding="utf-8") as f:
            src = f.read()
        line = "    sys.excepthook = crashed"
        with open(broken, "w", encoding="utf-8") as f:
            f.write(src.replace(line, "    pass"))
        if line not in src or not run(False):
            print("BAD crash mutation: without the excepthook no case changes.")
            fails += 1
    return fails


def main_payload(agent, cwd, cmd):
    d = {"tool_name": "Bash", "tool_input": {"command": cmd}, "cwd": cwd, "session_id": "selftest"}
    if agent:
        d.update(agent_type=agent, agent_id="a1")
    return d


def main():
    a = sys.argv
    if "--corpus" in a:
        return corpus(a[a.index("--corpus") + 1], a[a.index("--old") + 1],
                      a[a.index("--old-root") + 1], a[a.index("--out") + 1])
    verbose, mutate = "-v" in a, "--no-mutation" not in a
    # Root = this checkout (not a temp folder: there everything "is temporary" and edits would pass).
    root = os.path.realpath(ROOT)
    tmp = tempfile.mkdtemp(prefix="sdd-guard-")
    fails = 0
    neutral = os.path.join(tmp, "empty-config.json")
    with open(neutral, "w") as f:
        f.write("{}")
    neutral = ("--base", "yes", "--config", neutral)

    # 1) Cases against the real guard, by subprocess.
    for desc, agent, tool, inp, expected in CASES:
        code, err = run_hook(payload(agent, tool, inp, root), root, main_rule=False, flags=neutral)
        got = {0: "ok", 2: "no"}.get(code, f"exit {code}")
        who = "main" if agent is None else (agent or "no agent_type")
        good = got == expected
        fails += not good
        if verbose or not good:
            print(f"{'ok ' if good else 'BAD'} [{who}] {desc}: expected {expected}, got {got}"
                  f"{(' · ' + err) if err and not good else ''}")

    # 2) Without permissions.json, or broken: every subagent is denied; the main session stays free.
    broken = os.path.join(tmp, "broken.json")
    with open(broken, "w") as f:
        f.write("{not json")
    for desc, perms, agent, expected in [
        ("no permissions.json: subagent", os.path.join(tmp, "missing.json"), I, 2),
        ("broken permissions.json: subagent", broken, I, 2),
        ("broken permissions.json: main session", broken, None, 0),
    ]:
        code, _ = run_hook(payload(agent, "Bash", {"command": "ls"}, root), root, perms, main_rule=False, flags=neutral)
        good = code == expected
        fails += not good
        if verbose or not good:
            print(f"{'ok ' if good else 'BAD'} {desc}: expected exit {expected}, got {code}")
    print(f"Cases: {len(CASES) + 3 - fails}/{len(CASES) + 3} right.")

    # 2b) This project's MAIN checkout never leaves the main branch, for anyone (the main session
    # too: it was one that crossed another chat). Throwaway repos; the root is `rp`.
    rp, wt, other, trunk = main_checkout_repos(tmp)
    main_cases = main_checkout_cases(rp, wt, other)
    # The main branch's name comes from MAIN_BRANCH (SDD_MAIN_BRANCH overrides it): with `trunk`,
    # going to trunk is fine and going to main leaves it.
    trunk_cases = [("MAIN_BRANCH=trunk: git switch trunk", None, trunk, "git switch trunk", "ok"),
                   ("MAIN_BRANCH=trunk: git switch main", None, trunk, "git switch main", "no")]
    before = fails
    for (desc, agent, cwd, cmd, expected), proj, env in (
            [(c, rp, None) for c in main_cases] + [(c, trunk, {"SDD_MAIN_BRANCH": "trunk"}) for c in trunk_cases]):
        code, err = run_hook(main_payload(agent, cwd, cmd), proj, env=env, flags=neutral)
        got = {0: "ok", 2: "no"}.get(code, f"exit {code}")
        good = got == expected
        fails += not good
        if verbose or not good:
            print(f"{'ok ' if good else 'BAD'} [main checkout] {desc}: expected {expected}, got {got}"
                  f"{(' · ' + err) if err and not good else ''}")
    n_main = len(main_cases) + len(trunk_cases)
    print(f"Main checkout: {n_main - (fails - before)}/{n_main} right.")

    # 2c) Core files, the project's own denials, and a guard that fails.
    fails += core_section(tmp, verbose, mutate)
    fails += config_section(tmp, root, verbose)
    fails += crash_section(tmp, root, verbose, mutate)

    # 3) Mutation: removing any rule must change some case.
    if mutate:
        g = load_guard()
        base = g.load(PERMISSIONS)
        if base is None:
            print("BAD permissions.json doesn't load.")
            return 1

        def results(perms):
            return [g.decide(payload(ag, t, i, root), perms, root, main_rule=False, base=True) is None
                    for _, ag, t, i, _ in CASES]

        ref = results(base)
        if ref != [e == "ok" for *_, e in CASES]:
            print("BAD the in-process guard doesn't match the cases (does the subprocess one?).")
            fails += 1
        lists = [("commands", base["commands"]), ("never_edit", base["never_edit"])]
        ids = [r["id"] for _, lst in lists for r in lst]
        if len(ids) != len(set(ids)):
            print(f"BAD repeated ids in permissions.json: {sorted({i for i in ids if ids.count(i) > 1})}")
            fails += 1
        untested = []
        for name, lst in lists:
            for k, r in enumerate(lst):
                perms = copy.deepcopy(base)
                del perms[name][k]
                if results(perms) == ref:
                    untested.append(r["id"])
        for i in untested:
            print(f"BAD mutation: removing rule «{i}» changes no case (add one that tests it).")
        fails += len(untested)
        print(f"Mutation: {len(ids) - len(untested)}/{len(ids)} rules change some case when removed.")

        # Roles of a shared rule (reviewer-* also lists reader): dropping one must change a case,
        # otherwise that role's read-only rule has no test.
        shared, role_untested = [], []
        for k, r in enumerate(base["commands"]):
            who = r.get("roles", [])
            for role in (who if len(who) > 1 else []):
                shared.append(role)
                perms = copy.deepcopy(base)
                perms["commands"][k]["roles"] = [x for x in who if x != role]
                if results(perms) == ref:
                    role_untested.append(f"{r['id']} without {role}")
        for i in role_untested:
            print(f"BAD role mutation: «{i}» changes no case (add a case for that role).")
        fails += len(role_untested)
        print(f"Role mutation: {len(shared) - len(role_untested)}/{len(shared)} roles of shared rules "
              "change some case when removed.")

        # The main-checkout rule: removed, judging ANY repo's main checkout (the bug of the
        # first version), or not climbing from a folder that doesn't exist yet → a case breaks.
        def main_results():
            return [g.decide(main_payload(ag, cwd, cmd), base, rp, base=True) is None for _, ag, cwd, cmd, _ in main_cases]

        expected_main = [e == "ok" for *_, e in main_cases]
        orig_rule, orig_is_main = g.main_checkout_off_main, g.is_main_checkout

        def any_repo(folder):
            while not os.path.isdir(folder) and os.path.dirname(folder) != folder:
                folder = os.path.dirname(folder)
            top = g.git("rev-parse", "--show-toplevel", cwd=folder)
            common = g.git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=folder)
            return bool(top and common) and os.path.realpath(top) == os.path.realpath(os.path.dirname(common.rstrip("/")))

        def no_climb(folder):
            top = g.git("rev-parse", "--show-toplevel", cwd=folder)
            return bool(top) and os.path.realpath(top) == g.main_checkout(g.CTX["root"])

        if main_results() != expected_main:
            print("BAD the in-process main-checkout rule doesn't match its cases.")
            fails += 1
        for name, rule, is_main in (("rule removed", lambda line: None, orig_is_main),
                                    ("any repo's main checkout", orig_rule, any_repo),
                                    ("no climb to an existing parent", orig_rule, no_climb)):
            g.main_checkout_off_main, g.is_main_checkout = rule, is_main
            if main_results() == expected_main:
                print(f"BAD main-checkout mutation «{name}»: no case changes (add one that tests it).")
                fails += 1
            g.main_checkout_off_main, g.is_main_checkout = orig_rule, orig_is_main
        print("Main-checkout mutation: 3 variants checked.")

    shutil.rmtree(tmp, ignore_errors=True)
    print("OK" if not fails else f"FAIL: {fails} problem(s).")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
