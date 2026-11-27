# -*- coding: utf-8 -*-
"""
Abaqus MCP server (stdio, zero dependencies, Python 3.8+).

Claude Desktop starts this script; it forwards tool calls to the Claude bridge
plug-in running inside the open Abaqus/CAE session (127.0.0.1:48230).
"""

import base64
import json
import os
import socket
import sys
import time

PORT = int(os.environ.get("CLAUDE_ABAQUS_PORT", "48230"))
SERVER_INFO = {"name": "abaqus", "version": "0.1.1"}
NOT_RUNNING = ("Abaqus bridge not reachable on 127.0.0.1:%d. Is Abaqus/CAE open, with the bridge started "
               "(Plug-ins > Claude bridge > Start)?" % PORT)


class BridgeError(Exception):
    pass


# --------------------------------------------------------------------------
# Bridge client
# --------------------------------------------------------------------------

def bridge(method, code=None, timeout=60.0):
    msg = {"method": method}
    if code is not None:
        msg.update(code=code, timeout=timeout)
    try:
        sock = socket.create_connection(("127.0.0.1", PORT), timeout=3)
    except OSError:
        raise BridgeError(NOT_RUNNING)
    try:
        sock.settimeout(timeout + 40)
        sock.sendall(json.dumps(msg).encode("utf-8") + b"\n")
        buf = b""
        while b"\n" not in buf:
            chunk = sock.recv(65536)
            if not chunk:
                raise BridgeError("bridge closed the connection without answering")
            buf += chunk
    except socket.timeout:
        raise BridgeError("no answer from Abaqus within %.0f s (kernel busy or a dialog is open)" % (timeout + 40))
    finally:
        sock.close()
    return json.loads(buf.split(b"\n", 1)[0].decode("utf-8"))


def run_kernel(code, args=None, timeout=60.0):
    """Run code in the Abaqus kernel. `args` is exposed there as the dict ARGS."""
    prefix = "import json as _json\nARGS = _json.loads(%r)\n" % json.dumps(args or {})
    reply = bridge("execute", prefix + code, timeout)
    return reply


# --------------------------------------------------------------------------
# Kernel-side snippets (run inside Abaqus, Python 3)
# --------------------------------------------------------------------------

K_PING = r"""
import os, sys
result = {
    "abaqus_version": __import__("abaqus").version,
    "kernel_python": sys.version.split()[0],
    "work_dir": os.getcwd(),
    "mdb_path": getattr(mdb, "pathName", None),
    "models": list(mdb.models.keys()),
    "jobs": {k: str(j.status) for k, j in mdb.jobs.items()},
    "current_viewport": session.currentViewportName,
    "displayed": repr(session.viewports[session.currentViewportName].displayedObject),
}
"""

K_MODEL = r"""
def _n(x):
    try:
        return len(x)
    except Exception:
        return None

def _table(t, limit=25):
    if t is None:
        return None
    t = [list(r) for r in t]
    return t if len(t) <= limit else t[:limit] + [["... %d rows total" % len(t)]]

name = ARGS.get("model") or list(mdb.models.keys())[0]
m = mdb.models[name]
mats = {}
for mn, mat in m.materials.items():
    d = {}
    for attr in ("density", "elastic", "plastic", "expansion", "conductivity", "specificHeat", "damageInitiation"):
        o = getattr(mat, attr, None)
        if o is not None:
            d[attr] = _table(getattr(o, "table", None)) if hasattr(o, "table") else repr(o)
    mats[mn] = d
inst_nodes = 0
inst_elems = 0
ra = m.rootAssembly
for inst in ra.instances.values():
    inst_nodes += _n(inst.nodes) or 0
    inst_elems += _n(inst.elements) or 0
result = {
    "model": name,
    "parts": {pn: {"cells": _n(p.cells), "faces": _n(p.faces), "nodes": _n(p.nodes),
                   "elements": _n(p.elements), "sets": list(p.sets.keys())[:40]}
              for pn, p in m.parts.items()},
    "materials": mats,
    "sections": {sn: {"type": type(s).__name__, "material": getattr(s, "material", None)}
                 for sn, s in m.sections.items()},
    "instances": {iname: {"part": getattr(i, "partName", None), "dependent": str(getattr(i, "dependent", ""))}
                  for iname, i in ra.instances.items()},
    "assembly_sets": list(ra.sets.keys())[:60],
    "assembly_surfaces": list(ra.surfaces.keys())[:60],
    "mesh_total": {"nodes": inst_nodes, "elements": inst_elems,
                   "note": "Learning Edition limit: 1000 nodes"},
    "steps": [{"name": sn, "type": type(s).__name__,
               "nlgeom": str(getattr(s, "nlgeom", "")) or None,
               "timePeriod": getattr(s, "timePeriod", None)}
              for sn, s in m.steps.items()],
    "loads": {k: {"type": type(v).__name__, "step": getattr(v, "createStepName", None)} for k, v in m.loads.items()},
    "bcs": {k: {"type": type(v).__name__, "step": getattr(v, "createStepName", None)}
            for k, v in m.boundaryConditions.items()},
    "interactions": list(m.interactions.keys()),
    "constraints": list(m.constraints.keys()),
    "amplitudes": list(m.amplitudes.keys()),
    "field_output_requests": list(m.fieldOutputRequests.keys()),
    "history_output_requests": list(m.historyOutputRequests.keys()),
}
"""

