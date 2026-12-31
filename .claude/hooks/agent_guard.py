#!/usr/bin/env python3
"""PreToolUse: each subagent can only do what its role allows.

An agent's `tools:` decides WHICH tools it has; this decides WHAT it may do with them (the
terminal can't be narrowed from `tools:`). Claude Code passes `agent_type` when the call
comes from a subagent; without it, it's the main session (the orchestrator), governed by
the `deny` rules in settings.json and by asking the user for OK. TWO rules apply to
everyone, the main session included:
- the project's main checkout never leaves the main branch (`main_checkout_off_main`): every
  session loads hooks, guard, agents and scripts from it, so one session switching it moves
  all the others (two chats crossed like this);
- outside sdd-base, nobody writes or deletes a core file (`core_write`; the list is
  `.claude/core.lock.json`), at the root or in a feature folder: a project that edits its
  copy of the workflow stops having the same rules as the others. Here a WRONG block stops
  all work, so whatever can't be read (a variable, a pipe) passes; CI compares the hashes.

WHAT IT PROTECTS AND WHAT IT DOESN'T: it stops MISTAKES by cooperative agents (pushing,
merging, running shared-state scripts, reading secrets, deleting outside their folder, the
reviewer writing); it is not a sandbox against an attacker: known evasions are accepted in
writing under `accepted_risks` in `.claude/permissions.json`.

The rules live in `.claude/permissions.json` (roles, forbidden commands, each with its
why). `guard` in `sdd.config.json` can only ADD denials to them. If the permissions are
missing or either file is invalid, EVERYTHING is denied to subagents: a guard that doesn't know what to
allow must not allow everything. An unexpected error counts the same (`crashed`).

By INTENT, not by words (a commit message that names a forbidden script passes; running
it doesn't): heredoc bodies are dropped (they're data), `$(…)` and `…` are analyzed on
their own, the rest is split with shlex into simple commands (`&& || ; | \\n`), `X=y` and
launchers (env, time, nohup, uv run, xargs, npx…) are skipped, `bash -c`/`eval`/functions
are looked into, and git's `-C dir`/`-c k=v` are skipped. Variables assigned a literal in
the same command (`S=/path; $S/x.sh`) are substituted; `do`/`then`/`{`/`(` are looked into;
relative paths resolve against the hook's REAL cwd (subagents start at the main root),
following the command's `cd`s; inline code (`node -e`, `python3 -c`…) is scanned; scripts
are judged by where their symlinks point. What can't be analyzed (unclosed quotes, a shell
or interpreter reading stdin, a program that is a variable with no known value) is denied.
An `executes` rule's `option` matches a value-less flag (`script.sh --merge`) the same
way: exact, abbreviated (`--m…`), `=value`, or unreadable (`$…`, a substitution, `{}`,
or xargs' stdin) all count as present, so a subagent can't slip it past the rule.
Before changing rules, measure them on real commands: `guard_selftest.py --corpus`.

Deny = exit 2 + reason on stderr (the agent reads it and corrects itself). Self-test:
`python3 scripts/verify/guard_selftest.py` (in CI). Only for it: `--permissions <path>`,
`--config <path>`, `--base yes|no` and `--no-main-rule` (its per-role cases mustn't depend
on the project's settings, its remote, or whether the root is the main checkout or a worktree).
"""
import fnmatch
import functools
import glob
import json
import os
import re
import shlex
import sys
import tempfile

CALL = {}  # the call being judged, for `crashed`


def crashed(kind, error, _tb):
    """An unexpected error makes python exit 1, which both tools take as ALLOWED. Subagents are
    denied instead. The main session isn't: a broken guard mustn't stop the work (nor the
    commands that repair it), so it only loses edits of the tools' own folders, and is told."""
    if not CALL:  # it broke before reading the call (an import)
        try:
            CALL.update(json.load(sys.stdin))
        except Exception:
            pass
    inp = CALL.get("tool_input")
    inp = inp if isinstance(inp, dict) else {}
    path = str(inp.get("file_path") or inp.get("notebook_path") or "")
    sub = CALL.get("agent_id") or CALL.get("agent_type")
    block = bool(sub or re.search(r"(^|/)\.(claude|opencode)/", path))
    print(f"[guard] {'Blocked' if block else 'NOT CHECKED'}: the guard itself failed "
          f"({kind.__name__}: {error}). Tell the user; restore its files with "
          "`git checkout -- .claude` or scripts/sdd-update.sh.", file=sys.stderr, flush=True)
    os._exit(2 if block else 1)


if __name__ == "__main__":
    sys.excepthook = crashed  # before the imports: a broken sdd_state.py must not open the guard

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import sdd_config  # noqa: E402
from sdd_state import MAIN_BRANCH, git, main_checkout  # noqa: E402

PERMISSIONS = os.path.join(HERE, "..", "permissions.json")
EDIT_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
TYPES = {"program", "executes", "token", "redirect", "code"}
SHELLS = {"bash", "sh", "zsh", "dash", "ksh"}
PY = re.compile(r"python(\d+(\.\d+)?)?")
# Option that carries inline CODE, per interpreter (`node -e "…"`, `perl -ne '…'`): that text
# is a program; it's scanned with the `code` rules.
CODE_OPT = {"node": r"-e|-p|--eval|--print", "bun": r"-e|-p|--eval|--print",
            "perl": r"-[a-zA-Z0-9]*[eE]", "ruby": r"-[a-zA-Z0-9]*e", "php": r"-r", "python": r"-[a-zA-Z]*c"}
INTERPRETERS = set(CODE_OPT) | {"deno"}
# Set by decide(): to resolve relative paths and links. `exact`: see readable_commands().
CTX = {"root": "", "cwd": "", "line": "", "exact": False}
CWD = "\0cwd"  # key in `variables`: folder after the command's `cd`s (None = the agent's; False = unknown)
PUNCT = "();<>|&\n"
HIDE = {ord(c): 0xE000 + i for i, c in enumerate(PUNCT)}  # quoted punctuation ⇄ private characters
SHOW = {v: k for k, v in HIDE.items()}
SUB = re.compile(r"__SUB\d+__")  # marker of a $(…) substitution: analyzed when its command is reached
XARGS = "\0xargs"  # marker: "the rest of these arguments come from xargs' stdin" (can't be read)
# Shell words that go BEFORE the real command: `do git push` runs git push.
KEYWORDS = {"{", "}", "!", "do", "then", "else", "elif", "if", "while", "until"}
# Environment variables that may appear in a program's path (`$TMPDIR/x.sh`).
KNOWN_VARS = {"TMPDIR", "HOME", "PWD", "OLDPWD", "USER"}
NEVER = "(?!x)x"  # regex that never matches: {protected} when the project defines none
MODULE = "\0module"  # "script" of `python -m x`: something runs (not stdin) but it's no file path


