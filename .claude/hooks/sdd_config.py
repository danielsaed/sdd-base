#!/usr/bin/env python3
"""The project's settings (`sdd.config.json`) and "is this sdd-base?".

This is the ONLY reader of the file and the only home of its defaults: hooks import it, node
and bash scripts run it. A second reader would drift.

  python3 .claude/hooks/sdd_config.py [--root DIR] json | get a.b.c | is-base
    get      scalar as is; list = one per line; object = JSON
    is-base  exit 0 yes, 1 no
  Broken config or unknown key: message on stderr, exit 2.
"""
import argparse
import copy
import json
import os
import re
import subprocess
import sys

SOURCE = "danielsaed/sdd-base"  # the repo where the core files are changed
FILE = "sdd.config.json"

DEFAULTS = {
    "main_branch": "main",
    "worktree": {"shared_files": [".env"], "dep_dirs": ["node_modules"], "base_port": 3100},
    "baseline": {"command": ""},
    "setup": {"playwright_browser": "chromium"},
    "pr_wait": {"deploy": "none", "deploy_paths": "", "check": "", "version_cmd": ""},
    "opencode": {
        "models": {"haiku": "anthropic/claude-haiku-5-5", "sonnet": "anthropic/claude-sonnet-5-5",
                   "opus": "anthropic/claude-opus-5-5"},
        "variants": {"implementer": ["haiku", "opus"]},
    },
    "docs": {"default_limit": 200, "limits": {}},
    "guard": {"protected": [], "commands": [], "never_edit": []},
}

# What the defaults can't tell by themselves: the items of a list, and the values of an object
# whose keys are the project's to choose.
ITEMS = {
    "worktree.shared_files": str, "worktree.dep_dirs": str,
    "guard.protected": str, "guard.commands": dict, "guard.never_edit": dict,
}
FREE = {"opencode.models": str, "opencode.variants": [str], "docs.limits": int}
NAMES = {str: "a string", int: "an integer", dict: "an object", list: "a list"}


class ConfigError(Exception):
    pass


def _check(value, kind, key):
    """`kind` is a type, or [type] for a list of them. A bool is not accepted as an integer."""
    if isinstance(kind, list):
        _check(value, list, key)
        for i, item in enumerate(value):
            _check(item, kind[0], f"{key}[{i}]")
    elif type(value) is not kind:
        raise ConfigError(f"{FILE}: «{key}» must be {NAMES[kind]}, not {json.dumps(value)}")


def _merge(default, value, key=""):
    """Deep merge of the project's value over the default: objects merge, lists and scalars
    replace, unknown keys are ignored."""
    _check(value, dict, key or "(top level)")
    out = copy.deepcopy(default)
    for k, v in value.items():
        sub = f"{key}.{k}" if key else k
        if key in FREE:
            _check(v, FREE[key], sub)
            out[k] = v
        elif k not in default:
            continue
        elif isinstance(default[k], dict):
            out[k] = _merge(default[k], v, sub)
        else:
            _check(v, [ITEMS[sub]] if isinstance(default[k], list) else type(default[k]), sub)
            out[k] = v
    return out


def load(root, path=None):
    """The settings of the project at `root` (or of the file `path`). A missing file or key
    means the default; bad JSON or a wrong type raises ConfigError, never a silent default."""
    path = path or os.path.join(root, FILE)
    try:
        with open(path, encoding="utf-8-sig") as f:
            data = json.load(f)
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError) as e:
        raise ConfigError(f"{FILE}: can't read {path}: {e}") from e
    cfg = _merge(DEFAULTS, data)
    if os.environ.get("SDD_MAIN_BRANCH"):
        cfg["main_branch"] = os.environ["SDD_MAIN_BRANCH"]
    return cfg


def repo_of(url):
    """«owner/repo» (lowercase) of a git remote URL, or "": its last two segments, so https,
    ssh, `git@host:owner/repo` and a proxy URL with a path prefix all give the same."""
    url = re.sub(r"\.git$", "", url.strip().rstrip("/")).rstrip("/")
    last = re.split(r"[/:]", url)[-2:]
    return "/".join(last).lower() if len(last) == 2 and all(last) else ""


def is_base(root):
    """Is `root` a checkout of sdd-base? No remote, not a repo or git failing count as NO
    (locked): a project made by copying or `git init` must not be unlocked by accident."""
    try:
        r = subprocess.run(["git", "-C", root, "remote", "get-url", "origin"],
                           capture_output=True, text=True, timeout=5)
    except Exception:
        return False
    return r.returncode == 0 and repo_of(r.stdout) == SOURCE


def main(argv=None):
    here = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser(description="Read sdd.config.json.")
    ap.add_argument("--root", default=os.path.join(here, "..", ".."),
                    help="the project's folder (default: this script's repo)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("json")
    sub.add_parser("get").add_argument("key")
    sub.add_parser("is-base")
    args = ap.parse_args(argv)
    root = os.path.abspath(args.root)
    if args.cmd == "is-base":
        return 0 if is_base(root) else 1
    try:
        value = load(root)
        if args.cmd == "get":
            for k in args.key.split("."):
                if not isinstance(value, dict) or k not in value:
                    raise ConfigError(f"{FILE}: there is no key «{args.key}»")
                value = value[k]
    except ConfigError as e:
        print(e, file=sys.stderr)
        return 2
    if args.cmd == "get" and isinstance(value, list):
        for item in value:
            print(item if isinstance(item, str) else json.dumps(item, ensure_ascii=False))
    elif args.cmd == "get" and isinstance(value, str):
        print(value)
    else:
        print(json.dumps(value, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
