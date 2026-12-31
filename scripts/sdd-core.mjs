#!/usr/bin/env node
// The CORE of the workflow: the files that are the same in every project, changed only in
// sdd-base. This script holds their list, writes their lock, checks a project against it
// and applies a newer core over an older one.
//
//   node scripts/sdd-core.mjs --check               CI: exit 1 naming what differs, 2 no lock
//   node scripts/sdd-core.mjs --write               renews .claude/core.lock.json (sdd-base only)
//   node scripts/sdd-core.mjs --id                  prints the core id
//   node scripts/sdd-core.mjs --apply <sourceDir>   brings <sourceDir>'s core here
//                                                   (run it through scripts/sdd-update.sh)
//   --root <dir>   the project to act on (default: this script's repo)
//
// WHY --apply does everything it can fail on BEFORE the first write: an update that stops
// halfway, or that overwrites something a person changed, is worse than no update. It never
// writes a project file, and every file it changes is tracked and clean, so git restores it.
import { execFileSync, spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import {
  chmodSync, lstatSync, mkdirSync, readFileSync, renameSync, rmSync, rmdirSync, statSync, writeFileSync,
} from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

// Explicit paths, no globs: a new agent, skill, rule or script is the project's. Only
// --write reads this list; --check, the update and the guard read the lock's `files`.
export const CORE_FILES = [
  ".claude/rules/workflow.md",
  ".claude/permissions.json",
  ".opencode/plugins/sdd.js",
  ...["agent_guard", "closeout", "reminder", "sdd_config", "sdd_state"].map((n) => `.claude/hooks/${n}.py`),
  ...["implementer", "planner", "reader", "reviewer"].map((n) => `.claude/agents/${n}.md`),
  ...["sdd", "bootstrap"].map((n) => `.claude/skills/${n}/SKILL.md`),
  ...["worktree", "baseline", "setup", "pr_wait", "test-hooks", "sdd-update"].map((n) => `scripts/${n}.sh`),
  ...["check-docs", "sync-opencode", "sdd-core"].map((n) => `scripts/${n}.mjs`),
  ...["README.md", "guard_selftest.py", "opencode_selftest.mjs", "opencode_e2e.mjs", "claude_e2e.mjs",
    "pr_wait_selftest.sh", "core_selftest.sh"].map((n) => `scripts/verify/${n}`),
  "areas/README.md",
  ...["README", "spec", "plan"].map((n) => `areas/_template/${n}.md`),
  "areas/workflow/README.md",
  ".github/workflows/sdd.yml",
];
const AGENTS_LINE = "> **Workflow rules:** [.claude/rules/workflow.md](.claude/rules/workflow.md) (read before any task; Claude Code and OpenCode load it by themselves).";
const LOCK = ".claude/core.lock.json";
const SETTINGS = ".claude/settings.json";
const MCP = ".mcp.json";
const IGNORE = ".gitignore";
// What a lock may never name as core, whatever the source says: the update would write it.
const PROJECT_FILES = [
  /^(agents\.md|readme\.md|license|sdd\.config\.json|opencode\.json|\.mcp\.json|\.gitignore)$/,
  /(^|\/)\.env(\.|$)/, /^\.claude\/(settings[^/]*\.json|core\.lock\.json)$/, /^\.git\//, /^docs\//,
  /^areas\/(history|backlog)\.md$/, /^areas\/[^/]+\/(open|done)\//, /^areas\/(?!workflow\/|_template\/)[^/]+\//,
  /^\.github\/workflows\/ci\.yml$/, /^\.opencode\/agents\//,
];
// Built in pieces so this file doesn't match itself.
const PLACEHOLDERS = ["CUSTOMIZE" + " PER PROJECT", "TODO" + ":", "`TODO" + "`"];

const HERE = path.dirname(fileURLToPath(import.meta.url));
const HOOKS = path.join(HERE, "..", ".claude", "hooks");

class Refusal extends Error {
  constructor(message, code = 1) { super(message); this.code = code; }
}

// ── Reading ──────────────────────────────────────────────────────────────────
const statOrNull = (p) => { try { return lstatSync(p); } catch (e) { if (e.code === "ENOENT" || e.code === "ENOTDIR") return null; throw e; } };
const readOrNull = (p) => { try { return readFileSync(p); } catch (e) { if (e.code === "ENOENT" || e.code === "ENOTDIR") return null; throw e; } };
const sha = (data) => createHash("sha256").update(data).digest("hex");
// CRLF → LF first: a checkout with autocrlf holds the same file.
const hashOf = (buf) => sha(Buffer.from(buf.toString("latin1").replace(/\r\n/g, "\n"), "latin1"));
const fileHash = (root, f) => { const b = readOrNull(path.join(root, f)); return b === null ? null : hashOf(b); };
const sortKeys = (v) => (Array.isArray(v) ? v.map(sortKeys)
  : v && typeof v === "object" ? Object.fromEntries(Object.keys(v).sort().map((k) => [k, sortKeys(v[k])])) : v);
const canon = (v) => JSON.stringify(sortKeys(v));
const isObject = (v) => v !== null && typeof v === "object" && !Array.isArray(v);

function readJson(root, f) {
  const buf = readOrNull(path.join(root, f));
  if (buf === null) return { value: {}, text: null };
  const text = buf.toString("utf8");
  let value;
  try { value = JSON.parse(text.replace(/^\uFEFF/, "")); } catch (e) { throw new Refusal(`${f}: not valid JSON (${e.message})`); }
  if (!isObject(value)) throw new Refusal(`${f}: not a JSON object`);
  return { value, text };
}

const coreId = (lock) => sha(
  Object.keys(lock.files).sort().map((f) => `${f} ${lock.files[f]}\n`).join("") + canon(lock.shared) + lock.agents_line,
).slice(0, 12);

function readLock(root, who = "") {
  const bad = (why) => new Refusal(`${who}${LOCK}: ${why}`, 2);
  const buf = readOrNull(path.join(root, LOCK));
  if (buf === null) throw bad("missing (this project isn't on the locked core)");
  let lock;
  try { lock = JSON.parse(buf.toString("utf8")); } catch (e) { throw bad(`not valid JSON (${e.message})`); }
  const s = lock?.shared;
  if (!(isObject(lock) && isObject(lock.files) && Object.values(lock.files).every((h) => typeof h === "string")
    && typeof lock.core_id === "string" && typeof lock.agents_line === "string" && typeof lock.source === "string"
    && Array.isArray(s?.[SETTINGS]?.deny) && Array.isArray(s[SETTINGS].hooks)
    && isObject(s[MCP]?.servers) && Array.isArray(s[IGNORE]?.lines))) throw bad("not a core lock");
  return lock;
}

// ── Shared entries: what the core needs inside the project's own files ────────
const hookKey = (e) => canon([e.event, e.matcher ?? "", e.command]);
function listHooks(settings) {
  const out = [];
  const hooks = settings.hooks ?? {};
  if (!isObject(hooks)) throw new Refusal(`${SETTINGS}: «hooks» is not an object`);
  for (const [event, groups] of Object.entries(hooks)) {
    if (!Array.isArray(groups)) throw new Refusal(`${SETTINGS}: «hooks.${event}» is not a list`);
    for (const g of groups) for (const h of g?.hooks ?? []) {
      if (typeof h?.command === "string") out.push({ event, ...(g.matcher ? { matcher: g.matcher } : {}), command: h.command, hook: h });
    }
  }
  return out;
}
const denyOf = (settings) => {
  const deny = settings.permissions?.deny ?? [];
  if (!Array.isArray(deny)) throw new Refusal(`${SETTINGS}: «permissions.deny» is not a list`);
  return deny;
};
const serversOf = (mcp) => {
  const s = mcp.mcpServers ?? {};
  if (!isObject(s)) throw new Refusal(`${MCP}: «mcpServers» is not an object`);
  return s;
};
const linesOf = (text) => text.split("\n").map((l) => l.trimEnd()).filter((l) => l && !l.startsWith("#"));

function computeShared(root) {
  const settings = readJson(root, SETTINGS).value;
  return {
    [SETTINGS]: { deny: denyOf(settings), hooks: listHooks(settings).map(({ hook, ...e }) => e) },
    [MCP]: { servers: serversOf(readJson(root, MCP).value) },
    [IGNORE]: { lines: [...new Set(linesOf(readOrNull(path.join(root, IGNORE))?.toString("utf8") ?? ""))] },
  };
}

// ── "Am I sdd-base?": sdd_config.py is the only one who answers ───────────────
function isBase(root) {
  const r = spawnSync("python3", [path.join(HOOKS, "sdd_config.py"), "--root", root, "is-base"], { encoding: "utf8" });
  if (r.status === 0) return true;
  if (r.status === 1) return false;
  throw new Refusal(`can't run sdd_config.py is-base: ${r.error?.message ?? r.stderr}`, 2);
}
const baseName = () => execFileSync("python3", ["-B", "-c", "import sys; sys.path.insert(0, sys.argv[1]); import sdd_config; print(sdd_config.SOURCE)", HOOKS], { encoding: "utf8" }).trim();

// ── --check / --write ────────────────────────────────────────────────────────
function check(root) {
  const lock = readLock(root);
  const bad = [];
  const attempt = (f) => { try { f(); } catch (e) { if (!(e instanceof Refusal)) throw e; bad.push(e.message); } };
  for (const [f, want] of Object.entries(lock.files)) {
    const have = fileHash(root, f);
    if (have === null) { bad.push(`${f}: core file missing`); continue; } // [m:missing]
    if (have !== want) bad.push(`${f}: core file changed`); // [m:changed]
  }
  if (coreId(lock) !== lock.core_id) bad.push(`${LOCK}: core_id doesn't match its content (edited by hand)`); // [m:coreid]
  const shared = lock.shared;
  attempt(() => {
    const settings = readJson(root, SETTINGS).value;
    const deny = new Set(denyOf(settings));
    const hooks = new Set(listHooks(settings).map(hookKey));
    for (const d of shared[SETTINGS].deny) if (!deny.has(d)) bad.push(`${SETTINGS}: deny entry «${d}» removed`); // [m:deny]
    for (const h of shared[SETTINGS].hooks) if (!hooks.has(hookKey(h))) bad.push(`${SETTINGS}: ${h.event} hook removed or changed: ${h.command}`); // [m:hook]
  });
  attempt(() => {
    const servers = serversOf(readJson(root, MCP).value);
    for (const [name, value] of Object.entries(shared[MCP].servers)) {
      if (canon(servers[name] ?? null) !== canon(value)) bad.push(`${MCP}: server «${name}» removed or changed`); // [m:server]
    }
  });
  const lines = new Set(linesOf(readOrNull(path.join(root, IGNORE))?.toString("utf8") ?? ""));
  for (const l of shared[IGNORE].lines) if (!lines.has(l)) bad.push(`${IGNORE}: line «${l}» removed`); // [m:ignore]
  const agents = (readOrNull(path.join(root, "AGENTS.md"))?.toString("utf8") ?? "").split("\n").map((l) => l.trimEnd());
  if (!agents.includes(lock.agents_line)) bad.push(`AGENTS.md: the line pointing to the rules is gone. Put back:\n    ${lock.agents_line}`); // [m:agents]

  // sdd-base also checks that the lock is current and the core holds nothing per-project.
  if (isBase(root)) {
    if (canon(Object.keys(lock.files).sort()) !== canon([...CORE_FILES].sort())) bad.push(`${LOCK}: its files aren't CORE_FILES (run --write)`); // [m:keys]
    attempt(() => {
      if (canon(computeShared(root)) !== canon(shared) || lock.agents_line !== AGENTS_LINE) bad.push(`${LOCK}: shared entries are stale (run --write)`); // [m:stale]
    });
    for (const f of Object.keys(lock.files)) {
      const text = readOrNull(path.join(root, f))?.toString("utf8") ?? "";
      for (const p of PLACEHOLDERS) if (text.includes(p)) bad.push(`${f}: a core file can't hold «${p}» (project values go in project files)`); // [m:placeholder]
    }
  }
  if (bad.length) {
    console.error(bad.map((b) => `✗ ${b}`).join("\n"));
    console.error(`\n${bad.length} problem(s). The core is changed in ${lock.source} and brought with scripts/sdd-update.sh.`);
    return 1;
  }
  console.log(`✓ core ${lock.core_id}: ${Object.keys(lock.files).length} files and the shared entries are in place.`);
  return 0;
}

function write(root) {
  if (!isBase(root)) throw new Refusal(`--write only runs in sdd-base (${baseName()}, told by the origin remote): in a project the lock comes with the update.`, 2);
  const files = {};
  for (const f of [...CORE_FILES].sort()) {
    const h = fileHash(root, f);
    if (h === null) throw new Refusal(`core file missing, can't lock: ${f}`, 2);
    files[f] = h;
  }
  const lock = {
    why: "GENERATED by scripts/sdd-core.mjs --write in sdd-base. Don't edit.",
    source: baseName(), core_id: "", files, shared: computeShared(root), agents_line: AGENTS_LINE,
  };
  lock.core_id = coreId(lock);
  writeFileSync(path.join(root, LOCK), `${JSON.stringify(lock, null, 2)}\n`);
  console.log(`· ${LOCK}: core ${lock.core_id}, ${Object.keys(files).length} files`);
  return 0;
}

// ── --apply ──────────────────────────────────────────────────────────────────
const git = (root, ...args) => execFileSync("git", ["-C", root, ...args], { encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] });