class Denied(Exception):
    pass


def load(path, cfg=None):
    """The permissions JSON plus the project's own denials (`cfg`: its sdd.config.json, already
    read), or None if missing or malformed (→ everything is denied). From `cfg.guard` only
    `protected`, `commands` and `never_edit` are taken, and always APPENDED: the project can't
    loosen a rule nor touch the roles."""
    cfg = sdd_config.DEFAULTS if cfg is None else cfg
    own = cfg["guard"]
    try:
        with open(path, encoding="utf-8") as f:
            p = json.load(f)
        roles = p["roles"]
        assert isinstance(roles, dict) and "*" in roles
        for v in roles.values():
            v = roles[v] if isinstance(v, str) else v
            assert isinstance(v["edit"], list) and v["terminal"] in (True, False, "read")
        prots = [p.get("protected") or NEVER, *own["protected"]]
        for x in prots:
            re.compile(x)  # one by one: `a)|(b` would only be valid once joined
        prot = "|".join(f"(?:{x})" for x in prots)
        re.compile(prot)
        for k in ("commands", "never_edit"):
            p[k] = p[k] + [dict(r, id=f"config:{r['id']}") for r in own[k]]

        def fill(x):  # {protected} → its regex, so the list of protected scripts lives in one place
            if isinstance(x, str):
                return x.replace("{protected}", f"(?:{prot})").replace("{main_branch}", re.escape(cfg["main_branch"]))
            if isinstance(x, list):
                return [fill(y) for y in x]
            if isinstance(x, dict):
                return {k: fill(v) for k, v in x.items()}
            return x
        p["commands"] = [fill(r) for r in p["commands"]]
        for r in p["commands"]:
            assert r["type"] in TYPES and r["id"] and r["reason"]
            need = {"program": "argv", "executes": "script", "token": "regex", "code": "regex"}.get(r["type"])
            assert not need or r[need]
            for k in ("regex", "script", "redirect_to", "line_names", "paths_match", "except", "skip"):
                if k in r:
                    re.compile(r[k])
            for k in ("argv", "any", "roles") if r["id"].startswith("config:") else ():
                assert isinstance(r.get(k, []), list)
                for x in r.get(k, []):
                    re.compile(x)
        for r in p["never_edit"]:
            assert r["id"] and r["reason"]
            re.compile(r["regex"])
        return p
    except Exception:
        return None


# ── Parsing the command ──────────────────────────────────────────────────────

def drop_heredocs(cmd):
    """Drops heredoc bodies: they're data (a commit message), not commands. If a shell or an
    interpreter reads them, that's denied separately (program reading stdin)."""
    lines, out, i = cmd.split("\n"), [], 0
    while i < len(lines):
        line = lines[i]
        out.append(line)
        i += 1
        for m in re.finditer(r"(?<!<)<<(-?)\s*(['\"]?)([\w.-]+)\2", line):
            end = m.group(3)
            while i < len(lines) and (lines[i].lstrip("\t") if m.group(1) else lines[i]) != end:
                i += 1
            i += 1  # the delimiter line
    return "\n".join(out)


def closing(s, j):
    """Index after the `)` closing a `$(` opened right before j. Respects quotes
    (`$(grep 'f(' x)`, `awk '/^\\);$/'`) and `$(` nested inside double quotes."""
    depth, q, n = 1, None, len(s)
    while j < n:
        ch = s[j]
        if q == "'":
            q = None if ch == "'" else q
        elif ch == "\\":
            j += 1
        elif q == '"':
            if ch == '"':
                q = None
            elif s.startswith("$(", j):
                j = closing(s, j + 2)
                continue
        elif ch in "'\"":
            q = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if not depth:
                return j + 1
        j += 1
    raise Denied("the command can't be analyzed (unclosed parenthesis).")


def extract_subs(s):
    """Pulls out $(…), `…`, <(…) and >(…) outside single quotes → (text with markers,
    [(sub, is_arithmetic)]). `$((1 + $(x)))` is arithmetic: only its $(…) count."""
    out, subs, i, n, state = [], [], 0, len(s), None
    exact = CTX["exact"]

    def quoted(x):
        return x.translate(HIDE) if exact else x
    while i < n:
        ch = s[i]
        if state == "'":
            state = None if ch == "'" else state
            out.append(quoted(ch))
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            out.append(quoted(s[i:i + 2]))
            i += 2
            continue
        if exact and ch == "#" and state is None and (i == 0 or s[i - 1] in " \t" + PUNCT):
            i = s.find("\n", i) if "\n" in s[i:] else n  # a comment: up to the end of the line
            continue
        if ch == "'" and state is None:
            state = "'"
        elif ch == '"':
            state = None if state == '"' else '"'
        elif s.startswith("$(", i) or (state is None and ch in "<>" and s.startswith("(", i + 1)):
            j = closing(s, i + 2)
            inner = s[i + 2:j - 1]
            arith = s.startswith("$((", i) and inner.endswith(")")
            subs.append((inner[1:-1] if arith else inner, arith))
            out.append(f"__SUB{len(subs) - 1}__")
            i = j
            continue
        elif ch == "`":
            j = s.find("`", i + 1)
            if j < 0:
                raise Denied("the command can't be analyzed (unclosed backquote).")
            subs.append((s[i + 1:j], False))
            out.append(f"__SUB{len(subs) - 1}__")
            i = j + 1
            continue
        out.append(quoted(ch) if state == '"' else ch)
        i += 1
    return "".join(out), subs


def skip_options(argv, with_value=()):
    """Drops leading options (those in `with_value` take the next token)."""
    while argv and argv[0].startswith("-") and argv[0] != "-":
        argv = argv[2:] if argv[0] in with_value else argv[1:]
    return argv