K_SUBMIT = r"""
import os
job = ARGS["job"]
if job not in mdb.jobs.keys():
    model = ARGS.get("model") or list(mdb.models.keys())[0]
    mdb.Job(name=job, model=model, numCpus=int(ARGS.get("num_cpus") or 1))
j = mdb.jobs[job]
if ARGS.get("write_input_only"):
    j.writeInput(consistencyChecking=OFF)
    result = {"input_file": os.path.join(os.getcwd(), job + ".inp")}
else:
    j.submit(consistencyChecking=OFF)
    result = {"submitted": job, "model": j.model, "work_dir": os.getcwd(),
              "next": "poll abaqus_job_status; never wait inside the kernel"}
"""

K_STATUS = r"""
import os
job = ARGS["job"]
n = int(ARGS.get("tail_lines") or 15)
wd = os.getcwd()

def _tail(path, k):
    if not os.path.exists(path):
        return None
    with open(path, "r", errors="replace") as fh:
        lines = fh.read().splitlines()
    return lines[-k:]

def _grep(path, needles, k=15):
    if not os.path.exists(path):
        return None
    hits = []
    with open(path, "r", errors="replace") as fh:
        for line in fh:
            if any(s in line for s in needles):
                hits.append(line.rstrip())
    return hits[-k:]

sta = _tail(os.path.join(wd, job + ".sta"), n)
finished = None
if sta:
    joined = "\n".join(sta)
    if "COMPLETED SUCCESSFULLY" in joined:
        finished = "success"
    elif "HAS NOT BEEN COMPLETED" in joined:
        finished = "failed"
result = {
    "job": job,
    "mdb_status": str(mdb.jobs[job].status) if job in mdb.jobs.keys() else None,
    "finished": finished,
    "sta_tail": sta,
    "msg_errors_warnings": _grep(os.path.join(wd, job + ".msg"), ("***ERROR", "***WARNING")),
    "dat_errors": _grep(os.path.join(wd, job + ".dat"), ("***ERROR",)),
    "lck_present": os.path.exists(os.path.join(wd, job + ".lck")),
    "odb": os.path.join(wd, job + ".odb") if os.path.exists(os.path.join(wd, job + ".odb")) else None,
}
"""