function checkTarget(root) {
  let top, dir, common;
  try {
    [top, dir, common] = git(root, "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-dir", "--git-common-dir").split("\n");
  } catch { throw new Refusal(`${root} is not a git repo: without git a failed update can't be undone.`); }
  if (statSync(top).ino !== statSync(root).ino) throw new Refusal(`${root} is not the top of its repo (${top}).`);
  if (isBase(root)) throw new Refusal("this is sdd-base: the core is changed here, not brought from elsewhere."); // [m:base]
  if (dir === common) throw new Refusal("this is the main checkout, which stays on its main branch: run the update in a feature folder (scripts/worktree.sh)."); // [m:maincheckout]
}

// A path the update may write or delete: inside the project, not a project file, and
// reached through real folders only (a symlink would take the write somewhere else).
function checkPath(root, f) {
  if (path.posix.isAbsolute(f) || path.posix.normalize(f) !== f || f.startsWith("..") || f.includes("\\")) throw new Refusal(`«${f}»: not a path inside the project`);
  if (PROJECT_FILES.some((re) => re.test(f.toLowerCase()))) throw new Refusal(`«${f}» is a project file: a core can't own it`); // [m:projectfile]
  checkRegular(root, f);
}
function checkRegular(root, f) {
  const parts = f.split("/");
  for (let i = 1; i <= parts.length; i++) {
    const p = parts.slice(0, i).join("/");
    const st = statOrNull(path.join(root, p));
    if (!st) return;
    if (i < parts.length ? !st.isDirectory() : !st.isFile()) throw new Refusal(`${p}: expected a ${i < parts.length ? "folder" : "regular file"} there`);
  }
}

