#!/usr/bin/env node
// End-to-end check that the workflow's rules reach the REAL Claude Code (no API key, no
// network to a model): `claude -p` talks to a local fake model (Anthropic-compatible,
// scripted) in a throwaway copy of this repo, and every request it receives is recorded.
//
// WHY. The rules live in .claude/rules/workflow.md and only Claude Code's own loading puts
// them in front of the model: nothing else here would fail if an upgrade stopped doing it.
// AGENTS.md is emptied in the copy, so it can't be what carried them. Run it after upgrading
// Claude Code or moving the rules. Not in CI: it needs `claude`. OpenCode: opencode_e2e.mjs.
//
// What is asserted: a unique line added to the copy's rules file (no other text can make it
// pass) is in every request of the main session and of a `reader` subagent.
//
// Usage: node scripts/verify/claude_e2e.mjs [-v]   (CLAUDE_BIN=… to pick the binary)
// Exit 0 all good · 1 something fails · 2 can't be set up (no claude, timeout).
import { execFileSync, spawn, spawnSync } from "node:child_process";
import { appendFileSync, cpSync, existsSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..");
const BIN = process.env.CLAUDE_BIN || "claude";
const RULES = ".claude/rules/workflow.md";
const verbose = process.argv.includes("-v");
const setupFail = (m) => { console.error(`✗ can't set up: ${m}`); process.exit(2); };
if (spawnSync(BIN, ["--version"], { encoding: "utf8" }).status !== 0) setupFail(`no «${BIN}» on the PATH (npm i -g @anthropic-ai/claude-code, or CLAUDE_BIN=…)`);

// ── Throwaway repo: this working tree, committed on main, AGENTS.md empty ──
// Under ~/.cache, never a temp folder: in /tmp/claude-* Claude Code loads no rules at all.
const cache = path.join(os.homedir(), ".cache");
mkdirSync(cache, { recursive: true });
const BASE = mkdtempSync(path.join(cache, "sdd-claude-e2e-"));
const T = path.join(BASE, "repo"), HOME = path.join(BASE, "home"); // HOME: none of the user's settings or memory
if (verbose) console.log(`· throwaway repo: ${T}`);
process.on("exit", () => { if (!process.env.KEEP) rmSync(BASE, { recursive: true, force: true }); });
for (const s of ["SIGINT", "SIGTERM"]) process.on(s, () => process.exit(2));
mkdirSync(HOME, { recursive: true });
const files = execFileSync("git", ["ls-files", "-z", "--cached", "--others", "--exclude-standard"], { cwd: ROOT, encoding: "utf8" })
  .split("\0").filter(Boolean);
for (const f of files) {
  try { mkdirSync(path.dirname(path.join(T, f)), { recursive: true }); cpSync(path.join(ROOT, f), path.join(T, f)); } catch { /* deleted in the tree */ }
}
writeFileSync(path.join(T, "AGENTS.md"), "");
const MARK = `E2E-RULES-MARK-${process.pid}-${Date.now()}`;
if (existsSync(path.join(T, RULES))) appendFileSync(path.join(T, RULES), `\n${MARK}\n`); // never create it: missing must fail
const gitEnv = { ...process.env, GIT_AUTHOR_NAME: "e2e", GIT_AUTHOR_EMAIL: "e2e@example.com", GIT_COMMITTER_NAME: "e2e", GIT_COMMITTER_EMAIL: "e2e@example.com" };
const g = (...a) => execFileSync("git", a, { cwd: T, env: gitEnv, stdio: "pipe" });
g("init", "-q"); g("symbolic-ref", "HEAD", "refs/heads/main"); g("add", "-A"); g("commit", "-qm", "base");

// ── Fake model: the first main request asks for a `reader` subagent, everything else gets text ──
const log = [];
let asked = false, n = 0;
function decide(body) {
  const tools = (body.tools ?? []).map((t) => t.name);
  const spawner = tools.find((t) => t === "Agent" || t === "Task");
  const who = JSON.stringify(body.system ?? "").includes("You are the **reader**") ? "reader" : spawner ? "main" : "aux";
  log.push({ who, tools: tools.length, mark: JSON.stringify(body).includes(MARK) });
  if (who === "main" && !asked) {
    asked = true;
    return { type: "tool_use", id: "toolu_e2e", name: spawner, input: { description: "e2e reader", prompt: "probe", subagent_type: "reader", run_in_background: false } };
  }
  return { type: "text", text: `${who} done (e2e)` };
}
function sse(res, block, model) {
  const send = (type, data) => res.write(`event: ${type}\ndata: ${JSON.stringify({ type, ...data })}\n\n`);
  const tool = block.type === "tool_use", usage = { input_tokens: 1, output_tokens: 1 };
  res.writeHead(200, { "content-type": "text/event-stream" });
  send("message_start", { message: { id: `msg_${++n}`, type: "message", role: "assistant", model, content: [], stop_reason: null, stop_sequence: null, usage } });
  send("content_block_start", { index: 0, content_block: tool ? { ...block, input: {} } : { type: "text", text: "" } });
  send("content_block_delta", { index: 0, delta: tool ? { type: "input_json_delta", partial_json: JSON.stringify(block.input) } : { type: "text_delta", text: block.text } });
  send("content_block_stop", { index: 0 });
  send("message_delta", { delta: { stop_reason: tool ? "tool_use" : "end_turn", stop_sequence: null }, usage });
  send("message_stop", {});
  res.end();
}
const fake = http.createServer((req, res) => {
  let raw = "";
  req.on("data", (d) => { raw += d; });
  req.on("end", () => {
    const url = req.url.split("?")[0];
    if (req.method !== "POST" || url !== "/v1/messages") {
      res.writeHead(200, { "content-type": "application/json" });
      return res.end(JSON.stringify(url.endsWith("/count_tokens") ? { input_tokens: 1 } : {}));
    }
    let body = {}, block;
    try { body = JSON.parse(raw); block = decide(body); } catch (e) { block = { type: "text", text: `fake error ${e}` }; }
    sse(res, block, body.model ?? "m");
  });
});
const port = await new Promise((r) => fake.listen(0, "127.0.0.1", () => r(fake.address().port)));

// Only these variables: an inherited key, base URL or session setting would change what is measured.
// --strict-mcp-config with no config: no MCP server (npx would download one) is needed here.
const cc = spawn(BIN, ["-p", "E2E-START", "--strict-mcp-config"], {
  cwd: T, stdio: ["ignore", "pipe", "pipe"],
  env: {
    PATH: process.env.PATH, HOME, ANTHROPIC_BASE_URL: `http://127.0.0.1:${port}`, ANTHROPIC_API_KEY: "dummy",
    NO_PROXY: "127.0.0.1", CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC: "1",
  },
});
let out = "";
cc.stdout.on("data", (d) => { out += d; });
cc.stderr.on("data", (d) => { out += d; });
process.on("exit", () => cc.kill("SIGKILL"));
const kill = setTimeout(() => setupFail(`timeout (90 s). claude said:\n${out.slice(-1500)}`), 90000);
const status = await new Promise((r) => { cc.on("error", () => r(-1)); cc.on("close", r); });
clearTimeout(kill);
fake.close();
if (verbose) console.log(out.slice(-2000), JSON.stringify(log, null, 1));
const main = log.filter((l) => l.who === "main"), reader = log.filter((l) => l.who === "reader");
if (!main.length) setupFail(`the fake model got no main request (claude exit ${status}). It said:\n${out.slice(-1500)}`);

// ── Assertions ──
let fails = 0;
const ok = (cond, what) => { console.log(`${cond ? "✓" : "✗"} ${what}`); if (!cond) fails++; };
const carried = (l) => `${l.filter((r) => r.mark).length}/${l.length}`;
ok(status === 0, `claude -p ended well (exit ${status})`);
ok(main.every((l) => l.mark), `main session: every request carries ${RULES} with AGENTS.md empty (${carried(main)})`);
ok(reader.length > 0 && reader.every((l) => l.mark), `reader subagent: every request carries it too (${carried(reader)})`);
console.log(fails ? `\n${fails} failure(s)` : "\n✓ Claude Code e2e passed");
process.exit(fails ? 1 : 0);
