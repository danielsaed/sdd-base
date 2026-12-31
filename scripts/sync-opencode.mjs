#!/usr/bin/env node
// Generates OpenCode's config from Claude Code's, so both tools run the SAME workflow and
// every fact keeps ONE home (.claude/rules/workflow.md, «One fact, ONE home»):
//
//   source (edit this)                 generated (never by hand)
//   .claude/agents/<name>.md       →   .opencode/agents/<name>.md (+ model variants, below)
//   .claude/settings.json  deny    →   opencode.json  "permission" (a project's rule that
//                                      OpenCode can't express: a warning, exit 0)
//   .mcp.json              servers →   opencode.json  "mcp"
//   .claude/rules/*.md             →   opencode.json  "instructions" (Claude Code loads them
//                                      by itself; OpenCode only what is listed there)
//
// Shared as they are, nothing to generate: AGENTS.md and .claude/skills/ (OpenCode reads
// both natively) and .claude/hooks/ + .claude/permissions.json (.opencode/plugins/sdd.js
// runs them). Other keys of opencode.json are kept: add your OpenCode-only settings there.
//
// Agents: `tools:` becomes `permission:` (a tool the Claude agent lacks is denied; MCP tools
// are an allowlist per server), `model:` an alias mapped by `opencode.models` of
// sdd.config.json (`opencode models` lists yours). OpenCode's task tool takes no model per
// call, so `opencode.variants` generates `<agent>-<alias>` (e.g. implementer-haiku): the
// plugin gives them their base agent's role in the guard.
//
// Usage: node scripts/sync-opencode.mjs           (writes)
//        node scripts/sync-opencode.mjs --check   (CI: exit 1 if something is stale)
import { execFileSync, spawnSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
let settings;
try {
  settings = JSON.parse(execFileSync("python3", [path.join(ROOT, ".claude/hooks/sdd_config.py"), "--root", ROOT, "json"],
    { encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] }));
} catch (e) {
  console.error(`✗ can't read the settings: ${String(e.stderr || e.message).trim()}`);
  process.exit(2);
}
// MODELS: Claude alias → OpenCode `provider/model`; an alias missing → no `model:` (the agent
// inherits the session's model). VARIANTS: extra copies of an agent on another model (SKILL
// «Model per role»).
const { models: MODELS, variants: VARIANTS } = settings.opencode;
const rel = (...p) => path.join(ROOT, ...p);
const read = (p) => (existsSync(rel(p)) ? readFileSync(rel(p), "utf8") : null);
const json = (p) => (read(p) ? JSON.parse(read(p)) : {});
const check = process.argv.includes("--check");

// OpenCode permission key of each Claude tool (several Claude tools share one key).
const KEYS = {
  Read: ["read"], Grep: ["grep"], Glob: ["glob", "list"], Edit: ["edit"], Write: ["edit"],
  MultiEdit: ["edit"], NotebookEdit: ["edit"], Bash: ["bash"], WebFetch: ["webfetch"],
  WebSearch: ["websearch"], Agent: ["task"], Task: ["task"], TodoWrite: ["todowrite"],
  Skill: ["skill"], AskUserQuestion: ["question"], LSP: ["lsp"],
};
const ALL_KEYS = [...new Set(Object.values(KEYS).flat())];
const mcpKey = (server, tool) => `${server}_${tool}`.replace(/[^\w*-]/g, "_"); // OpenCode's name for an MCP tool

function frontmatter(text, file) {
  const m = text.match(/^---\n([\s\S]*?)\n---\n?([\s\S]*)$/);
  if (!m) throw new Error(`${file}: no frontmatter`);
  const meta = {};
  for (const line of m[1].split("\n")) {
    const kv = line.match(/^([A-Za-z_-]+):\s*(.*)$/);
    if (kv) meta[kv[1]] = kv[2].trim();
  }
  return { meta, body: m[2] };
}

const servers = Object.keys(json(".mcp.json").mcpServers ?? {});