def strip_launchers(argv):
    """`env X=1 nohup uv run git push` → `git push`: the program that actually runs."""
    while argv:
        a, b = argv[0], os.path.basename(argv[0])
        if re.fullmatch(r"[A-Za-z_]\w*=.*", a, re.S) or a in KEYWORDS:
            argv = argv[1:]
        elif a == "function":  # `function f { …; }`: the body is the command (the name is skipped)
            argv = argv[2:]
        elif b == "env":
            # `env -S 'git push'` (also `-iS`, `-u X -S`, `--split-string=`): -S splits its
            # argument into a command. The values of -u/-C are skipped.
            k = 1
            while k < len(argv) and argv[k].startswith("-") and argv[k] != "-":
                x = argv[k]
                if x in ("-u", "-C", "--unset", "--chdir"):
                    k += 2
                    continue
                m = re.fullmatch(r"--split-string(?:=(.*))?|-([a-zA-Z]*?)S(.*)", x, re.S)
                if m:
                    glued = m.group(1) if x.startswith("--") else m.group(3)
                    if glued:
                        val, rest = glued, argv[k + 1:]
                    else:
                        val, rest = (argv[k + 1] if k + 1 < len(argv) else ""), argv[k + 2:]
                    try:
                        argv = ["env"] + shlex.split(val) + rest
                    except ValueError:
                        raise Denied("env -S with an argument that can't be analyzed.")
                    k = 1
                    continue
                k += 1
            argv = argv[k:]
        elif b in ("time", "nohup", "exec", "command", "builtin", "sudo", "caffeinate"):
            argv = skip_options(argv[1:], ("-u", "-g", "-w"))
        elif b == "nice":
            argv = skip_options(argv[1:], ("-n",))
        elif b == "timeout":
            argv = skip_options(argv[1:], ("-s", "-k", "--signal", "--kill-after"))[1:]
        elif b == "xargs":
            argv = skip_options(argv[1:], ("-I", "-n", "-P", "-L", "-d", "-E", "-s", "-a", "-J", "-R"))
            # `echo push | xargs git`: the subcommand arrives on stdin, it can't be analyzed.
            if argv and os.path.basename(argv[0]) == "git" and len(git_normal(argv)) < 2:
                raise Denied("xargs git without a literal subcommand: can't be analyzed.")
            # Anything else gets EXTRA arguments from stdin after the given ones: mark them
            # so a flag rule (`option`) treats the command as unreadable, not as "no flag"
            # (`echo --merge | xargs pr_wait.sh 30`).
            if argv:
                argv = argv + [XARGS]
        elif b == "npx":
            argv = skip_options(argv[1:], ("-p", "--package", "-c", "--call"))
        elif b == "uv" and argv[1:2] == ["run"]:
            argv = skip_options(argv[2:], ("--with", "--python", "-p", "--project", "--directory",
                                           "--env-file", "--group", "--extra", "--package"))
        else:
            break
    return argv


def git_normal(argv):
    """`git -C dir -c k=v --no-pager push` → `git push` (otherwise `git -C … push` slips through)."""
    if not argv or os.path.basename(argv[0]) != "git":
        return argv
    rest = argv[1:]
    while rest and rest[0].startswith("-"):
        cfg = rest[0].split("=", 1)[1] if rest[0].startswith("--config-env=") else (
            rest[1] if rest[0] == "--config-env" and len(rest) > 1 else "")
        if cfg.lower().startswith("alias."):
            raise Denied("git --config-env=alias.… can't be analyzed (it renames subcommands).")
        if rest[0] in ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env"):
            if rest[0] == "-c" and len(rest) > 1 and rest[1].lower().startswith("alias."):
                raise Denied("git -c alias.… can't be analyzed (it renames subcommands).")
            rest = rest[2:]
        else:
            rest = rest[1:]
    # `git $(echo push)`, `git $X`, `xargs -I{} git {}`: a non-literal subcommand is unknown.
    if rest and not re.fullmatch(r"[A-Za-z][\w.-]*", rest[0]):
        raise Denied(f"non-literal git subcommand («{rest[0]}»): can't be analyzed.")
    if rest and rest[0] == "stage":  # `git stage` is `git add` (built-in alias)
        rest = ["add"] + rest[1:]
    return ["git"] + rest


class Cmd:
    def __init__(self, argv, redir, cwd=None):
        self.argv = git_normal(argv)
        self.raw = argv
        self.redir = redir  # [(operator, target)]
        self.cwd = cwd  # folder it runs in (after the command's `cd`s); None = the agent's


def expand(t, variables):
    """Replaces $X / ${X} with its value if a literal was assigned earlier in the same command."""
    def value(m):
        v = variables.get(m.group(1) or m.group(2))
        return m.group(0) if v is None else v
    return re.sub(r"\$\{(\w+)\}|\$(\w+)", value, t)


def assign(tokens, variables):
    """Records `X=literal` (also after export/local). Whatever depends on something unknown
    ($(…), $1, another variable without a value) stays unknown (None)."""
    for t in tokens:
        m = re.fullmatch(r"([A-Za-z_]\w*)=(.*)", t, re.S)
        if m:
            v = expand(m.group(2), variables)
            variables[m.group(1)] = None if (SUB.search(v) or re.search(r"\$\{?\w", v)) else v


def tolerant(gen):
    """In exact mode, what can't be analyzed is skipped and the rest still counts."""
    try:
        yield from gen
    except Denied:
        if not CTX["exact"]:
            raise


def readable_commands(cmd):
    """The simple commands of `cmd` that can be read, for the rules that also judge the main
    session. Unlike `commands` (a subagent is denied what can't be analyzed) nothing is raised:
    `python3 - <<EOF` is normal there, and must neither block nor hide the `rm` after it. It
    also reads more exactly, since a false block costs more: comments are dropped, and a
    quoted `>` (`grep '>' file`) is text, not a redirection."""
    out = []
    CTX["exact"] = True
    try:
        for c in commands(cmd):
            out.append(c)
    except Denied:
        pass
    finally:
        CTX["exact"] = False
    return out


def commands(cmd, depth=0, variables=None):
    """Every simple command (also those nested in $(…), bash -c, eval, find -exec)."""
    if depth > 6:
        raise Denied("the command can't be analyzed (nested too deep).")
    variables = {} if variables is None else variables
    variables.setdefault(CWD, None)
    stack = []  # `( cd x; … )`: the cd doesn't leave the parenthesis
    cmd, subs = extract_subs(drop_heredocs(cmd.replace("\\\n", " ")))
    pending = dict(enumerate(subs))  # analyzed when their command is reached (with its variables)

    def subs_of(tokens):
        for t in tokens:
            for n in re.findall(r"__SUB(\d+)__", t):
                s, arith = pending.pop(int(n), (None, None))
                if s is None:
                    continue
                if arith:  # $((…)) isn't a command; its inner $(…) are
                    for s2, _ in extract_subs(s)[1]:
                        yield from tolerant(commands(s2, depth + 1, variables))
                else:
                    yield from tolerant(commands(s, depth + 1, variables))
    lex = shlex.shlex(cmd, posix=True, punctuation_chars=PUNCT)
    lex.whitespace, lex.whitespace_split, lex.commenters = " \t\r", True, ""
    try:
        toks = list(lex)
    except ValueError:
        raise Denied("the command can't be analyzed (unclosed quotes).")
    current, redir, i = [], [], 0
    while i < len(toks):
        t = toks[i]
        if t and all(c in PUNCT for c in t):
            if "<" in t or ">" in t:
                if current and current[-1].isdigit():
                    current.pop()  # the descriptor of `2>`
                redir.append((t, toks[i + 1] if i + 1 < len(toks) else ""))
                i += 2
                continue
            if current or redir:
                yield from subs_of(current + [d for _, d in redir])
                yield from one(current, redir, depth, variables)
            current, redir = [], []
            for ch in t:
                if ch == "(":
                    stack.append(variables.get(CWD))
                elif ch == ")" and stack:
                    variables[CWD] = stack.pop()
        else:
            current.append(t)
        i += 1
    if current or redir:
        yield from subs_of(current + [d for _, d in redir])
        yield from one(current, redir, depth, variables)
    yield from subs_of(f"__SUB{n}__" for n in list(pending))  # any left loose


