#!/usr/bin/env python3
"""UserPromptSubmit: reminds the orchestrator of the flow and its state on EVERY message.

WHY. In long sessions the AGENTS.md loaded at the start loses weight and steps get
skipped (delegating, asking for the OK, closing docs). This re-injects the step each open
spec is at and what gets forgotten most. It goes into the context of EVERY message, so
it's short (<= 600 characters with 1 open spec + 1 pending PR, measured by
scripts/test-hooks.sh): the rest of the rules live in the skill `sdd` and areas/README.md.
State lines (not bootstrapped, spec + step, PR to merge, docs mode, main checkout off the
main branch, dirty main) are never trimmed.
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(__file__))
import sdd_config  # noqa: E402
from sdd_state import (KEEP_DONE, MAIN_BRANCH, MAX_AREAS, ROOT, STEPS, areas, closed_unmerged_branches,  # noqa: E402
                       crowded_done, current_step, git, main_checkout, open_specs, split_name)


def not_bootstrapped():
    """A project made from the template whose AGENTS.md is still missing or has placeholders.
    sdd-base IS the template, so never there."""
    if sdd_config.is_base(ROOT):
        return False
    try:
        todo = "TO" "DO"  # in two halves: sdd-core.mjs rejects placeholders in core files
        with open(os.path.join(ROOT, "AGENTS.md"), encoding="utf-8", errors="replace") as f:
            return bool(re.search(f"{todo}:|`{todo}`", f.read()))
    except OSError:
        return True


try:
    json.load(sys.stdin)
except Exception:
    pass

lines = ["[SDD reminder — skill `sdd`]"]
if not_bootstrapped():
    lines.append("· ⚠ Not bootstrapped (TODOs in AGENTS.md): run skill bootstrap.")
specs = open_specs()
if specs:
    for sid, where, checks, branch in specs:
        i = current_step(checks)
        nxt = STEPS[i] if i < len(STEPS) else "closed: move the spec to done/"
        lines.append(f"· spec {sid} ({branch or where}) → next step: {i + 1} {nxt}")
        want = "feat/" + sid.replace("/", "-", 1)
        if branch and branch != MAIN_BRANCH and branch != want:
            lines.append(f"  ⚠ spec {sid} is on {branch}; its branch must be {want} (one spec = one branch).")
else:
    lines.append("· No open specs. Long or parallelizable task? Recommend the SDD flow yourself; small? Do it directly.")
for b, d in closed_unmerged_branches():
    name = os.path.basename(d)
    # A docs/… branch never had a spec (docs mode): not a closed spec, but its PR also needs the OK.
    if b.startswith("docs/"):
        lines.append(f"· {b}: docs mode, PR to merge (OK; HISTORY line?) → scripts/worktree.sh {name} --rm.")
    else:
        parts = split_name(b[len("feat/"):], d)
        sid = "/".join(parts) if parts else b
        lines.append(f"· {b}: {sid} closed or not written yet; PR to merge (OK) → scripts/worktree.sh {name} --rm.")
n_areas = len(areas())
if n_areas > MAX_AREAS:
    lines.append(f"· ⚠ {n_areas} areas (healthy: 8-{MAX_AREAS}): propose to the user which to merge (areas/README.md «When to create an area»).")
for a, n in crowded_done():
    lines.append(f"· ⚠ areas/{a}/done/ has {n} specs: keep the {KEEP_DONE} most recent (git history keeps the rest).")
# The main checkout is shared by EVERY session: off the main branch, everyone's hooks, guard
# and scripts run from another branch (two chats crossed like this). It's the main checkout
# that is checked, not the cwd: a session in a worktree sees it too.
main_dir = main_checkout()
if main_dir:
    on = git("branch", "--show-current", cwd=main_dir)
    if on != MAIN_BRANCH:  # mutation: main-off
        lines.append(f"· ⚠ Main checkout on «{on or 'a detached commit'}», not {MAIN_BRANCH}: all sessions share it "
                     "→ switch it back; branches go in .worktrees/ (scripts/worktree.sh).")
if git("branch", "--show-current") == MAIN_BRANCH and git("status", "--porcelain"):
    lines.append(f"· ⚠ Uncommitted changes on {MAIN_BRANCH}: use a feat/<area>-<slug> or docs/<topic> branch + PR.")
lines += [
    "· Delegate; OK for spec, shared changes, merge; ONE background wait; big outputs → agent.",
    "· End with «Status» (Running · Pending · Need from you, self-contained).",
]
print("\n".join(lines))
