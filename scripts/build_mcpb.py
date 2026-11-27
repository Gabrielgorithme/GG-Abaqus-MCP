# -*- coding: utf-8 -*-
"""
Build dist/abaqus.mcpb (Claude Desktop extension).

server/abaqus_mcp_server.py is the single source of truth for the tool
definitions and the kernel-side snippets. This script exports them to
mcpb/server/*.json (read by the Node server in the bundle), then packs the
bundle with the official CLI:

    python scripts/build_mcpb.py        (needs Node.js / npx)
"""

import json
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "server"))
import abaqus_mcp_server as srv  # noqa: E402

SNIPPETS = ["K_PING", "K_MODEL", "K_SUBMIT", "K_STATUS", "K_ODB", "K_SHOT"]


def export_json():
    out = os.path.join(ROOT, "mcpb", "server")
    with open(os.path.join(out, "snippets.json"), "w", encoding="utf-8", newline="\n") as fh:
        json.dump({k: getattr(srv, k) for k in SNIPPETS}, fh, indent=1)
        fh.write("\n")
    with open(os.path.join(out, "tools.json"), "w", encoding="utf-8", newline="\n") as fh:
        json.dump([{"name": n, "description": d, "inputSchema": s} for n, _, d, s in srv.TOOLS], fh, indent=1)
        fh.write("\n")
    print("exported snippets.json and tools.json")


def sync_version():
    path = os.path.join(ROOT, "mcpb", "manifest.json")
    with open(path, encoding="utf-8") as fh:
        manifest = json.load(fh)
    manifest["version"] = srv.SERVER_INFO["version"]
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(manifest, fh, indent=2)
        fh.write("\n")


def pack():
    npx = shutil.which("npx") or shutil.which("npx.cmd")
    if not npx:
        sys.exit("npx not found: install Node.js to pack the bundle")
    os.makedirs(os.path.join(ROOT, "dist"), exist_ok=True)
    target = os.path.join(ROOT, "dist", "abaqus.mcpb")
    subprocess.check_call([npx, "-y", "@anthropic-ai/mcpb", "validate", os.path.join(ROOT, "mcpb", "manifest.json")])
    subprocess.check_call([npx, "-y", "@anthropic-ai/mcpb", "pack", os.path.join(ROOT, "mcpb"), target])


if __name__ == "__main__":
    export_json()
    sync_version()
    if "--no-pack" not in sys.argv:
        pack()