def one(argv, redir, depth, variables):
    if not CTX["exact"]:
        yield from simple(argv, redir, depth, variables)
        return
    argv, redir = [t.translate(SHOW) for t in argv], [(op, d.translate(SHOW)) for op, d in redir]
    if redir:  # on its own: `bash -c "…" > f` and `python3 - > f` would lose it
        yield Cmd([], [(op, expand(d, variables)) for op, d in redir], variables.get(CWD))
    yield from tolerant(simple(argv, [], depth, variables))


def simple(argv, redir, depth, variables):
    # GIT_CONFIG_COUNT/KEY_n/VALUE_n in the environment = `git -c …`: they can define aliases.
    if any(re.fullmatch(r"GIT_CONFIG_(COUNT|KEY_\d+|VALUE_\d+|PARAMETERS)=.*", t, re.S) for t in argv):
        raise Denied("GIT_CONFIG_* in the environment can rename git subcommands: can't be analyzed.")
    assign(argv[:next((k for k, t in enumerate(argv) if not re.fullmatch(r"[A-Za-z_]\w*=.*", t, re.S)),
                      len(argv))], variables)
    argv = strip_launchers(argv)
    # `R="python3 x.py"; $R -c …`: the program is the variable → its value is split, as the shell does.
    m = re.fullmatch(r"\$\{?(\w+)\}?", argv[0]) if argv else None
    if m and variables.get(m.group(1)):
        try:
            argv = strip_launchers(shlex.split(variables[m.group(1)]) + argv[1:])
        except ValueError:
            raise Denied("the value of the variable used as a program can't be analyzed.")
    argv = [expand(t, variables) for t in argv]
    redir = [(op, expand(d, variables)) for op, d in redir]
    if not argv:
        yield Cmd([], redir, variables.get(CWD))
        return
    a0, b = argv[0], os.path.basename(argv[0])
    # `$@`, `$*`, `$1`, `$X` with no value: the program is unknown (`f(){ "$@"; }; f git push`).
    if SUB.search(a0) or any(v not in KNOWN_VARS for v in re.findall(r"\$\{?([^\s/}]+)", a0)):
        raise Denied("the program is a variable with no known value or a substitution: can't be analyzed.")
    if b in ("for", "select", "case"):
        if b != "case" and len(argv) > 1:
            variables[argv[1]] = None  # the loop variable: unknown value
        return
    if b == "cd":  # the folder is followed: `cd /tmp/x && cp a b` writes into a temp folder
        dest = os.path.expanduser(argv[1] if len(argv) > 1 else "~")
        # Relative to the agent's REAL cwd (the hook JSON's): subagents start at the main
        # root, so `cd src && rm -rf x` is the user's checkout, not the agent's folder.
        base = CTX["cwd"] or CTX["root"] if variables.get(CWD) is None else variables.get(CWD)
        variables[CWD] = (False if "$" in dest or SUB.search(dest) or dest == "-"  # `cd -`: unknown
                          or (base is False and not dest.startswith("/"))
                          else os.path.normpath(os.path.join(base or "/", dest)))
    if b in ("pushd", "popd") and CTX["exact"]:
        variables[CWD] = False  # not followed: the folder is unknown from here on
    if b in ("export", "local", "declare", "readonly", "typeset"):
        assign(argv[1:], variables)
    if b == "eval":
        yield from commands(" ".join(argv[1:]), depth + 1, variables)
        return
    if b in SHELLS:
        args = argv[1:]
        if any(re.fullmatch(r"-[a-zA-Z]*c[a-zA-Z]*", x) for x in args if x.startswith("-")):
            rest = skip_options(args, ("-o", "+o"))
            yield from commands(rest[0] if rest else "", depth + 1, variables)
            return
        if not skip_options(args, ("-o", "+o")):
            raise Denied(f"{b} without a script or -c reads stdin: can't be analyzed.")
        # `cat x.sh | bash -s 30 --merge`: with -s the script arrives on stdin and what
        # follows are ITS arguments (not a script to look for), like `bash <`.
        if any(re.fullmatch(r"-[a-zA-Z]*s[a-zA-Z]*", x) for x in args if x.startswith("-")):
            raise Denied(f"{b} -s reads the script from stdin: can't be analyzed.")
    if b in SHELLS or interpreter(b) or b in ("source", "."):
        s, _, _ = parts(argv)
        # `bash <(curl …)`, `… | sh /dev/stdin`: the script arrives through a pipe, like stdin.
        if s and (SUB.search(s) or s == "-" or s.startswith(("/dev/stdin", "/dev/fd/", "/proc/self/fd/"))):
            raise Denied(f"{b} reading its script from a pipe or substitution: can't be analyzed.")
    if interpreter(b):
        s, _, code = parts(argv)
        info = any(x in ("-v", "-V", "--version", "-h", "--help") for x in argv[1:])
        if not s and not code and not info:
            raise Denied(f"{b} without a script or inline code reads stdin: can't be analyzed.")
    if b == "find":
        for k, x in enumerate(argv):
            if x in ("-exec", "-execdir", "-ok", "-okdir"):
                end = next((j for j in range(k + 1, len(argv)) if argv[j] in (";", "+")), len(argv))
                yield from simple(argv[k + 1:end], [], depth + 1, variables)
    yield Cmd(argv, redir, variables.get(CWD))


def interpreter(b):
    return "python" if PY.fullmatch(b) else b if b in INTERPRETERS else None


def parts(argv):
    """→ (script, its arguments, [inline code]) of `python3 X`, `node -e "…"`, `bash X`,
    `source X`… or (X, args, []) when X is the program itself."""
    if not argv:
        return None, [], []
    b = os.path.basename(argv[0])
    i = interpreter(b)
    if not (i or b in SHELLS or b in ("source", ".")):
        return argv[0], argv[1:], []
    args, code = argv[1:], []
    if i == "deno" and args[:1] == ["eval"]:
        return None, [], args[1:2]
    while args and args[0].startswith("-") and args[0] != "-":
        a = args[0]
        if a.startswith(("--eval=", "--print=")):
            code.append(a.split("=", 1)[1])
            args = args[1:]
        elif i in CODE_OPT and re.fullmatch(CODE_OPT[i], a) and len(args) > 1:
            code.append(args[1])
            args = args[2:]
        elif a == "-m" and i == "python":  # `python -m module`: a module runs, not a script nor stdin
            return MODULE, args[2:], []
        else:
            args = args[2:] if a in ("-W", "-X", "-r", "--require", "--import", "-I", "-M") else args[1:]
    if code:
        return None, [], code
    return (args[0], args[1:], []) if args else (None, [], [])


