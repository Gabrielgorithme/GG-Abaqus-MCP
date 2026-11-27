#!/usr/bin/env node
// Abaqus MCP server (stdio, zero dependencies). Forwards tool calls to the
// "Claude bridge" plug-in running inside the open Abaqus/CAE session.
"use strict";

const net = require("net");
const fs = require("fs");
const path = require("path");
const readline = require("readline");

const PORT = parseInt(process.env.CLAUDE_ABAQUS_PORT || "48230", 10);
const K = require("./snippets.json");
const TOOLS = require("./tools.json");
const SERVER_INFO = { name: "abaqus", version: require("../manifest.json").version };
const NOT_RUNNING =
  `Abaqus bridge not reachable on 127.0.0.1:${PORT}. Is Abaqus/CAE open, with the bridge started ` +
  "(Plug-ins > Claude bridge > Start)?";

class BridgeError extends Error {}

// ---------------------------------------------------------------- bridge client
function bridge(method, code, timeoutS = 60) {
  const msg = { method };
  if (code !== undefined) Object.assign(msg, { code, timeout: timeoutS });
  return new Promise((resolve, reject) => {
    let buf = "";
    let connected = false;
    let settled = false;
    const done = (fn, v) => { if (!settled) { settled = true; sock.destroy(); fn(v); } };
    const sock = net.createConnection({ host: "127.0.0.1", port: PORT });
    sock.setEncoding("utf8");
    const connectTimer = setTimeout(() => { if (!connected) done(reject, new BridgeError(NOT_RUNNING)); }, 3000);
    sock.on("connect", () => {
      connected = true;
      clearTimeout(connectTimer);
      sock.setTimeout((timeoutS + 40) * 1000);
      sock.write(JSON.stringify(msg) + "\n");
    });
    sock.on("data", (d) => {
      buf += d;
      const i = buf.indexOf("\n");
      if (i >= 0) {
        try { done(resolve, JSON.parse(buf.slice(0, i))); }
        catch (e) { done(reject, new BridgeError("bad reply from bridge: " + e.message)); }
      }
    });
    sock.on("timeout", () => done(reject, new BridgeError(
      `no answer from Abaqus within ${timeoutS + 40} s (kernel busy or a dialog is open)`)));
    sock.on("error", (e) => done(reject, new BridgeError(connected ? "bridge connection error: " + e.message : NOT_RUNNING)));
    sock.on("close", () => done(reject, new BridgeError("bridge closed the connection without answering")));
  });
}

function runKernel(code, args, timeoutS = 60) {
  // JSON string literal of the JSON text is also a valid Python string literal
  const prefix = "import json as _json\nARGS = _json.loads(" + JSON.stringify(JSON.stringify(args || {})) + ")\n";
  return bridge("execute", prefix + code, timeoutS);
}

// ---------------------------------------------------------------- tools
const text = (o) => ({ type: "text", text: typeof o === "string" ? o : JSON.stringify(o, null, 1) });

async function kernelTool(code, args, timeoutS = 60) {
  const r = await runKernel(code, args, timeoutS);
  if (!r.ok) {
    const e = {};
    for (const k of ["error", "traceback", "stdout"]) if (r[k]) e[k] = r[k];
    throw new BridgeError(JSON.stringify(e, null, 1));
  }
  const out = { result: r.result };
  if (r.stdout) out.stdout = r.stdout;
  return [text(out)];
}

const HANDLERS = {
  async abaqus_ping() {
    const t0 = Date.now();
    const b = await bridge("bridge_ping", undefined, 5);
    const bridgeMs = Date.now() - t0;
    const k = await runKernel(K.K_PING, {}, 10);
    return [text({ bridge: b.result, bridge_ms: bridgeMs, kernel: k.ok ? k.result : k, total_ms: Date.now() - t0 })];
  },
  async abaqus_execute(a) {
    const r = await runKernel(a.code, a.args, Number(a.timeout) || 60);
    return { content: [text(r)], isError: !r.ok };
  },
  abaqus_model_summary: (a) => kernelTool(K.K_MODEL, { model: a.model }),
  abaqus_submit_job: (a) => kernelTool(K.K_SUBMIT, a),
  abaqus_job_status: (a) => kernelTool(K.K_STATUS, a),
  abaqus_odb_summary: (a) => kernelTool(K.K_ODB, a, Number(a.timeout) || 120),
  async abaqus_screenshot(a) {
    const r = await runKernel(K.K_SHOT, { path: a.path }, 60);
    if (!r.ok) throw new BridgeError(JSON.stringify(r, null, 1));
    const png = r.result.png;
    const data = fs.readFileSync(png).toString("base64");
    return [{ type: "image", data, mimeType: "image/png" }, text({ saved_to: png })];
  },
};

// ---------------------------------------------------------------- MCP stdio
async function handle(msg) {
  const p = msg.params || {};
  switch (msg.method) {
    case "initialize":
      return {
        protocolVersion: p.protocolVersion || "2025-06-18",
        capabilities: { tools: {} },
        serverInfo: SERVER_INFO,
        instructions: "Tools for the open Abaqus/CAE session. Start with abaqus_ping.",
      };
    case "ping":
      return {};
    case "tools/list":
      return { tools: TOOLS };
    case "tools/call": {
      const fn = HANDLERS[p.name];
      if (!fn) throw Object.assign(new Error("unknown tool " + p.name), { code: -32602 });
      try {
        const out = await fn(p.arguments || {});
        return Array.isArray(out) ? { content: out, isError: false } : out;
      } catch (e) {
        const m = e instanceof BridgeError ? e.message : `${e.name}: ${e.message}`;
        return { content: [text(m)], isError: true };
      }
    }
    default:
      throw Object.assign(new Error("method not found: " + msg.method), { code: -32601 });
  }
}

const rl = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
rl.on("line", async (line) => {
  line = line.trim();
  if (!line) return;
  let msg;
  try { msg = JSON.parse(line); } catch { return; }
  if (msg.id === undefined || msg.id === null) return; // notification
  let reply;
  try {
    reply = { jsonrpc: "2.0", id: msg.id, result: await handle(msg) };
  } catch (e) {
    reply = { jsonrpc: "2.0", id: msg.id, error: { code: e.code || -32603, message: e.message } };
  }
  process.stdout.write(JSON.stringify(reply) + "\n");
});
rl.on("close", () => process.exit(0));
