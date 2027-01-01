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
//       --discard-core-changes   with --apply: committed local changes to core files are
//                                replaced too, and listed (their commit keeps them)
//   --root <dir>   the project to act on (default: this script's repo)
//
// WHY --apply does everything it can fail on BEFORE the first write: an update that stops
// halfway, or that overwrites something a person changed, is worse than no update. It never
// writes a project file, and every file it changes is tracked and clean, so git restores it.
import { execFileSync, spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import {
  chmodSync, lstatSync, mkdirSync, readFileSync, realpathSync, renameSync, rmSync, rmdirSync, statSync, writeFileSync,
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
const LOCAL_SETTINGS = ".claude/settings.local.json"; // the user's own; Claude Code merges it over SETTINGS
const MCP = ".mcp.json";
const IGNORE = ".gitignore";
// Measured (Claude Code 2.1.358): with any of these holding text, AGENTS.md is no longer read
// unless one of them imports it.
const CLAUDE_MDS = ["CLAUDE.md", ".claude/CLAUDE.md", "CLAUDE.local.md"];
// Measured the same way: a settings `env` entry of this list with an «on» value (these words, any
// case, spaces around) leaves the rules and AGENTS.md out. Anything else, "0" or "2", is off.
const RULES_OFF_ENV = ["CLAUDE_CODE_DISABLE_CLAUDE_MDS"];
const ENV_ON = /^\s*(1|true|yes|on)\s*$/i;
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

// `source` too: sdd-update.sh downloads from it and runs what it gets.
const coreId = (lock) => sha(
  `${lock.source}\n` + Object.keys(lock.files).sort().map((f) => `${f} ${lock.files[f]}\n`).join("") + canon(lock.shared) + lock.agents_line,
).slice(0, 12);

function readLock(root, who = "") {
  const buf = readOrNull(path.join(root, LOCK));
  if (buf === null) throw new Refusal(`${who}${LOCK}: missing (this project isn't on the locked core)`, 2);
  return parseLock(buf.toString("utf8"), who);
}
function parseLock(text, who = "") {
  const bad = (why) => new Refusal(`${who}${LOCK}: ${why}`, 2);
  let lock;
  try { lock = JSON.parse(text); } catch (e) { throw bad(`not valid JSON (${e.message})`); }
  const s = lock?.shared;
  if (!(isObject(lock) && isObject(lock.files) && Object.values(lock.files).every((h) => typeof h === "string")
    && typeof lock.core_id === "string" && typeof lock.agents_line === "string" && typeof lock.source === "string"
    && Array.isArray(s?.[SETTINGS]?.deny) && Array.isArray(s[SETTINGS].hooks)
    && s[SETTINGS].hooks.every((h) => typeof h?.event === "string" && isObject(h.group) && typeof h.hook?.command === "string")
    && isObject(s[MCP]?.servers) && Array.isArray(s[IGNORE]?.lines))) throw bad("not a core lock");
  return lock;
}

// ── Shared entries: what the core needs inside the project's own files ────────
// A hook entry = its event, its group's fields (`matcher`…) and the hook with ALL its fields:
// `async`, a short `timeout` or an `if` switch the guard off with the command untouched.
// `hookId` says which entry it is; `canon` of the entry, whether it's the same.
const hookId = (e) => canon([e.event, e.hook.command]);
const groupOf = ({ hooks, ...rest }) => { if (!rest.matcher) delete rest.matcher; return rest; };
function listHooks(settings) {
  const out = [];
  const hooks = settings.hooks ?? {};
  if (!isObject(hooks)) throw new Refusal(`${SETTINGS}: «hooks» is not an object`);
  for (const [event, groups] of Object.entries(hooks)) {
    if (!Array.isArray(groups)) throw new Refusal(`${SETTINGS}: «hooks.${event}» is not a list`);
    for (const g of groups) for (const h of Array.isArray(g?.hooks) ? g.hooks : []) {
      if (typeof h?.command === "string") out.push({ event, group: groupOf(g), hook: h });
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
    [SETTINGS]: { deny: denyOf(settings), hooks: listHooks(settings) },
    [MCP]: { servers: serversOf(readJson(root, MCP).value) },
    [IGNORE]: { lines: [...new Set(linesOf(readOrNull(path.join(root, IGNORE))?.toString("utf8") ?? ""))] },
  };
}

// ── What would switch the rules off with every core file and entry in place ───
const END = "(?![\\s\\S])";
const COMMENT = new RegExp(`<!--[\\s\\S]*?(?:-->|${END})`, "g");
// A closed fence, also inside a list item or a quote (a one-line ```x``` is not one: a backtick
// fence's first line holds no more backticks), or inline code. A fence with no closer stays:
// when in doubt, no false failure.
const CODE = /^[ \t]*(?:(?:>|[-*+]|\d{1,9}[.)])[ \t]*)*(`{3,}(?=[^`\n]*$)|~{3,})[^\n]*\n[\s\S]*?^[ \t>]*\1[`~]*[ \t]*$|`[^`\n]*`/gm;
// A Markdown text without its code and HTML comments: there, an `@import` doesn't count.
const prose = (text) => text.replace(CODE, "").replace(COMMENT, "");
const readText = (root, f) => readOrNull(path.join(root, f))?.toString("utf8") ?? "";
// The rules line only has to be outside HTML comments: code around it changes nothing, and
// telling fences apart can only fail a good file. A `<!--` in inline code opens no comment.
const hasAgentsLine = (root, line) => readText(root, "AGENTS.md")
  .replace(new RegExp(`(\`[^\`\\n]*\`)|${COMMENT.source}`, "g"), (_, code) => code ?? "")
  .split("\n").some((l) => l.trimEnd() === line);

// The CLAUDE.md files that hide AGENTS.md from Claude Code; [] if one of them imports it.
// Only a direct import on its own or between spaces is recognized (the remedy says that one).
function hidingClaudeMd(root) {
  const real = (f) => { try { return realpathSync(path.join(root, f)); } catch { return null; } };
  const found = CLAUDE_MDS.filter((f) => readText(root, f).replace(COMMENT, "").trim());
  const imports = (f) => [...prose(readText(root, f)).matchAll(/(?:^|\s)@(\S+)/g)]
    .some((m) => path.posix.join(path.posix.dirname(f), m[1].replace(/[.,;:!?]+$/, "")) === "AGENTS.md");
  return found.some((f) => real(f) === real("AGENTS.md") || imports(f)) ? [] : found;
}

const globPart = (p, name) => {
  const re = p.replace(/\[[^\]]+\]|[*?]|[^\w]/g, (c) => (c === "*" ? ".*" : c === "?" ? "." : c.length > 1 ? c : `\\${c}`));
  return new RegExp(`^${re}$`, "i").test(name);
};
const globParts = (p, t) => (!p.length ? !t.length
  : p[0] === "**" ? globParts(p.slice(1), t) || (t.length > 0 && globParts(p, t.slice(1)))
    : t.length > 0 && globPart(p[0], t[0]) && globParts(p.slice(1), t.slice(1)));
// Could this `claudeMdExcludes` pattern drop `f`? Claude Code matches it against the absolute
// path, which changes with each machine, so when in doubt it does: a pattern that starts with
// `**/` is tried on this folder and on a feature folder; any other one, on any parent folder;
// syntax not read here (negation, extglob, escapes) counts as a match.
function mayExclude(root, pattern, f) {
  if (typeof pattern !== "string" || /[!\\]|[@+*?]\(|\.\./.test(pattern)) return true;
  let all = [pattern];
  const inner = /\{([^{}]*)\}/; // the innermost braces first: all the items have the same ones left
  while (inner.test(all[0])) {
    all = all.flatMap((p) => {
      const m = p.match(inner);
      return m[1].split(",").map((x) => p.slice(0, m.index) + x + p.slice(m.index + m[0].length));
    });
    if (all.length > 500) return true;
  }
  const target = f.split("/"), split = (p) => p.split(/[\\/]/).filter(Boolean);
  const homes = [root, realpathSync(root), "/-/.worktrees/-"].map(split);
  try {
    return all.map(split).some((p) => (p[0] === "**"
      ? homes.some((h) => globParts(p, [...h, ...target]))
      : p.some((_, k) => globParts(p.slice(k), target))));
  } catch { return true; } // a `[…]` that isn't a valid class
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
    const hooks = listHooks(settings);
    const core = new Set(shared[SETTINGS].hooks.map(canon));
    for (const d of shared[SETTINGS].deny) if (!deny.has(d)) bad.push(`${SETTINGS}: deny entry «${d}» removed`); // [m:deny]
    for (const h of shared[SETTINGS].hooks) {
      // An altered copy next to the good one counts too: Claude Code runs a repeated command once.
      const same = hooks.filter((x) => hookId(x) === hookId(h)).map(canon);
      if (!same.includes(canon(h)) || same.some((x) => !core.has(x))) bad.push(`${SETTINGS}: ${h.event} hook ${same.length ? "altered (all its fields are the core's)" : "removed"}: ${h.hook.command}`); // [m:hook]
    }
  });
  for (const f of [SETTINGS, LOCAL_SETTINGS]) attempt(() => {
    const s = readJson(root, f).value;
    if (s.disableAllHooks) bad.push(`${f}: «disableAllHooks» switches off the guard, the reminder and the closeout. Remove it.`); // [m:nohooks]
    for (const v of RULES_OFF_ENV) if (ENV_ON.test(String(s.env?.[v] ?? ""))) bad.push(`${f}: «env.${v}» makes Claude Code load neither the rules nor AGENTS.md. Remove it.`); // [m:envoff]
    const kept = [...Object.keys(lock.files).filter((x) => x.startsWith(".claude/rules/")), "AGENTS.md"];
    for (const p of [s.claudeMdExcludes ?? []].flat()) {
      const hit = kept.find((x) => mayExclude(root, p, x));
      if (hit) bad.push(`${f}: claudeMdExcludes «${p}» can keep Claude Code from loading ${hit}. Name only the files to exclude, starting with **/ (e.g. **/other-app/CLAUDE.md).`); // [m:excludes]
    }
  });
  attempt(() => {
    const servers = serversOf(readJson(root, MCP).value);
    for (const [name, value] of Object.entries(shared[MCP].servers)) {
      if (canon(servers[name] ?? null) !== canon(value)) bad.push(`${MCP}: server «${name}» removed or changed`); // [m:server]
    }
  });
  const lines = linesOf(readText(root, IGNORE));
  const bare = (l) => l.replace(/^(\*\*)?\//, "").replace(/\/$/, "");
  for (const l of shared[IGNORE].lines) {
    const undone = lines.slice(lines.lastIndexOf(l) + 1).find((x) => x.startsWith("!") && bare(x.slice(1)) === bare(l));
    if (!lines.includes(l)) bad.push(`${IGNORE}: line «${l}» removed`); // [m:ignore]
    else if (undone) bad.push(`${IGNORE}: «${undone}» undoes the core's line «${l}». Remove it.`); // [m:negated]
  }
  if (!hasAgentsLine(root, lock.agents_line)) bad.push(`AGENTS.md: the line pointing to the rules is gone (inside a comment it doesn't count). Put back:\n    ${lock.agents_line}`); // [m:agents]
  for (const f of hidingClaudeMd(root)) bad.push(`${f}: with it, Claude Code doesn't read AGENTS.md. Add the line «@${path.posix.relative(path.posix.dirname(f), "AGENTS.md")}» to it, or move its content to AGENTS.md and delete it.`); // [m:claudemd]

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
    const lines = [...new Set(bad)]; // a file read for two checks can fail twice with the same error
    console.error(lines.map((b) => `✗ ${b}`).join("\n"));
    console.error(`\n${lines.length} problem(s). The core is changed in ${lock.source} and brought with scripts/sdd-update.sh.`);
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
function planShared(root, old, next) {
  const out = [], notes = [];
  const want = next.shared;

  const settings = readJson(root, SETTINGS);
  const s = structuredClone(settings.value);
  let changed = false;
  // Out: every entry of a core hook (the old core's or the new one's) that isn't exactly the
  // new core's. An altered one is replaced; one the new core dropped, left behind, would point
  // to a deleted script: python exits 2 and every tool gets blocked.
  const wanted = new Map(want[SETTINGS].hooks.map((h) => [canon(h), h]));
  const wantedIds = new Set(want[SETTINGS].hooks.map(hookId));
  const coreIds = new Set([...old.shared[SETTINGS].hooks, ...want[SETTINGS].hooks].map(hookId));
  for (const e of listHooks(s)) {
    if (!coreIds.has(hookId(e)) || wanted.has(canon(e))) continue;
    const groups = s.hooks[e.event];
    const group = groups.find((g) => g?.hooks?.includes(e.hook));
    group.hooks.splice(group.hooks.indexOf(e.hook), 1);
    if (!group.hooks.length) groups.splice(groups.indexOf(group), 1);
    if (!groups.length) delete s.hooks[e.event];
    notes.push(`${SETTINGS}: ${wantedIds.has(hookId(e)) ? "replaced an altered" : "removed"} ${e.event} hook ${e.hook.command}`);
    changed = true;
  }
  const have = new Set(listHooks(s).map(canon));
  for (const [key, h] of wanted) {
    if (have.has(key)) continue;
    const groups = ((s.hooks ??= {})[h.event] ??= []);
    const group = groups.find((g) => Array.isArray(g?.hooks) && canon(groupOf(g)) === canon(h.group));
    if (group) group.hooks.push(structuredClone(h.hook));
    else groups.push({ ...h.group, hooks: [structuredClone(h.hook)] });
    notes.push(`${SETTINGS}: added ${h.event} hook ${h.hook.command}`);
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

const WAY_BACK = "To take the source's version (git keeps yours): scripts/sdd-update.sh --discard-core-changes";
// The project's lock. With `discard`, one edited or deleted by hand is replaced like any other
// core file; what the core owns here comes then from the last good one in git, never from the
// broken one: a file missing in it would pass for the project's.
function ownLock(root, discard) {
  let why;
  try {
    const lock = readLock(root);
    if (coreId(lock) === lock.core_id) return { old: lock, edited: false };
    why = new Refusal(`${LOCK} was edited by hand (core_id doesn't match).\n${WAY_BACK}`);
  } catch (e) {
    if (!(e instanceof Refusal)) throw e;
    why = e;
  }
  for (const rev of discard ? git(root, "log", "--format=%H", "--", LOCK).split("\n").filter(Boolean) : []) {
    try {
      const lock = parseLock(git(root, "show", `${rev}:${LOCK}`));
      if (coreId(lock) === lock.core_id) return { old: lock, edited: true };
    } catch { /* deleted or broken in that commit: an older one */ }
  }
  throw why;
}

// Everything that can refuse the update. Writes nothing.
function preflight(root, src, discard) {
  checkTarget(root);
  if (statSync(src).ino === statSync(root).ino) throw new Refusal("the source is this same folder.");

  const next = readLock(src, "source: ");
  if (coreId(next) !== next.core_id) throw new Refusal("source: its core_id doesn't match its lock.");
  for (const [f, h] of Object.entries(next.files)) {
    checkPath(src, f);
    if (fileHash(src, f) !== h) throw new Refusal(`source: ${f} doesn't match its own lock (stale --write or a changed copy).`); // [m:sourcehash]
  }
  const { old, edited } = ownLock(root, discard);

  const writes = [], deletes = [], local = [], collisions = [];
  if (edited) local.push(`${LOCK}: edited or deleted by hand here`);
  for (const f of [...new Set([...Object.keys(old.files), ...Object.keys(next.files)])].sort()) {
    checkPath(root, f);
    const have = fileHash(root, f);
    const was = Object.hasOwn(old.files, f) ? old.files[f] : null;
    const will = Object.hasOwn(next.files, f) ? next.files[f] : null;
    if (was !== null && have !== was && have !== will) local.push(`${f}: core file ${have === null ? "deleted" : "changed"} here`); // [m:local]
    else if (was === null && have !== null && have !== will) collisions.push(`${f}: the new core adds it and this project has its own file there`); // [m:collision]
    if (will === null) { if (have !== null) deletes.push(f); continue; }
    const mode = statSync(path.join(src, f)).mode & 0o111 ? 0o755 : 0o644;
    const execNow = have !== null && Boolean(statSync(path.join(root, f)).mode & 0o111);
    if (have !== will || execNow !== (mode === 0o755)) writes.push({ f, data: readFileSync(path.join(src, f)), mode, core: true });
  }
  if (collisions.length) throw new Refusal(`${collisions.join("\n  ")}\nMove or rename the project's file first.`);
  if (local.length && !discard) throw new Refusal(`${local.join("\n  ")}\nA different rule for this project goes in AGENTS.md «Exceptions»; a change for every project, in ${next.source}.\n${WAY_BACK}`); // [m:refuselocal]

  for (const f of [SETTINGS, MCP, IGNORE, LOCK]) checkRegular(root, f);
  const shared = planShared(root, old, next);
  writes.push(...shared.out);
  const lockData = readFileSync(path.join(src, LOCK));
  if (!readOrNull(path.join(root, LOCK))?.equals(lockData)) writes.push({ f: LOCK, data: lockData });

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
  return { old, next, writes, deletes, notes: shared.notes, discarded: local, tracked };
}

function apply(root, src, discard) {
  const plan = preflight(root, src, discard);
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
  if (plan.discarded.length) {
    console.log(`local core changes discarded (${plan.discarded.length}):\n${plan.discarded.map((x) => `  ${x}`).join("\n")}`);
    console.log(`  still in git: git show ${git(root, "rev-parse", "--short", "HEAD").trim()}:<file>`);
  }
  if (old.agents_line !== next.agents_line || !hasAgentsLine(root, next.agents_line)) {
    console.log(`⚠ AGENTS.md is yours, so put this line in it (replacing the old one):\n${next.agents_line}`);
  }
  return 0;
}

// ── CLI ──────────────────────────────────────────────────────────────────────
function main(argv) {
  const usage = "usage: node scripts/sdd-core.mjs --check | --write | --id | --apply <sourceDir> [--discard-core-changes] [--root DIR]";
  let root = path.join(HERE, ".."), cmd = null, src = null, discard = false;
  for (let i = 0; i < argv.length; i++) {
    if (argv[i] === "--root" && argv[i + 1]) root = argv[++i];
    else if (!cmd && ["--check", "--write", "--id"].includes(argv[i])) cmd = argv[i];
    else if (!cmd && argv[i] === "--apply" && argv[i + 1]) { cmd = argv[i]; src = path.resolve(argv[++i]); }
    else if (cmd === "--apply" && argv[i] === "--discard-core-changes") discard = true;
    else throw new Refusal(usage, 2);
  }
  root = path.resolve(root);
  if (cmd === "--check") return check(root);
  if (cmd === "--write") return write(root);
  if (cmd === "--id") { console.log(readLock(root).core_id); return 0; }
  if (cmd === "--apply") return apply(root, src, discard);
  throw new Refusal(usage, 2);
}

try {
  process.exitCode = main(process.argv.slice(2));
} catch (e) {
  console.error(`✗ ${e instanceof Refusal ? e.message : e.stack}`);
  process.exitCode = e instanceof Refusal ? e.code : 2;
}