def resolved(s, cwd=None):
    """A script's real path (follows symlinks): a link to a protected script doesn't slip through."""
    p = os.path.normpath(os.path.join(cwd or CTX["cwd"] or CTX["root"], os.path.expanduser(s)))
    return os.path.realpath(p)


# ── Rules ────────────────────────────────────────────────────────────────────

TMPS = ("/tmp/", "/private/tmp/", "/private/var/folders/", "/var/folders/",
        os.path.realpath(tempfile.gettempdir()) + "/")


def absolute(p, cwd):
    """Absolute path WITHOUT following the LAST link (rm/ln act on the link, not its target)
    but following the folder's: `/tmp/link-to-repo/x` isn't temporary. None if unknown."""
    p = os.path.expanduser(p)
    if not p.startswith("/"):
        if cwd is False:
            return None
        p = os.path.join(cwd or CTX["cwd"] or CTX["root"], p)
    p = os.path.normpath(p)
    return os.path.join(os.path.realpath(os.path.dirname(p)), os.path.basename(p))


def temporary(p, cwd=None, root_ok=False):
    """Is the path in a temp folder? `root_ok=True` also accepts the root (/tmp/) as a cp target."""
    if p.startswith(("$TMPDIR", "${TMPDIR}")):
        return True
    if "$" in p:  # `/tmp/rev/out-$p.txt` (a loop variable): the literal folder in front counts
        pre = p[:p.index("$")]
        if "/.." in p[len(pre):] or not os.path.dirname(pre):
            return False
        p = os.path.join(os.path.dirname(pre), "x")
    rp = absolute(p, cwd)
    # A project that lives under /tmp isn't temporary, nor is a folder that holds it.
    if rp and ((rp + "/").startswith(CTX["root"] + "/") or (not root_ok and (CTX["root"] + "/").startswith(rp + "/"))):
        return False
    return bool(rp) and (rp + "/").startswith(TMPS) and (root_ok or (rp + "/") not in TMPS)


def outside(p, cwd):
    """Does the path leave a feature folder? Resolved against the real cwd (and its `cd`s):
    outside is anything not under `.worktrees/<slug>/…` nor in a temp folder (`.`, `*`, `$X` too)."""
    if temporary(p, cwd):
        return False
    if p in (".", "./", "*") or p.startswith("$"):
        return True
    rp = absolute(p, cwd)
    return not rp or not re.match(re.escape(CTX["root"]) + r"/\.worktrees/[^/]+/.", rp)


def under_root(p, cwd, regex):
    """Does the path, relative to the main root, match `regex`? (`paths_match`). Unknown → no."""
    if "$" in p or SUB.search(p):
        return False
    rp = absolute(p, cwd)
    if not rp:
        return False
    rel = os.path.relpath(rp, CTX["root"])
    return not rel.startswith("..") and bool(re.search(regex, rel))


def expands_to(t, names):
    """Is the token one of `names`? With wildcards too (`.env*`, `.en?`, `{.env,x}`): the shell expands them."""
    if not names:
        return False
    base = os.path.basename(t)
    # Same first character: a bare `*` doesn't expand to dotfiles in the shell.
    if re.search(r"[*?\[]", base) and any(fnmatch.fnmatchcase(n, base) and base[:1] == n[:1] for n in names):
        return True
    alt = "|".join(re.escape(n) for n in names)
    return bool(re.search(rf"(^|[/{{,=])({alt})([}},]|$)", t))


def matches(r, c):
    t = r["type"]
    if t == "token":
        if r.get("except") and c.argv and re.fullmatch(r["except"], os.path.basename(c.argv[0])):
            return False
        # `find -name '.e*'`: a find pattern (quoted), not expanded by the shell.
        find_pattern = {k + 1 for k, x in enumerate(c.raw)
                        if os.path.basename(c.raw[0]) == "find" and x in ("-name", "-iname", "-path", "-wholename")}
        return any(re.fullmatch(r["regex"], x) or (k not in find_pattern and expands_to(x, r.get("wildcards")))
                   for k, x in enumerate(c.raw + [d for _, d in c.redir]))
    if t == "redirect":
        writes = [d for op, d in c.redir if ">" in op and not re.fullmatch(r"\d+|-", d)]
        if r.get("paths_match"):
            return any(under_root(d, c.cwd, r["paths_match"]) for d in writes)
        return any(not (d == "/dev/null" or temporary(d, c.cwd)) for d in writes)
    if t == "code":
        _, _, code = parts(c.argv)
        return any(re.search(r["regex"], x) for x in code)
    if t == "executes":
        s, args, _ = parts(c.argv)
        if not s or s == MODULE or not (re.search(r["script"], s) or re.search(r["script"], resolved(s, c.cwd))):
            return False
        if "option" in r:
            # A value-less flag (`pr_wait.sh N --merge`): the exact flag, a `--` prefix of
            # it (argparse abbreviates long options), `--merge=…`, or an argument that
            # can't be read: it has `$`, is a $(…)/`…` substitution (marker __SUBn__), is
            # the `{}` xargs/find use for their placeholder, or is what xargs reads from
            # stdin (marker XARGS).
            o = r["option"]
            for a in args:
                name = a.split("=", 1)[0]
                if ("$" in a or SUB.search(a) or a in ("{}", XARGS) or name == o
                        or (len(name) > 2 and name.startswith("--") and o.startswith(name))):
                    return True
            return False
        if "option_prefix" not in r:
            return True
        for k, a in enumerate(args):  # an option that only matters with a given value
            if not a.startswith(r["option_prefix"]):
                continue
            v = a.split("=", 1)[1] if "=" in a else (args[k + 1] if k + 1 < len(args) else "")
            if v == r["value"] or "$" in v:
                return True
        return False
    # program
    pats, argv = r["argv"], c.argv
    if len(argv) < len(pats) or not re.fullmatch(pats[0], os.path.basename(argv[0])):
        return False
    if not all(re.fullmatch(p, x) for p, x in zip(pats[1:], argv[1:])):
        return False
    rest, skip, script_given = [], False, False
    for x in argv[len(pats):]:
        if skip:
            skip = False
        elif r.get("skip") and re.fullmatch(r["skip"], x):
            skip = script_given = True
        else:
            # git accepts long-option prefixes: `--al` = `--all`, `--upd` = `--update`.
            longs = [lg for lg in r.get("longs", []) if len(x) > 2 and "=" not in x and lg.startswith(x)]
            rest.append(longs[0] if x.startswith("--") and longs else x)
    # `cat X | tee target`: what goes into tee comes from another command on the same line.
    if r.get("line_names") and not re.search(r["line_names"], CTX.get("line", "")):
        return False
    if r.get("redirect_to"):  # `cat X > target`: the input (`< X`) counts as an argument
        if not any(">" in op and re.search(r["redirect_to"], d) for op, d in c.redir):
            return False
        rest = rest + [d for op, d in c.redir if "<" in op]
    if not all(any(re.fullmatch(p, x) for x in rest) for p in r.get("any", [])):
        return False
    paths = [x for x in rest if not x.startswith("-") and x]
    if r.get("first_is_script") and not script_given and paths:
        paths = paths[1:]  # `sed -i 's/a/b/' f`: without -e, the first argument is the script, not a file
    if r.get("no_paths") and paths:
        return False
    if r.get("paths_outside") and not any(outside(x, c.cwd) for x in paths):
        return False
    if r.get("paths_match") and not any(under_root(x, c.cwd, r["paths_match"]) for x in paths):
        return False
    if r.get("except_temp") and paths and all(temporary(x, c.cwd) for x in paths):
        return False
    if r.get("dest_temp") and paths and temporary(paths[-1], c.cwd, root_ok=True):
        return False
    return True