K_ODB = r"""
import os
import odbAccess
path = ARGS["odb"]
if not os.path.isabs(path):
    path = os.path.join(os.getcwd(), path)
if not path.lower().endswith(".odb"):
    path += ".odb"
odb = session.odbs[path] if path in session.odbs.keys() else session.openOdb(name=path, readOnly=True)

def _peak(fo):
    best = None
    for v in fo.values:
        mises = getattr(v, "mises", None)
        mag = getattr(v, "magnitude", None)
        if mises is not None:
            x, kind = mises, "mises"
        elif mag is not None:
            x, kind = mag, "magnitude"
        else:
            d = v.data
            try:
                x, kind = abs(float(d)), "abs"
            except TypeError:
                x, kind = max(abs(c) for c in d), "max_abs_component"
        if best is None or x > best["value"]:
            best = {"value": x, "kind": kind,
                    "instance": v.instance.name if v.instance is not None else None,
                    "element": v.elementLabel, "node": v.nodeLabel}
    return best

steps = []
for sname, st in odb.steps.items():
    steps.append({"name": sname, "procedure": st.procedure, "frames": len(st.frames),
                  "total_time": st.totalTime, "time_period": st.timePeriod,
                  "history_regions": {hr: list(h.historyOutputs.keys())[:30]
                                      for hr, h in list(st.historyRegions.items())[:15]}})
sname = ARGS.get("step") or list(odb.steps.keys())[-1]
frame = odb.steps[sname].frames[int(ARGS.get("frame", -1))]
fields = ARGS.get("fields") or ["S", "U", "PEEQ", "RF"]
peaks = {}
for f in fields:
    if f in frame.fieldOutputs.keys():
        peaks[f] = _peak(frame.fieldOutputs[f])
result = {
    "odb": path,
    "steps": steps,
    "frame": {"step": sname, "index": frame.frameId, "description": frame.description},
    "available_fields": list(frame.fieldOutputs.keys()),
    "peaks": peaks,
}
"""

K_SHOT = r"""
import os, tempfile
base = ARGS.get("path") or os.path.join(tempfile.gettempdir(), "claude_abaqus_view")
if base.lower().endswith(".png"):
    base = base[:-4]
vp = session.viewports[session.currentViewportName]
session.printOptions.setValues(vpDecorations=OFF, reduceColors=False)
session.pngOptions.setValues(imageSize=(1400, 900))
session.printToFile(fileName=base, format=PNG, canvasObjects=(vp,))
result = {"png": base + ".png"}
"""


# --------------------------------------------------------------------------
# Tools
# --------------------------------------------------------------------------

def _text(obj):
    return {"type": "text", "text": obj if isinstance(obj, str) else json.dumps(obj, indent=1, default=repr)}


def _kernel_tool(code, args, timeout=60.0):
    reply = run_kernel(code, args, timeout)
    if not reply.get("ok"):
        raise BridgeError(json.dumps({k: reply.get(k) for k in ("error", "traceback", "stdout") if reply.get(k)},
                                     indent=1))
    out = {"result": reply.get("result")}
    if reply.get("stdout"):
        out["stdout"] = reply["stdout"]
    return [_text(out)]


def t_ping(a):
    t0 = time.time()
    b = bridge("bridge_ping", timeout=5)
    bridge_ms = round((time.time() - t0) * 1000)
    k = run_kernel(K_PING, timeout=10)
    return [_text({"bridge": b.get("result"), "bridge_ms": bridge_ms,
                   "kernel": k.get("result") if k.get("ok") else k,
                   "total_ms": round((time.time() - t0) * 1000)})]


def t_execute(a):
    reply = run_kernel(a["code"], a.get("args"), float(a.get("timeout") or 60))
    content = [_text(reply)]
    return content, not reply.get("ok")


def t_model(a):
    return _kernel_tool(K_MODEL, {"model": a.get("model")})


def t_submit(a):
    return _kernel_tool(K_SUBMIT, a)


def t_status(a):
    return _kernel_tool(K_STATUS, a)


def t_odb(a):
    return _kernel_tool(K_ODB, a, timeout=float(a.get("timeout") or 120))


def t_shot(a):
    reply = run_kernel(K_SHOT, {"path": a.get("path")}, 60)
    if not reply.get("ok"):
        raise BridgeError(json.dumps(reply, indent=1))
    png = reply["result"]["png"]
    with open(png, "rb") as fh:
        data = base64.b64encode(fh.read()).decode("ascii")
    return [{"type": "image", "data": data, "mimeType": "image/png"}, _text({"saved_to": png})]