const dump = (value, was) => `${was?.startsWith("\uFEFF") ? "\uFEFF" : ""}${JSON.stringify(value, null, 2)}${was === null || was.endsWith("\n") ? "\n" : ""}`;

// New content of the three shared files (only those that change) and what changed.
function planShared(root, src, old, next) {
  const out = [], notes = [];
  const want = next.shared;

  const settings = readJson(root, SETTINGS);
  const s = structuredClone(settings.value);
  let changed = false;
  // Hooks the old core required and the new one doesn't: left behind, they'd point to a
  // deleted script, python exits 2 and every tool gets blocked.
  const wanted = new Set(want[SETTINGS].hooks.map(hookKey));
  const dropped = new Set(old.shared[SETTINGS].hooks.map(hookKey).filter((k) => !wanted.has(k)));
  for (const e of listHooks(s)) {
    if (!dropped.has(hookKey(e))) continue;
    const groups = s.hooks[e.event];
    const group = groups.find((g) => g.hooks?.includes(e.hook));
    group.hooks.splice(group.hooks.indexOf(e.hook), 1);
    if (!group.hooks.length) groups.splice(groups.indexOf(group), 1);
    if (!groups.length) delete s.hooks[e.event];
    notes.push(`${SETTINGS}: removed ${e.event} hook ${e.command}`);
    changed = true;
  }
  const have = new Set(listHooks(s).map(hookKey));
  const theirs = listHooks(readJson(src, SETTINGS).value);
  for (const h of want[SETTINGS].hooks) {
    if (have.has(hookKey(h))) continue;
    const hook = theirs.find((t) => hookKey(t) === hookKey(h))?.hook ?? { type: "command", command: h.command };
    const groups = ((s.hooks ??= {})[h.event] ??= []);
    const group = groups.find((g) => (g.matcher ?? "") === (h.matcher ?? ""));
    if (group) (group.hooks ??= []).push(hook);
    else groups.push({ ...(h.matcher ? { matcher: h.matcher } : {}), hooks: [hook] });
    notes.push(`${SETTINGS}: added ${h.event} hook ${h.command}`);
    changed = true;
  }
  const deny = new Set(denyOf(s));
  for (const d of want[SETTINGS].deny) {
    if (deny.has(d)) continue;
    ((s.permissions ??= {}).deny ??= []).push(d);
    notes.push(`${SETTINGS}: added deny ${d}`);
    changed = true;
  }
  if (changed) out.push({ f: SETTINGS, data: dump(s, settings.text) });

  const mcp = readJson(root, MCP);
  const m = structuredClone(mcp.value);
  const servers = serversOf(m);
  changed = false;
  for (const [name, value] of Object.entries(want[MCP].servers)) {
    if (canon(servers[name] ?? null) === canon(value)) continue;
    notes.push(`${MCP}: ${servers[name] ? "replaced" : "added"} server «${name}» with the core's value`);
    (m.mcpServers ??= servers)[name] = value;
    changed = true;
  }
  if (changed) out.push({ f: MCP, data: dump(m, mcp.text) });

  const text = readOrNull(path.join(root, IGNORE))?.toString("utf8") ?? "";
  const lines = new Set(linesOf(text));
  const add = want[IGNORE].lines.filter((l) => !lines.has(l));
  if (add.length) {
    out.push({ f: IGNORE, data: `${text}${text && !text.endsWith("\n") ? "\n" : ""}${add.join("\n")}\n` });
    notes.push(...add.map((l) => `${IGNORE}: added ${l}`));
  }
  return { out, notes };
}

