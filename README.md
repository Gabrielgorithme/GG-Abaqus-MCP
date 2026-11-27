# GG-Abaqus-MCP

An MCP server that lets Claude drive the **Abaqus/CAE session you already have open**: build and mesh models, submit jobs, follow their progress, read results from `.odb` files and look at the viewport.

It works with the Abaqus **Learning Edition** (2024+) and needs no Python packages and no config-file editing on the Claude side.

```
Claude Desktop ──stdio──> MCP server (abaqus.mcpb) ──TCP 127.0.0.1:48230──> bridge plug-in inside Abaqus/CAE
                                                                              └─ GUI timer → sendCommand → Abaqus kernel
```

## Install (Claude Desktop, Windows)

**Requirements:** Claude Desktop, Abaqus/CAE 2024 or newer (Python 3 kernel).

1. **Abaqus plug-in.** Copy the folder [`abaqus_plugin/claude_bridge`](abaqus_plugin/claude_bridge) into
   `C:\Users\<you>\abaqus_plugins\` (create `abaqus_plugins` if it doesn't exist), or run
   `python scripts/install_plugin.py`. You should end up with
   `C:\Users\<you>\abaqus_plugins\claude_bridge\claude_bridge_plugin.py`.
2. **Restart Abaqus/CAE.** The message area should show
   `Claude bridge listening on 127.0.0.1:48230`. If not: **Plug-ins > Claude bridge > Start**.
3. **Claude extension.** Download [`dist/abaqus.mcpb`](dist/abaqus.mcpb), double-click it (or drag it onto the
   Claude Desktop window) and click **Install**. It runs on Claude Desktop's built-in Node.js.
4. In a Claude chat: **"ping abaqus"**.

Other MCP clients (ChatGPT desktop / Codex, Claude Code, anything that speaks stdio MCP) can use the
dependency-free Python server instead: see [docs/other-clients.md](docs/other-clients.md).

## Tools

| Tool | What it does |
|---|---|
| `abaqus_ping` | Health check of the bridge and the kernel: Abaqus version, work dir, models, jobs |
| `abaqus_execute` | Run Python in the kernel (same namespace as the CAE command line). Assign `result` to return data; prints come back as stdout; variables persist between calls |
| `abaqus_model_summary` | Parts and mesh size, materials (property tables), sections, instances, sets, steps, loads, BCs, output requests |
| `abaqus_submit_job` | Create the job if needed and submit it without waiting (or only write the `.inp`) |
| `abaqus_job_status` | Job status, tail of `.sta`, errors/warnings from `.msg`/`.dat`, finished or not |
| `abaqus_odb_summary` | Steps, frames, history outputs and the peak of each field (Mises / magnitude) with its location |
| `abaqus_screenshot` | The current viewport as an image |

## How it works

Abaqus/CAE runs as two processes, the GUI and the kernel, and only the GUI thread may send commands to
the kernel. The plug-in therefore:

- runs a small TCP server in a background thread of the **GUI process** (it never touches Abaqus, it only queues requests);
- empties the queue every 100 ms from a **GUI timer** (`addTimeout`) and runs each request with `sendCommand`;
- the kernel executes [`claude_bridge_kernel.py`](abaqus_plugin/claude_bridge/claude_bridge_kernel.py), which runs the code,
  captures stdout and writes a JSON response file that the GUI thread sends back.

Executed code is not written to the `.rpy`/`.jnl` replay files.

## Good to know

- The Abaqus window freezes while a command runs. Jobs are submitted and then polled, never waited on in the kernel.
- Learning Edition models are limited to 1000 nodes; the model summary reports the node count.
- The bridge listens on `127.0.0.1` only, so nothing outside your PC can reach it. It does run arbitrary Python
  in your session: **Plug-ins > Claude bridge > Stop** turns it off.
- Change the port with the `CLAUDE_ABAQUS_PORT` environment variable (for Abaqus and the server).
- Bridge log: `%TEMP%\claude_abaqus_bridge.log`.

### Troubleshooting

- **"Abaqus bridge not reachable"**: Abaqus isn't open or the bridge isn't started (Plug-ins > Claude bridge > Start).
- **No "Claude bridge" in the Plug-ins menu**: the folder isn't directly in `abaqus_plugins` (check it isn't nested
  `claude_bridge\claude_bridge\`), then restart Abaqus.
- **"Address already in use"**: another Abaqus window already runs the bridge; only one session can use it at a time.

## Development

```
abaqus_plugin/claude_bridge/   plug-in (GUI side) + kernel helper
server/abaqus_mcp_server.py    universal stdio MCP server (Python 3.8+, no dependencies)
                               = single source of truth for tools and kernel snippets
mcpb/                          Claude Desktop bundle (Node server; JSON generated from the Python server)
dist/abaqus.mcpb               built bundle
scripts/build_mcpb.py          exports the JSON, syncs the version, validates and packs the bundle (needs npx)
scripts/install_plugin.py      copies the plug-in to %USERPROFILE%\abaqus_plugins
tests/test_fake_bridge.py      end-to-end test with a fake Abaqus (both servers)
```

After changing `server/abaqus_mcp_server.py`, run `python scripts/build_mcpb.py` then `python tests/test_fake_bridge.py`.

## License

MIT, free to use, modify and share. See [LICENSE](LICENSE). Abaqus and SIMULIA are trademarks of Dassault Systèmes; this project is not affiliated with them.