# ── The main checkout never leaves the main branch (everyone, main session included) ──

MAIN_CHECKOUT_REASON = (
    "the main checkout is shared by every session (hooks, guard, agents and scripts load from "
    f"it): it ALWAYS stays on {MAIN_BRANCH}. To work on a branch, use your own folder: "
    "scripts/worktree.sh <area>-<slug> | docs-<topic> (creates .worktrees/<name>). To restore "
    "files: git checkout -- <file> (or git restore).")
NEW_BRANCH = {"-c", "-C", "-b", "-B", "--create", "--force-create", "--orphan", "--detach", "-d", "-"}


def leaves_main(c):
    """`git switch|checkout` that leaves the folder on another branch or commit: a target
    other than the main branch, a new or orphan branch, a detached HEAD, `-` (the previous
    branch; also as short clusters `-qb x`, `-cx` or `--create=x`). Going to the main branch,
    `git checkout -- file` and `git checkout .` (restoring files) don't count."""
    a = c.argv
    if len(a) < 2 or a[0] != "git" or a[1] not in ("switch", "checkout"):
        return False
    rest = a[2:]
    if "--" in rest:
        return False
    if any(t in NEW_BRANCH or t.startswith(("--create=", "--force-create=", "--orphan="))
           or re.fullmatch(r"-[a-zA-Z]*[bBcCd].*", t) for t in rest):
        return True
    targets = [t for t in rest if not t.startswith("-")]
    return bool(targets) and targets not in ([MAIN_BRANCH], ["."])


def folder_of(c):
    """Where the git acts: `git -C <dir>` (chainable, relative to the command's folder) or
    the command's own folder (after its `cd`s)."""
    base = c.cwd or CTX["cwd"] or CTX["root"]
    a, i = c.raw, 1
    while i < len(a) and a[i].startswith("-"):
        if a[i] == "-C" and i + 1 < len(a):
            base = os.path.join(base, os.path.expanduser(a[i + 1]))
            i += 2
        elif a[i] in ("-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env"):
            i += 2
        else:
            i += 1
    return base


def is_main_checkout(folder):
    """Is `folder` inside THIS project's main checkout (the one CTX["root"] belongs to), not in
    one of its worktrees? Another repo's main checkout doesn't count: `git -C ~/other-repo
    switch -c x` has nothing to do with this project, so the rule mustn't fire there."""
    # `mkdir -p s && cd s && git switch -c x`: `s` doesn't exist yet when judged; its parent counts.
    folder = os.path.abspath(folder)
    while not os.path.isdir(folder) and os.path.dirname(folder) != folder:
        folder = os.path.dirname(folder)
    top = git("rev-parse", "--show-toplevel", cwd=folder)
    main = main_checkout(CTX["root"])
    return bool(top and main) and os.path.realpath(top) == main


def main_checkout_off_main(line):
    """The reason if some command of `line` moves this project's main checkout off the main
    branch; otherwise None. Applies to EVERYONE: it was a main session that crossed another."""
    try:
        cmds = list(commands(line))
    except Denied:
        return None  # what can't be analyzed is judged by the other rules (for the main session: none)
    for c in cmds:
        if leaves_main(c) and is_main_checkout(folder_of(c)):
            return MAIN_CHECKOUT_REASON
    return None


# ── Core files: locked outside sdd-base (everyone); sdd.config.json: not for subagents ──

LOCK = ".claude/core.lock.json"
CONFIG_REASON = (f"{sdd_config.FILE} holds the project's settings (the guard's included): subagents don't "
                 "write it. Report the change you need to the orchestrator.")


def core_files(root):
    """The core files listed in the lock, plus the lock. No lock (a project not migrated yet, CI
    says so) → only the lock's path. None if it can't be read → all of `.claude/` is locked."""
    try:
        with open(os.path.join(root, LOCK), encoding="utf-8") as f:
            files = json.load(f)["files"]
    except FileNotFoundError:
        return {LOCK}
    except Exception:
        return None
    return {*files, LOCK} if files and isinstance(files, dict) else None


@functools.lru_cache(None)
def homes(root):
    """The folders a path can belong to: `root` and, if it's a worktree, the main checkout first
    (its other feature folders count too). Asks git only then."""
    main = main_checkout(root) if os.path.isfile(os.path.join(root, ".git")) else ""
    return [main, root] if main else [root]


def project_rel(path, root):
    """An absolute path relative to its checkout: the main one, `root`, or the feature folder
    (`.worktrees/<name>/` is stripped). "." = the whole project, "" = a whole feature folder,
    None = outside the project."""
    for home in homes(root):
        rel = os.path.relpath(path, home)
        if rel != ".." and not rel.startswith("../"):
            return re.sub(r"^(\.worktrees/[^/]+(/|$))+", "", rel)
    return None


