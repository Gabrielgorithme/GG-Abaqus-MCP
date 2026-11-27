# Using other MCP clients

The Abaqus plug-in is the same for every client (install it as in the [README](../README.md)).
On the client side, use the universal Python server [`server/abaqus_mcp_server.py`](../server/abaqus_mcp_server.py):
Python 3.8+, no packages to install, MCP over stdio.

First check your Python in PowerShell with `python --version`. If it opens the Microsoft Store or isn't
found, use the full path to `python.exe` instead (e.g. `C:\Users\<you>\anaconda3\python.exe`).

## ChatGPT desktop app / Codex

The ChatGPT desktop app reads the same MCP configuration as Codex, `C:\Users\<you>\.codex\config.toml`.
Local (stdio) servers only work in the desktop app, in threads that run locally. Add:

```toml
[mcp_servers.abaqus]
command = 'python'
args = ['C:\Users\<you>\GG-Abaqus-MCP\server\abaqus_mcp_server.py']
tool_timeout_sec = 180
```

Single quotes are TOML literal strings, so Windows backslashes can be pasted as-is.
With the Codex CLI installed, this does the same:

```
codex mcp add abaqus -- python C:\Users\<you>\GG-Abaqus-MCP\server\abaqus_mcp_server.py
```

Restart the app, then ask it to "ping abaqus".

## Claude Code

```
claude mcp add abaqus -- python C:\Users\<you>\GG-Abaqus-MCP\server\abaqus_mcp_server.py
```

## Any other client

Configure a stdio server with command `python` and argument the absolute path to
`server/abaqus_mcp_server.py`. Some tools (ODB reading) can take more than a minute on big models:
raise the client's tool timeout if it has one.
