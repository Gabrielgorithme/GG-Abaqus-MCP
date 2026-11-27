# -*- coding: utf-8 -*-
"""
End-to-end test without Abaqus: runs the real bridge plug-in (socket server +
kernel helper) with fake abaqus modules and a fake GUI loop, then drives both
MCP servers (Python and Node) over stdio.

    python tests/test_fake_bridge.py          (Node optional: skipped if absent)
"""

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = 48239
os.environ["CLAUDE_ABAQUS_PORT"] = str(PORT)
sys.path.insert(0, os.path.join(ROOT, "abaqus_plugin", "claude_bridge"))

# --- fake Abaqus kernel modules ----------------------------------------------
ab = types.ModuleType("abaqus")
ab.version = "Fake 2025"
ab.mdb = types.SimpleNamespace(models={"Model-1": None}, jobs={}, pathName="fake.cae")
ab.session = types.SimpleNamespace(currentViewportName="Viewport: 1",
                                   viewports={"Viewport: 1": types.SimpleNamespace(displayedObject=None)})
ab.__all__ = ["mdb", "session"]
sys.modules["abaqus"] = ab
abc = types.ModuleType("abaqusConstants")
abc.OFF = False
abc.__all__ = ["OFF"]
sys.modules["abaqusConstants"] = abc

import claude_bridge_plugin as cb  # noqa: E402

assert not cb._IN_GUI
cb.sendCommand = lambda cmd, replay, journal: exec(cmd, {})  # Abaqus runs it synchronously


def fake_gui_loop():
    while True:
        item = cb._QUEUE.get()
        cb._STATE["last_poll"] = time.time()
        item.response = cb._run_in_kernel(item.code, item.timeout)
        item.done.set()


def start_bridge():
    threading.Thread(target=fake_gui_loop, daemon=True).start()
    srv = cb._Server((cb.HOST, cb.PORT), cb._Handler)
    cb._STATE.update(server=srv, started=time.time())
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


class Client(object):
    def __init__(self, cmd):
        self.p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                  encoding="utf-8", env=os.environ.copy())
        self.i = 0

    def call(self, method, params=None):
        self.i += 1
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.i, "method": method,
                                       "params": params or {}}) + "\n")
        self.p.stdin.flush()
        return json.loads(self.p.stdout.readline())

    def tool(self, name, args=None):
        r = self.call("tools/call", {"name": name, "arguments": args or {}})["result"]
        return r["isError"], r["content"][0]["text"]

    def close(self):
        self.p.stdin.close()
        self.p.wait(5)


def run_suite(label, cmd, srv_alive):
    c = Client(cmd)
    init = c.call("initialize", {"protocolVersion": "2025-06-18"})["result"]
    assert init["serverInfo"]["name"] == "abaqus"
    c.p.stdin.write('{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
    names = [t["name"] for t in c.call("tools/list")["result"]["tools"]]
    assert len(names) == 7 and "abaqus_ping" in names, names

    err, txt = c.tool("abaqus_ping")
    assert not err and json.loads(txt)["kernel"]["abaqus_version"] == "Fake 2025", txt

    err, txt = c.tool("abaqus_execute", {"code": "x = ARGS['a'] * 2\nprint('hi', x)\nresult = {'x': x}",
                                         "args": {"a": 21}})
    r = json.loads(txt)
    assert not err and r["result"] == {"x": 42} and r["stdout"] == "hi 42\n", txt

    err, txt = c.tool("abaqus_execute", {"code": "result = x + 1"})
    assert json.loads(txt)["result"] == 43, "variables must persist between calls"

    tricky = {"p": "C:\\Users\\gab\\it's \"é\" ü\n\ttab", "n": [1.5, None, True]}
    err, txt = c.tool("abaqus_execute", {"code": "result = ARGS", "args": tricky})
    assert json.loads(txt)["result"] == tricky, "argument escaping"

    err, txt = c.tool("abaqus_execute", {"code": "1/0"})
    assert err and "ZeroDivisionError" in json.loads(txt)["error"]

    c.close()
    print("PASS", label)


if __name__ == "__main__":
    srv = start_bridge()
    py = [sys.executable, os.path.join(ROOT, "server", "abaqus_mcp_server.py")]
    run_suite("python server", py, True)
    node = shutil.which("node")
    if node:
        run_suite("node server (mcpb)", [node, os.path.join(ROOT, "mcpb", "server", "index.js")], True)
    else:
        print("SKIP node server (node not found)")

    srv.shutdown()
    srv.server_close()
    time.sleep(0.2)
    c = Client(py)
    c.call("initialize")
    err, txt = c.tool("abaqus_ping")
    assert err and "not reachable" in txt, txt
    c.close()
    leftovers = [f for f in os.listdir(__import__("tempfile").gettempdir()) if f.startswith("claude_abq")]
    assert not leftovers, leftovers
    print("PASS bridge down -> clear error, no temp files left")