// One `deny` rule of settings.json → [[OpenCode permission key, pattern | null = the whole
// tool]], or a string: why OpenCode can't express it.
function translate(rule) {
  const [, tool, arg] = (typeof rule === "string" && rule.match(/^([\w*-]+)(?:\(([\s\S]*)\))?$/)) || [];
  if (!tool) return "not a rule this script can read";
  if (tool.startsWith("mcp__") && arg === undefined) {
    const name = tool.slice(5);
    if (/^\*(__\*)?$/.test(name)) return servers.map((s) => [mcpKey(s, "*"), null]); // every server
    const server = servers.find((s) => name === s || name.startsWith(`${s}__`)) ?? name.split("__")[0];
    return [[mcpKey(server, name.slice(server.length + 2) || "*"), null]];
  }
  if (arg === undefined) {
    // `edit` is one permission for every way of writing a file: denying it for one of them
    // would forbid them all.
    if (["Write", "MultiEdit", "NotebookEdit"].includes(tool)) return "OpenCode has one permission for all the editing tools (deny Edit for that)";
    return Object.hasOwn(KEYS, tool) ? KEYS[tool].map((k) => [k, null]) : "OpenCode has no such tool";
  }
  // `make deploy:*` = that command alone or with arguments: OpenCode writes it `make deploy *`.
  if (tool === "Bash") return [["bash", arg.replace(/:\*$/, " *")]];
  if (!["Read", "Edit", "Write"].includes(tool)) return "its pattern has no equivalent in OpenCode";
  if (/^(~|\/\/)/.test(arg)) return "a path outside the project"; // OpenCode's are relative to it
  const key = tool === "Read" ? "read" : "edit";
  // From the root: `./x`, `/x`, `./**/x`. A bare name is that name at any depth.
  if (!arg.includes("/")) return [[key, arg], [key, `*/${arg}`]];
  return [[key, arg.replace(/^\.?\//, "").replace(/^\*\*\//, "*/")]];
}

// settings.json `deny` → OpenCode `permission` (its last matching rule wins: allow first).
// WHY a rule without translation only warns in a project: the project can't edit this file,
// and Claude Code still applies the rule. In sdd-base it fails: the core ships none.
const permission = {};
const untranslated = [];
for (const rule of json(".claude/settings.json").permissions?.deny ?? []) {
  const found = translate(rule);
  if (typeof found === "string") { untranslated.push(`«${typeof rule === "string" ? rule : JSON.stringify(rule)}» (${found})`); continue; }
  for (const [key, pat] of found) {
    if (pat === null) permission[key] = "deny";
    else if (permission[key] !== "deny") {
      permission[key] ??= { "*": "allow" };
      permission[key][pat] = "deny";
    }
  }
}
const deniedTool = (name) => Object.entries(permission).some(([k, v]) => v === "deny"
  && (k === name || (k.endsWith("*") && name.startsWith(k.slice(0, -1)))));
if (untranslated.length) {
  const base = spawnSync("python3", [path.join(ROOT, ".claude/hooks/sdd_config.py"), "--root", ROOT, "is-base"]).status === 0;
  for (const u of untranslated) console.error(`${base ? "✗" : "⚠"} .claude/settings.json deny ${u}: this rule applies only in Claude Code, not in OpenCode.`);
  if (base) { console.error("The core ships only rules that work in both tools: translate it in scripts/sync-opencode.mjs or drop it."); process.exit(1); }
}

function agentFile(name, meta, body, alias) {
  const tools = (meta.tools ?? "").split(",").map((t) => t.trim()).filter(Boolean);
  const perm = {};
  if (tools.length) { // no `tools:` in Claude = every tool, so nothing to deny
    const allowed = new Set(tools.flatMap((t) => KEYS[t] ?? []));
    for (const k of ALL_KEYS) if (!allowed.has(k)) perm[k] = "deny";
    for (const s of servers) {
      perm[`${s}_*`] = "deny"; // last match wins: the agent's own tools are allowed below
      for (const t of tools) {
        const mt = t.match(/^mcp__([^_]+(?:_[^_]+)*)__(.+)$/);
        // An agent's rules go after the project's, so its `allow` would undo a denied tool.
        if (mt && mt[1] === s) perm[`${s}_${mt[2]}`] = deniedTool(mcpKey(s, mt[2])) ? "deny" : "allow";
      }
    }
  }
  const model = MODELS[alias ?? meta.model];
  const src = `.claude/agents/${name}.md`;
  const lines = [
    "---",
    `# GENERATED by scripts/sync-opencode.mjs from ${src}${alias ? ` (on ${alias})` : ""}: edit that one, then run the script.`,
    `description: ${JSON.stringify((alias ? `[${alias}] ` : "") + (meta.description ?? ""))}`,
    "mode: subagent",
    ...(model ? [`model: ${model}`] : []),
    ...(Object.keys(perm).length ? ["permission:", ...Object.entries(perm).map(([k, v]) => `  ${JSON.stringify(k)}: ${v}`)] : []),
    "---",
  ];
  return `${lines.join("\n")}\n${body}`;
}

const want = new Map(); // path → content
for (const f of readdirSync(rel(".claude/agents")).filter((f) => f.endsWith(".md")).sort()) {
  const name = f.replace(/\.md$/, "");
  const { meta, body } = frontmatter(read(`.claude/agents/${f}`), f);
  want.set(`.opencode/agents/${name}.md`, agentFile(name, meta, body));
  for (const alias of VARIANTS[name] ?? []) want.set(`.opencode/agents/${name}-${alias}.md`, agentFile(name, meta, body, alias));
}

function mcp() {
  const out = {};
  for (const [name, s] of Object.entries(json(".mcp.json").mcpServers ?? {})) {
    out[name] = s.url
      ? { type: "remote", url: s.url, ...(s.headers ? { headers: s.headers } : {}), enabled: true }
      : { type: "local", command: [s.command, ...(s.args ?? [])], ...(s.env ? { environment: s.env } : {}), enabled: true };
  }
  return out;
}

const cfg = json("opencode.json");
const instructions = [...new Set([".claude/rules/*.md", ...(cfg.instructions ?? [])])];
const merged = { $schema: "https://opencode.ai/config.json", ...cfg, instructions, permission, mcp: mcp() };
want.set("opencode.json", `${JSON.stringify(merged, null, 2)}\n`);

let stale = 0;
for (const [p, content] of want) {
  if (read(p) === content) continue;
  stale++;
  if (check) console.error(`✗ ${p} is stale`);
  else { mkdirSync(path.dirname(rel(p)), { recursive: true }); writeFileSync(rel(p), content); console.log(`· wrote ${p}`); }
}
const dir = ".opencode/agents";
for (const f of existsSync(rel(dir)) ? readdirSync(rel(dir)) : []) {
  if (want.has(`${dir}/${f}`)) continue;
  stale++;
  if (check) console.error(`✗ ${dir}/${f} has no source in .claude/agents/`);
  else { rmSync(rel(dir, f)); console.log(`· removed ${dir}/${f}`); }
}
if (check && stale) {
  console.error(`\n${stale} stale: run  node scripts/sync-opencode.mjs  (sources: .claude/agents, .claude/settings.json, .mcp.json)`);
  process.exit(1);
}
console.log(stale ? `\n${stale} file(s) updated.` : "OpenCode config in sync with Claude Code's.");