TOOLS = [
    ("abaqus_ping", t_ping,
     "Fast health check: bridge state, then the kernel (Abaqus version, work dir, models, jobs). "
     "Call this first; if it fails, tell the user immediately instead of retrying.",
     {"type": "object", "properties": {}}),
    ("abaqus_execute", t_execute,
     "Run Python 3 code in the Abaqus/CAE kernel of the open session (same namespace as the CAE command "
     "line; mdb, session and abaqusConstants are imported). Assign to a variable named `result` to return "
     "JSON data; print() output is returned as stdout. Variables persist between calls. The GUI freezes "
     "while code runs, so never call job.waitForCompletion(): submit, then poll abaqus_job_status. "
     "Learning Edition: 1000-node limit per model. Optional `args` dict is available as ARGS.",
     {"type": "object", "properties": {
         "code": {"type": "string"},
         "args": {"type": "object", "description": "JSON data exposed to the code as ARGS"},
         "timeout": {"type": "number", "description": "seconds, default 60"}},
      "required": ["code"]}),
    ("abaqus_model_summary", t_model,
     "Summarise a model: parts and mesh sizes, materials (property tables), sections, instances, sets, "
     "steps, loads, BCs, interactions, output requests. Defaults to the first model.",
     {"type": "object", "properties": {"model": {"type": "string"}}}),
    ("abaqus_submit_job", t_submit,
     "Create the job if needed (from `model`, default first model) and submit it without waiting. "
     "Set write_input_only to just write the .inp.",
     {"type": "object", "properties": {
         "job": {"type": "string"}, "model": {"type": "string"},
         "num_cpus": {"type": "integer"}, "write_input_only": {"type": "boolean"}},
      "required": ["job"]}),
    ("abaqus_job_status", t_status,
     "Job progress from the work dir: mdb status, tail of .sta, errors/warnings from .msg and .dat, "
     "whether the .odb exists and whether the analysis finished.",
     {"type": "object", "properties": {"job": {"type": "string"}, "tail_lines": {"type": "integer"}},
      "required": ["job"]}),
    ("abaqus_odb_summary", t_odb,
     "Open an .odb (path, or job name relative to the work dir) read-only: steps, frames, history "
     "outputs, field outputs of a frame and the peak value of each requested field (Mises for tensors, "
     "magnitude for vectors) with its location.",
     {"type": "object", "properties": {
         "odb": {"type": "string"}, "step": {"type": "string"},
         "frame": {"type": "integer", "description": "default -1 (last)"},
         "fields": {"type": "array", "items": {"type": "string"}, "description": "default S, U, PEEQ, RF"},
         "timeout": {"type": "number"}},
      "required": ["odb"]}),
    ("abaqus_screenshot", t_shot,
     "Capture the current Abaqus viewport as PNG and return it as an image.",
     {"type": "object", "properties": {"path": {"type": "string", "description": "optional .png path"}}}),
]
TOOL_FUNCS = {name: fn for name, fn, _, _ in TOOLS}


# --------------------------------------------------------------------------
# MCP stdio protocol (JSON-RPC 2.0, one message per line)
# --------------------------------------------------------------------------

def handle(msg):
    method = msg.get("method")
    params = msg.get("params") or {}
    if method == "initialize":
        return {"protocolVersion": params.get("protocolVersion", "2025-06-18"),
                "capabilities": {"tools": {}},
                "serverInfo": SERVER_INFO,
                "instructions": "Tools for the open Abaqus/CAE session. Start with abaqus_ping."}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": [{"name": n, "description": d, "inputSchema": s} for n, _, d, s in TOOLS]}
    if method == "tools/call":
        fn = TOOL_FUNCS.get(params.get("name"))
        if fn is None:
            raise ValueError("unknown tool %r" % params.get("name"))
        try:
            out = fn(params.get("arguments") or {})
        except BridgeError as exc:
            return {"content": [_text(str(exc))], "isError": True}
        except Exception as exc:
            return {"content": [_text("%s: %s" % (type(exc).__name__, exc))], "isError": True}
        content, is_error = out if isinstance(out, tuple) else (out, False)
        return {"content": content, "isError": is_error}
    raise LookupError(method)


def main():
    stdin = open(sys.stdin.fileno(), "r", encoding="utf-8", newline="\n", closefd=False)
    stdout = open(sys.stdout.fileno(), "w", encoding="utf-8", newline="\n", closefd=False)
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if "id" not in msg:  # notification (e.g. notifications/initialized)
            continue
        try:
            reply = {"jsonrpc": "2.0", "id": msg["id"], "result": handle(msg)}
        except LookupError as exc:
            reply = {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": "method not found: %s" % exc}}
        except Exception as exc:
            reply = {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32603, "message": str(exc)}}
        stdout.write(json.dumps(reply) + "\n")
        stdout.flush()


if __name__ == "__main__":
    main()