def touched(rel, kind, core):
    """The core file that writing `rel` changes, or None. `kind`: "file" = that exact path;
    "folder" = also a folder that holds one (rm, mv); "merge" = the same and a whole feature
    folder counts too (removing one is normal work; copying another tree over it isn't).
    A pair (kind, source folder) = a tree that can be looked into: only the core files that
    exist in it count. Wildcards match as in the shell: name by name, `*` doesn't match a
    leading dot."""
    kind, source = kind if isinstance(kind, tuple) else (kind, None)
    if rel is None or (rel == "" and kind != "merge"):
        return None
    want = [] if rel in ("", ".") else rel.split("/")

    def same(have):
        return all(h == w or (fnmatch.fnmatchcase(h, w) and not (h[0] == "." and w[0] != "."))
                   for h, w in zip(have, want))
    if core is None:  # unreadable lock: anything under .claude/, at any depth
        return (rel if want else LOCK) if same([".claude"]) and (kind != "file" or len(want) > 1) else None
    for f in sorted(core):
        have = f.split("/")
        if (len(have) == len(want) or (kind != "file" and len(have) > len(want))) and same(have) and (
                source is None or os.path.lexists(os.path.join(source, *have[len(want):]))):
            return f
    return None


def braces(t):
    """`{a,b}.sh` → both names, as the shell expands them (`cp x{,.bak}`). Not text with spaces."""
    m = re.search(r"(?<!\$)\{([^{}\s]*,[^{}\s]*)\}", t)
    if not m or re.search(r"\s", t) or t.count("{") > 4:
        return [t]
    return [y for x in m.group(1).split(",") for y in braces(t[:m.start()] + x + t[m.end():])]


def options(args, valued="(?!)"):
    """→ ([(option, its value or "")], [the other arguments]). `valued`: regex of the options
    that take the next argument."""
    opts, rest, k = [], [], 0
    while k < len(args):
        a = args[k]
        k += 1
        if a == "--":
            return opts, rest + args[k:]
        if not a.startswith("-") or a == "-":
            rest.append(a)
        elif a.startswith("--") and "=" in a:
            opts.append(tuple(a.split("=", 1)))
        elif re.fullmatch(valued, a) and k < len(args):
            opts.append((a, args[k]))
            k += 1
        else:
            opts.append((a, ""))
    return opts, rest


# Per program: the options that take a value (so it isn't taken for a file).
VALUED = {
    "sed": r"-[nErsuz]*[efl]|--expression|--file|--line-length",
    "perl": r"-(?![mM])[a-zA-Z0-9]*[eE]|-I", "ruby": r"-[a-zA-Z0-9]*e|-[rI]",
    "truncate": r"-[co]*[sr]|--size|--reference", "touch": r"-[acmh]*[rdt]|--reference|--date|--time",
    "shred": r"-[a-z]*[ns]|--iterations|--size",
    "cp": r"-[a-zA-Z]*[tS]|--target-directory|--suffix", "mv": r"-[a-zA-Z]*[tS]|--target-directory|--suffix",
    "ln": r"-[a-zA-Z]*[tS]|--target-directory|--suffix",
    "install": r"-[a-zA-Z]*[tSmog]|--target-directory|--suffix|--mode|--owner|--group",
    "rsync": r"-[a-zA-Z]*[efTBM]|--(rsh|filter|exclude|include|exclude-from|include-from|files-from|temp-dir|"
             r"backup-dir|suffix|max-size|min-size|bwlimit|timeout|port|rsync-path|chmod|chown|log-file|out-format|"
             r"compare-dest|copy-dest|link-dest|partial-dir|password-file|block-size|info|debug)",
    "git restore": r"-[SWq]*s|--source|--pathspec-from-file",
    "git checkout": r"-[bB]|--orphan|--conflict|--pathspec-from-file",
}
IN_PLACE = {"sed": r"-[nErsuz]*i.*|--in-place", "perl": r"-[0-9aclnpsStTuUwWX]*i.*", "ruby": r"-[0-9alnpsSwW]*i.*"}


def written(c):
    """[(absolute path, kind)] of what a simple command writes or deletes (kinds: `touched`).
    What can't be read (a variable, another command's output) is left out."""
    out, a, where = [], c.argv, c.cwd
    b = os.path.basename(a[0]) if a else ""
    if b == "git" and where is not False:
        where = folder_of(c)
        where = False if "$" in where or SUB.search(where) else where

    def at(p):
        return None if not p or "$" in p or "\0" in p or SUB.search(p) else absolute(p, where)

    def add(paths, kind):
        for p in map(at, paths):
            if p:
                out.append((p, kind))
                if "folder" not in (kind, kind[0]) and os.path.islink(p):  # writing through a link; rm removes the link
                    out.append((os.path.realpath(p), kind))

    def into(sources, dest, tree):
        """Copies or moves `sources` to `dest`: if it's a folder, to dest/<name of each one>."""
        d = at(dest)
        if not d:
            return

        def kind_of(kind, src):
            """With its source, if it can be read now: then only what it holds lands. If it can't
            (a variable, a remote, not there yet) or rsync also deletes, anything may."""
            if not tree or not src or not os.access(src, os.R_OK | os.X_OK) or (b == "rsync" and has(r"--del.*")):
                return kind if tree else "file"
            return kind, src
        if not (len(sources) > 1 or dest.endswith("/") or os.path.isdir(d)):
            add([d], kind_of("folder", at(sources[0]) if sources else None))
            return
        for s in sources:
            contents = s.endswith("/") if b == "rsync" else False
            full, name = at(s), os.path.basename(s.rstrip("/"))
            names = [name]
            if full and re.search(r"[*?\[]", name):  # what it matches now; if nothing yet, the pattern
                names = [os.path.basename(x) for x in glob.glob(full)[:500]] or names
            for n in names:
                src = full and (full if n == name else os.path.join(os.path.dirname(full), n))
                if contents or n in ("", ".", ".."):
                    add([d] if tree else [], kind_of("merge", src))
                else:
                    add([os.path.join(d, n)], kind_of("folder", src))

    add([d for op, d in c.redir if ">" in op], "file")
    if not a:
        return out
    args = [y for x in a[1:] if x for y in braces(x)]
    if b == "git":
        verb, args = (args[0], args[1:]) if args else ("", [])
        opts, rest = options(args, VALUED.get(f"git {verb}", "(?!)"))
        if verb in ("rm", "mv") and not any(re.fullmatch(r"-n|--dry-run", o) for o, _ in opts):
            add(rest if verb == "rm" else rest[:-1], "folder")
            if verb == "mv" and len(rest) > 1:
                into(rest[:-1], rest[-1], True)
        elif verb == "restore":
            rev = next((v or o[2:] for o, v in opts if re.match(r"-[SWq]*s|--source$", o)), "HEAD")
            add(rest if other_version(rev) else [], "merge")
        elif verb == "checkout":
            if "--" in args:
                k = args.index("--")
                revs, paths = options(args[:k], VALUED["git checkout"])[1], args[k + 1:]
            else:
                revs, paths = rest[:1], rest[1:]
                if revs and os.path.lexists(at(revs[0]) or "/"):
                    revs = []  # `git checkout a.txt b.txt`: files, not a version
            add(paths if revs and other_version(revs[0]) else [], "merge")
        return out
    opts, rest = options(args, VALUED.get(b, "(?!)"))

    def has(regex):
        return any(re.fullmatch(regex, o) for o, _ in opts)
    if b in IN_PLACE:
        if has(IN_PLACE[b]):
            script = has(r"-[nErsuz]*[ef]|--expression|--file" if b == "sed" else r"-[a-zA-Z0-9]*[eE]")
            add(rest if script else rest[1:], "file")
    elif b in ("tee", "truncate", "touch"):
        add(rest, "file")
    elif b == "dd":
        add([x[3:] for x in rest if x.startswith("of=")], "file")
    elif b in ("rm", "unlink", "shred"):
        add(rest, "folder")
    elif b in ("cp", "mv", "ln", "install", "rsync"):
        if (b == "install" and has(r"-[a-zA-Z]*d|--directory")) or (
                b == "rsync" and has(r"-[a-zA-Z]*n[a-zA-Z]*|--dry-run")):
            return out
        dest = next((v for o, v in opts if re.fullmatch(r"-[a-zA-Z]*t|--target-directory", o) and v), None)
        if dest is None and b == "ln" and len(rest) == 1:
            dest = "."
        elif dest is None and len(rest) > 1:
            rest, dest = rest[:-1], rest[-1]
        if b == "mv":
            add(rest if dest else [], "folder")
        if dest:
            into(rest, dest, b in ("mv", "rsync") or has(r"-[a-zA-Z]*[rRa][a-zA-Z]*|--recursive|--archive"))
    return out


