# -*- coding: utf-8 -*-
"""
Runs inside the Abaqus kernel, launched by claude_bridge_plugin.py through
sendCommand. Not a plug-in itself (no _plugin suffix, so Abaqus won't load it
at startup).

Globals injected by the caller: REQ_PATH, RESP_PATH.

The request code runs in the kernel's __main__ namespace, so variables persist
between calls, like typing in the Abaqus command line. To return data, assign
it to a variable named `result`; anything printed is returned as stdout.
"""

import contextlib
import io
import json
import os
import time
import traceback

import __main__


def _fallback(obj):
    if hasattr(obj, "tolist"):  # numpy arrays / scalars
        return obj.tolist()
    if isinstance(obj, (set, frozenset)):
        return sorted(obj, key=repr)
    return repr(obj)


def _main():
    with open(REQ_PATH, "r", encoding="utf-8") as fh:  # noqa: F821 (injected)
        code = json.load(fh)["code"]

    ns = __main__.__dict__
    try:  # make mdb, session, constants available as in the command line
        exec("from abaqus import *\nfrom abaqusConstants import *\n", ns)
    except Exception:
        pass
    ns.pop("result", None)

    out = io.StringIO()
    payload = {}
    t0 = time.time()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            exec(compile(code, "<claude>", "exec"), ns)
        payload["ok"] = True
        payload["result"] = ns.get("result")
    except BaseException as exc:  # also SystemExit from a stray sys.exit()
        payload["ok"] = False
        payload["error"] = "%s: %s" % (type(exc).__name__, exc)
        payload["traceback"] = traceback.format_exc()
    payload["elapsed_s"] = round(time.time() - t0, 3)
    text = out.getvalue()
    payload["stdout"] = text if len(text) <= 20000 else "...[truncated]...\n" + text[-20000:]

    try:
        data = json.dumps(payload, default=_fallback)
    except Exception as exc:  # e.g. circular structure in result
        payload["result"] = repr(payload.get("result"))
        payload["result_note"] = "result was not JSON-serialisable (%s); returned repr()" % exc
        data = json.dumps(payload, default=repr)

    tmp = RESP_PATH + ".tmp"  # noqa: F821
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(data)
    os.replace(tmp, RESP_PATH)  # atomic: the GUI never reads a half-written file


_main()