// Everything that can refuse the update. Writes nothing.
function preflight(root, src) {
  checkTarget(root);
  if (statSync(src).ino === statSync(root).ino) throw new Refusal("the source is this same folder.");

  const next = readLock(src, "source: ");
  if (coreId(next) !== next.core_id) throw new Refusal("source: its core_id doesn't match its lock.");
  for (const [f, h] of Object.entries(next.files)) {
    checkPath(src, f);
    if (fileHash(src, f) !== h) throw new Refusal(`source: ${f} doesn't match its own lock (stale --write or a changed copy).`); // [m:sourcehash]
  }
  const old = readLock(root);
  if (coreId(old) !== old.core_id) throw new Refusal(`${LOCK} was edited by hand (core_id doesn't match): restore it with git.`);

  const writes = [], deletes = [], local = [];
  for (const f of [...new Set([...Object.keys(old.files), ...Object.keys(next.files)])].sort()) {
    checkPath(root, f);
    const have = fileHash(root, f);
    const was = Object.hasOwn(old.files, f) ? old.files[f] : null;
    const will = Object.hasOwn(next.files, f) ? next.files[f] : null;
    if (was !== null && have !== was && have !== will) local.push(`${f}: core file ${have === null ? "deleted" : "changed"} here`); // [m:local]
    else if (was === null && have !== null && have !== will) local.push(`${f}: the new core adds it and this project has its own file there`); // [m:collision]
    if (will === null) { if (have !== null) deletes.push(f); continue; }
    const mode = statSync(path.join(src, f)).mode & 0o111 ? 0o755 : 0o644;
    const execNow = have !== null && Boolean(statSync(path.join(root, f)).mode & 0o111);
    if (have !== will || execNow !== (mode === 0o755)) writes.push({ f, data: readFileSync(path.join(src, f)), mode, core: true });
  }
  if (local.length) throw new Refusal(`${local.join("\n  ")}\nUndo the local change (git), or move it: a different rule goes in AGENTS.md «Exceptions».`);

  for (const f of [SETTINGS, MCP, IGNORE]) checkRegular(root, f);
  const shared = planShared(root, src, old, next);
  writes.push(...shared.out);
  const lockData = readFileSync(path.join(src, LOCK));
  if (!lockData.equals(readFileSync(path.join(root, LOCK)))) writes.push({ f: LOCK, data: lockData });

  // Uncommitted work in anything touched here (or by the sync that follows) would be lost.
  const touched = [...Object.keys(old.files), ...Object.keys(next.files), LOCK, SETTINGS, MCP, IGNORE, "opencode.json", ".opencode/agents"];
  const dirty = git(root, "status", "--porcelain", "--untracked-files=all", "--", ...new Set(touched)).trimEnd();
  if (dirty) throw new Refusal(`uncommitted changes in files the update writes (commit or discard them first):\n${dirty}`); // [m:dirty]
  const tracked = new Set(git(root, "ls-files", "-z", "--", ...new Set(touched)).split("\0"));
  for (const f of [...writes.map((w) => w.f), ...deletes]) {
    if (tracked.has(f)) continue;
    if (statOrNull(path.join(root, f))) throw new Refusal(`${f}: git doesn't track it, so the update couldn't be undone. Commit it first.`);
    if (spawnSync("git", ["-C", root, "check-ignore", "-q", "--", f]).status === 0) throw new Refusal(`${f}: .gitignore would keep it out of the commit.`);
  }
  return { old, next, writes, deletes, notes: shared.notes, tracked };
}