def other_version(rev):
    """Does taking files from `rev` change them? Not from HEAD or the main branch: that's how a
    core file changed by mistake is put back. An unreadable one passes."""
    return not (rev in ("HEAD", "@", MAIN_BRANCH, f"origin/{MAIN_BRANCH}") or "$" in rev or SUB.search(rev))


def write_targets(d, root):
    """[(path relative to its checkout, kind)] of everything the call writes or deletes."""
    tool, inp = d.get("tool_name", ""), d.get("tool_input") or {}
    if tool in EDIT_TOOLS:
        raw = inp.get("file_path") or inp.get("notebook_path") or ""
        found = [(absolute(raw, None), "file"), (resolved(raw), "file")] if raw else []
    elif tool == "Bash":
        found = [w for c in readable_commands(inp.get("command", "")) for w in written(c)]
    else:
        return []
    return [(project_rel(p, root), kind) for p, kind in dict.fromkeys(found)]


def core_write(d, root, targets=None):
    """The reason if the call writes or deletes a core file; otherwise None."""
    targets = write_targets(d, root) if targets is None else targets
    core = core_files(root) if targets else set()
    for rel, kind in targets:
        f = touched(rel, kind, core)
        if f:
            return (f"«{f}» is a core file, locked in this project. Change it in sdd-base "
                    f"({sdd_config.SOURCE}) and bring it with scripts/sdd-update.sh; if only this project "
                    "needs a different rule, write it in AGENTS.md «Exceptions».")
    return None


def decide(d, perms, root, main_rule=True, base=None):
    """→ None if allowed; otherwise the reason. Pure: the self-test calls it in-process too.
    `main_rule=False` (only the self-test, `--no-main-rule`): its per-role cases mustn't depend
    on whether the root is the main checkout (CI) or a worktree (local). `base`: is this
    sdd-base? None = ask git, and only when a core file is about to be written."""
    agent = d.get("agent_type") or ""
    tool, inp = d.get("tool_name", ""), d.get("tool_input") or {}
    CTX["root"], CTX["cwd"] = root, os.path.realpath(d.get("cwd") or root)
    CTX["line"] = inp.get("command", "") if tool == "Bash" else ""
    if main_rule and tool == "Bash":
        reason = main_checkout_off_main(inp.get("command", ""))
        if reason:
            return reason
    targets = write_targets(d, root)
    reason = core_write(d, root, targets)
    if reason and not (sdd_config.is_base(root) if base is None else base):
        return reason
    if not d.get("agent_id") and not agent:
        return None  # main session
    if perms is None:
        return (f"no valid .claude/permissions.json, or its additions in {sdd_config.FILE} «guard» are invalid: "
                "without them no subagent acts (tell the orchestrator).")
    if any(touched(rel, kind, {sdd_config.FILE}) for rel, kind in targets):
        return CONFIG_REASON
    roles = perms["roles"]
    role = roles.get(agent, roles["*"])
    role = roles[role] if isinstance(role, str) else role

    if tool in EDIT_TOOLS:
        raw = inp.get("file_path") or inp.get("notebook_path") or ""
        p = os.path.realpath(raw if os.path.isabs(raw) else os.path.join(d.get("cwd") or root, raw))
        rel = os.path.relpath(p, root)
        for r in perms["never_edit"]:
            if re.search(r["regex"], rel):
                return r["reason"]
        if any(re.fullmatch(x, rel) for x in role["edit"]) or (role.get("temp") and temporary(p)):
            return None
        return f"{role.get('reason_edit', 'you may not edit that file.')} (tried {rel})"

    if tool != "Bash":
        return None
    if role["terminal"] is False:
        return role.get("reason_terminal", "no terminal.")
    try:
        cmds = list(commands(inp.get("command", "")))
    except Denied as e:
        return str(e)
    for r in perms["commands"]:
        who = r.get("roles", ["*"])
        if "*" not in who and agent not in who:
            continue
        if any(matches(r, c) for c in cmds):
            return r["reason"]
    return None


def main():
    def flag(name, default=None):
        return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else default
    try:
        d = json.load(sys.stdin)
    except Exception:
        sys.exit(0)
    CALL.update(d)
    root = os.path.realpath(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd())
    perms = None
    if d.get("agent_id") or d.get("agent_type"):  # the main session has no permissions to read
        try:  # the settings next to this hook, like the permissions: the ones that govern
            perms = load(flag("--permissions", PERMISSIONS),
                         sdd_config.load(os.path.join(HERE, "..", ".."), flag("--config")))
        except sdd_config.ConfigError:
            pass
    base = {"yes": True, "no": False}.get(flag("--base"))
    reason = decide(d, perms, root, main_rule="--no-main-rule" not in sys.argv, base=base)
    if reason:
        who = d.get("agent_type") or ("subagent" if d.get("agent_id") else "main session")
        print(f"[guard · {who}] Blocked: {reason}", file=sys.stderr)
        sys.exit(2)
    sys.exit(0)


if __name__ == "__main__":
    main()
