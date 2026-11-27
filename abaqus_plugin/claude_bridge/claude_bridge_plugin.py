# -*- coding: utf-8 -*-
"""
Claude bridge - Abaqus/CAE GUI plug-in.

Abaqus loads every *_plugin.py under %USERPROFILE%\\abaqus_plugins at startup.
This one starts a small TCP server on 127.0.0.1 so the MCP server
(abaqus_mcp_server.py) can run Python in the Abaqus kernel of the session
that is already open.

How it works (the threading rule of Abaqus/CAE):
  - The socket server runs in a background thread of the GUI process. It never
    touches Abaqus itself; it only puts requests in a queue.
  - A GUI timer (addTimeout, every 100 ms) empties the queue on the GUI thread
    and calls sendCommand(), the only safe way to run code in the kernel.
  - The kernel runs claude_bridge_kernel.py, which executes the code and writes
    a JSON response file that the GUI thread reads back.

Menu: Plug-ins > Claude bridge > Start / Status / Stop. The bridge also tries
to start by itself when Abaqus/CAE opens.
"""

from __future__ import print_function

import json
import os
import queue
import socketserver
import tempfile
import threading
import time
import traceback
import uuid

try:
    from abaqusGui import (AFXForm, AFXMode, FXMAPFUNC, SEL_COMMAND,
                           SEL_TIMEOUT, getAFXApp, sendCommand)
    _IN_GUI = True
except ImportError:  # loaded outside the GUI process: do nothing
    _IN_GUI = False

VERSION = "0.1.1"
HOST = "127.0.0.1"
PORT = int(os.environ.get("CLAUDE_ABAQUS_PORT", "48230"))
POLL_MS = 100
LOG_PATH = os.path.join(tempfile.gettempdir(), "claude_abaqus_bridge.log")


def _plugin_dir():
    try:
        return os.path.dirname(os.path.abspath(__file__))
    except NameError:
        return os.path.join(os.path.expanduser("~"), "abaqus_plugins", "claude_bridge")


KERNEL_HELPER = os.path.join(_plugin_dir(), "claude_bridge_kernel.py")


def _log(msg):
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


def _announce(msg):
    _log(msg)
    try:
        getAFXApp().getAFXMainWindow().writeToMessageArea(msg)
    except Exception:
        print(msg)


# --------------------------------------------------------------------------
# Kernel execution (GUI thread only)
# --------------------------------------------------------------------------

def _run_in_kernel(code, timeout):
    tmp = tempfile.gettempdir()
    token = uuid.uuid4().hex
    req_path = os.path.join(tmp, "claude_abq_req_%s.json" % token)
    resp_path = os.path.join(tmp, "claude_abq_resp_%s.json" % token)
    with open(req_path, "w", encoding="utf-8") as fh:
        json.dump({"code": code}, fh)

    command = (
        "exec(compile(open(%r, encoding='utf-8').read(), %r, 'exec'), "
        "{'__name__': '__claude_bridge__', 'REQ_PATH': %r, 'RESP_PATH': %r})"
        % (KERNEL_HELPER, KERNEL_HELPER, req_path, resp_path)
    )
    try:
        # writeToReplay=False, writeToJournal=False: keep the .rpy/.jnl clean
        sendCommand(command, False, False)
    except Exception as exc:  # the helper catches user errors; this is a bridge failure
        _remove(req_path)
        return {"ok": False, "error": "sendCommand failed: %s" % exc,
                "traceback": traceback.format_exc()}

    deadline = time.time() + timeout
    while time.time() < deadline:
        if os.path.exists(resp_path):
            try:
                with open(resp_path, "r", encoding="utf-8") as fh:
                    payload = json.load(fh)
            finally:
                _remove(resp_path)
                _remove(req_path)
            return payload
        time.sleep(0.02)
    _remove(req_path)
    return {"ok": False, "error": "timed out after %.0f s waiting for the kernel" % timeout}


def _remove(path):
    try:
        os.remove(path)
    except Exception:
        pass


# --------------------------------------------------------------------------
# Socket server (background thread, never touches Abaqus)
# --------------------------------------------------------------------------

class _Request(object):
    def __init__(self, code, timeout):
        self.code = code
        self.timeout = timeout
        self.done = threading.Event()
        self.response = None


_QUEUE = queue.Queue()
_STATE = {"server": None, "thread": None, "dispatcher": None,
          "started": None, "processed": 0, "last_poll": None}


def _recv_line(sock, limit=64 * 1024 * 1024):
    buf = b""
    while b"\n" not in buf:
        chunk = sock.recv(65536)
        if not chunk:
            raise RuntimeError("connection closed before end of message")
        buf += chunk
        if len(buf) > limit:
            raise RuntimeError("message too large")
    return json.loads(buf.split(b"\n", 1)[0].decode("utf-8"))