function apply(root, src) {
  const plan = preflight(root, src);
  const { old, next, writes, deletes, tracked } = plan;
  const done = [];
  let tmp = null;
  const put = ({ f, data, mode }) => {
    const dest = path.join(root, f);
    mkdirSync(path.dirname(dest), { recursive: true });
    tmp = `${dest}.sdd-tmp-${process.pid}`;
    writeFileSync(tmp, data, { flag: "wx" });
    chmodSync(tmp, mode ?? (statOrNull(dest)?.mode ?? 0o644) & 0o777);
    done.push(f);
    renameSync(tmp, dest); // atomic: never half a file
    tmp = null;
  };
  try {
    writes.filter((w) => w.f !== LOCK).forEach(put);
    for (const f of deletes) {
      done.push(f);
      rmSync(path.join(root, f));
      for (let d = path.posix.dirname(f); d !== "."; d = path.posix.dirname(d)) {
        try { rmdirSync(path.join(root, d)); } catch { break; } // not empty
      }
    }
    writes.filter((w) => w.f === LOCK).forEach(put); // last: it says the update is whole
  } catch (e) {
    if (tmp) rmSync(tmp, { force: true });
    const restore = done.filter((f) => tracked.has(f));
    const created = done.filter((f) => !tracked.has(f) && statOrNull(path.join(root, f)));
    throw new Refusal([
      `the update FAILED HALFWAY (${e.message}). Nothing of yours is lost: every file it touched was committed. To go back:`,
      ...(restore.length ? [`  git -C "${root}" checkout -- ${restore.join(" ")}`] : []),
      ...(created.length ? [`  rm ${created.map((f) => `"${path.join(root, f)}"`).join(" ")}`] : []),
    ].join("\n"));
  }

  const core = writes.filter((w) => w.core).map((w) => w.f);
  const added = core.filter((f) => !Object.hasOwn(old.files, f));
  const updated = core.filter((f) => Object.hasOwn(old.files, f));
  console.log(`core ${old.core_id} → ${next.core_id}${writes.length || deletes.length ? "" : " (already up to date, nothing written)"}`);
  for (const [title, list] of [["updated", updated], ["added", added], ["removed", deletes], ["shared entries", plan.notes]]) {
    if (list.length) console.log(`${title} (${list.length}):\n${list.map((x) => `  ${x}`).join("\n")}`);
  }
  const agents = (readOrNull(path.join(root, "AGENTS.md"))?.toString("utf8") ?? "").split("\n").map((l) => l.trimEnd());
  if (old.agents_line !== next.agents_line || !agents.includes(next.agents_line)) {
    console.log(`⚠ AGENTS.md is yours, so put this line in it (replacing the old one):\n${next.agents_line}`);
  }
  return 0;
}

// ── CLI ──────────────────────────────────────────────────────────────────────
function main(argv) {
  const usage = "usage: node scripts/sdd-core.mjs --check | --write | --id | --apply <sourceDir> [--root DIR]";
  let root = path.join(HERE, ".."), cmd = null, src = null;
  for (let i = 0; i < argv.length; i++) {
    if (argv[i] === "--root" && argv[i + 1]) root = argv[++i];
    else if (!cmd && ["--check", "--write", "--id"].includes(argv[i])) cmd = argv[i];
    else if (!cmd && argv[i] === "--apply" && argv[i + 1]) { cmd = argv[i]; src = path.resolve(argv[++i]); }
    else throw new Refusal(usage, 2);
  }
  root = path.resolve(root);
  if (cmd === "--check") return check(root);
  if (cmd === "--write") return write(root);
  if (cmd === "--id") { console.log(readLock(root).core_id); return 0; }
  if (cmd === "--apply") return apply(root, src);
  throw new Refusal(usage, 2);
}

try {
  process.exitCode = main(process.argv.slice(2));
} catch (e) {
  console.error(`✗ ${e instanceof Refusal ? e.message : e.stack}`);
  process.exitCode = e instanceof Refusal ? e.code : 2;
}
