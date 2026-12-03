#!/usr/bin/env node
// Idea to 3D: stdio <-> HTTP bridge for the MCP server that runs inside Autodesk Fusion.
// Claude Desktop starts this; it forwards each JSON-RPC message to http://127.0.0.1:<port>/mcp
// using the port and token in ~/.idea_to_3d/mcp.json. No dependencies (Node 18+).
"use strict";
const fs = require("fs");
const os = require("os");
const path = require("path");
const readline = require("readline");

const DIR = path.join(os.homedir(), ".idea_to_3d");
const OFFLINE = "Fusion isn't reachable. Open Autodesk Fusion, make sure the Idea to 3D add-in is running " +
  "(Utilities > Add-Ins) and that 'Claude app' is enabled in its Settings, then try again.";

function readJson(name) {
  try { return JSON.parse(fs.readFileSync(path.join(DIR, name), "utf8")); } catch (e) { return null; }
}
function write(msg) { if (msg) process.stdout.write(JSON.stringify(msg) + "\n"); }
const hasId = (m) => m && m.id !== undefined && m.id !== null;

async function forward(msg) {
  const cfg = readJson("mcp.json");
  if (!cfg) throw new Error("no config");
  const res = await fetch("http://127.0.0.1:" + cfg.port + "/mcp", {
    method: "POST",
    headers: { "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
               "Authorization": "Bearer " + cfg.token },
    body: JSON.stringify(msg),
    signal: AbortSignal.timeout(300000),
  });
  if (res.status === 202) return null;
  const text = await res.text();
  let body = null;
  try { body = JSON.parse(text); } catch (e) { /* not JSON */ }
  if (body && body.jsonrpc) return body;
  if (!hasId(msg)) return null;
  return { jsonrpc: "2.0", id: msg.id, error: { code: -32000, message: "Fusion add-in HTTP " + res.status + ": " + text.slice(0, 300) } };
}

function offline(msg) {
  if (!hasId(msg)) return null;
  const cache = readJson("mcp_tools.json") || { tools: [], instructions: "" };
  const ok = (result) => ({ jsonrpc: "2.0", id: msg.id, result });
  switch (msg.method) {
    case "initialize":
      return ok({ protocolVersion: (msg.params || {}).protocolVersion || "2025-06-18",
                  capabilities: { tools: { listChanged: false }, prompts: { listChanged: false } },
                  serverInfo: { name: "idea-to-3d-fusion", version: "bridge" },
                  instructions: cache.instructions || OFFLINE });
    case "ping": return ok({});
    case "tools/list": return ok({ tools: cache.tools || [] });
    case "tools/call":
      if ((msg.params || {}).name === "get_design_rules" && cache.design_rules) {
        return ok({ content: [{ type: "text", text: cache.design_rules }], isError: false });
      }
      return ok({ content: [{ type: "text", text: OFFLINE }], isError: true });
    case "prompts/list": return ok({ prompts: cache.prompts || [] });
    case "resources/list": return ok({ resources: [] });
    default: return { jsonrpc: "2.0", id: msg.id, error: { code: -32601, message: OFFLINE } };
  }
}

let pending = 0;
let closed = false;
const rl = readline.createInterface({ input: process.stdin });
rl.on("line", async (line) => {
  line = line.trim();
  if (!line) return;
  let msg;
  try { msg = JSON.parse(line); } catch (e) {
    write({ jsonrpc: "2.0", id: null, error: { code: -32700, message: "Parse error" } });
    return;
  }
  pending++;
  try {
    write(await forward(msg));
  } catch (e) {
    write(offline(msg));
  } finally {
    pending--;
    if (closed && pending === 0) process.exit(0);
  }
});
rl.on("close", () => { closed = true; if (pending === 0) process.exit(0); });