class _Handler(socketserver.BaseRequestHandler):
    def handle(self):
        try:
            msg = _recv_line(self.request)
            method = msg.get("method")
            if method == "bridge_ping":
                last = _STATE["last_poll"]
                reply = {"ok": True, "result": {
                    "bridge_version": VERSION,
                    "port": PORT,
                    "queued": _QUEUE.qsize(),
                    "processed": _STATE["processed"],
                    "uptime_s": round(time.time() - (_STATE["started"] or time.time()), 1),
                    "gui_thread_last_seen_s_ago": None if last is None else round(time.time() - last, 2),
                    "log": LOG_PATH,
                }}
            elif method == "execute":
                timeout = float(msg.get("timeout") or 60)
                item = _Request(msg.get("code") or "", timeout)
                _QUEUE.put(item)
                # generous margin: the GUI thread may be busy with an earlier request
                if item.done.wait(timeout + 30):
                    reply = item.response
                else:
                    reply = {"ok": False, "error": "Abaqus GUI thread did not pick up the request "
                             "(busy, or a modal dialog is open)"}
            else:
                reply = {"ok": False, "error": "unknown method %r" % method}
        except Exception as exc:
            reply = {"ok": False, "error": "bridge error: %s" % exc,
                     "traceback": traceback.format_exc()}
        try:
            self.request.sendall(json.dumps(reply, default=repr).encode("utf-8") + b"\n")
        except Exception as exc:
            _log("could not send reply: %s" % exc)


class _Server(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = False  # fail loudly if another CAE already holds the port
    daemon_threads = True


def _start():
    if _STATE["server"] is not None:
        return "Claude bridge already running on %s:%d" % (HOST, PORT)
    server = _Server((HOST, PORT), _Handler)
    thread = threading.Thread(target=server.serve_forever, name="ClaudeAbaqusBridge")
    thread.daemon = True
    thread.start()
    _STATE.update(server=server, thread=thread, started=time.time(), processed=0)
    _STATE["dispatcher"].schedule()
    return "Claude bridge listening on %s:%d" % (HOST, PORT)


def _stop():
    server = _STATE["server"]
    if server is None:
        return "Claude bridge is not running."
    _STATE["server"] = None
    threading.Thread(target=lambda: (server.shutdown(), server.server_close())).start()
    return "Claude bridge stopped."


def _status():
    running = _STATE["server"] is not None
    return "Claude bridge %s on %s:%d - %d requests processed - log: %s" % (
        "RUNNING" if running else "STOPPED", HOST, PORT, _STATE["processed"], LOG_PATH)


# --------------------------------------------------------------------------
# GUI objects: menu forms + timer target
# --------------------------------------------------------------------------

if _IN_GUI:

    class _BridgeForm(AFXForm):
        ID_POLL = AFXForm.ID_LAST + 1

        def __init__(self, owner, action):
            AFXForm.__init__(self, owner)
            self.action = action
            FXMAPFUNC(self, SEL_COMMAND, AFXMode.ID_ACTIVATE, _BridgeForm.onActivate)
            FXMAPFUNC(self, SEL_TIMEOUT, self.ID_POLL, _BridgeForm.onPoll)

        def getFirstDialog(self):
            return None

        def schedule(self):
            getAFXApp().addTimeout(POLL_MS, self, self.ID_POLL)

        def onActivate(self, sender, sel, ptr):
            try:
                if self.action == "start":
                    _announce(_start())
                elif self.action == "stop":
                    _announce(_stop())
                else:
                    _announce(_status())
            except Exception as exc:
                _announce("Claude bridge %s failed: %s" % (self.action, exc))
            return 1

        def onPoll(self, sender, sel, ptr):
            _STATE["last_poll"] = time.time()
            for _ in range(5):
                try:
                    item = _QUEUE.get_nowait()
                except queue.Empty:
                    break
                try:
                    item.response = _run_in_kernel(item.code, item.timeout)
                    _STATE["processed"] += 1
                except Exception as exc:
                    item.response = {"ok": False, "error": "dispatcher error: %s" % exc,
                                     "traceback": traceback.format_exc()}
                finally:
                    item.done.set()
            if _STATE["server"] is not None:
                self.schedule()
            return 1

    def _register():
        toolset = getAFXApp().getAFXMainWindow().getPluginToolset()
        forms = {}
        for action, label in (("start", "Start"), ("status", "Status"), ("stop", "Stop")):
            forms[action] = _BridgeForm(toolset, action)
            toolset.registerGuiMenuButton(
                buttonText="Claude bridge|" + label,
                object=forms[action],
                version=VERSION,
                author="Gabriel Ghanem",
                description="Local TCP bridge letting Claude (MCP) run Python in this Abaqus/CAE session.",
            )
        _STATE["dispatcher"] = forms["start"]
        try:
            _announce(_start())
        except Exception as exc:
            _announce("Claude bridge did not auto-start (%s). Use Plug-ins > Claude bridge > Start." % exc)

    import __main__
    if not getattr(__main__, "_CLAUDE_BRIDGE_REGISTERED", False):
        __main__._CLAUDE_BRIDGE_REGISTERED = True
        try:
            _register()
        except Exception:
            _log("registration failed:\n" + traceback.format_exc())
            raise
