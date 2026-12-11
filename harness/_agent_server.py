"""Child process that runs the task agent's code (see harness/agent_process.py).

Started as `python -P -c <this file's source> <config JSON>`. It imports
nothing from the repository, which the sandbox hides from it.

One JSON request per line in, one JSON line out:

    {"op": "python", "code": ...}                      -> {"result": <str>}
    {"op": "bash", "command": ..., "timeout_s": ...}   -> {"result": <str>}

`result` is the same JSON string the in-process `run_python` / `run_bash`
returned. The protocol uses private copies of fds 0 and 1; the originals are
pointed at /dev/null so nothing the agent's code reads or writes at the C
level can corrupt it.
"""
import contextlib
import io
import json
import math
import os
import pathlib
import subprocess
import sys
import textwrap
import traceback

_CFG = json.loads(sys.argv[1]) if len(sys.argv) > 1 else {}

_OUT_CAP = 20_000          # run_python stdout, run_bash stdout / stderr
_REPR_CAP = 5_000          # run_python last-expression repr
_BASH_TIMEOUT_DEFAULT = 60
_BASH_TIMEOUT_MAX = 120


def _scrub_nan(obj):
    """NaN / inf -> None, recursively: Gemini's tool transport rejects them."""
    if isinstance(obj, float):
        return None if (math.isnan(obj) or math.isinf(obj)) else obj
    if isinstance(obj, dict):
        return {k: _scrub_nan(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_scrub_nan(v) for v in obj]
    if isinstance(obj, tuple):
        return tuple(_scrub_nan(v) for v in obj)
    return obj


def _dumps(obj) -> str:
    return json.dumps(_scrub_nan(obj), default=str, allow_nan=False)


# ---------------------------------------------------------------------------
# Audit hook. Under the sandbox there is nothing to protect in this process's
# view, so it matters only without one (--no-sandbox): it refuses the harness
# source, as the in-process hook did, and it implements the offline ablation
# (the sandbox additionally cuts the network with --unshare-net).
# ---------------------------------------------------------------------------

_in_agent_code = False
_OFFLINE = bool(_CFG.get("offline"))
_BLOCKED = tuple(_CFG.get("blocked_prefixes") or ())
_NETWORK_EVENTS = frozenset({"socket.connect", "socket.getaddrinfo",
                             "socket.gethostbyname", "urllib.Request"})


class SealedPathError(PermissionError):
    """Agent code tried to read the evaluation harness."""


class OfflineError(PermissionError):
    """Agent code tried to reach the network while the offline ablation is on."""


def _audit(event, args):
    if not _in_agent_code:
        return
    if _OFFLINE and event in _NETWORK_EVENTS:
        raise OfflineError(
            "network access is disabled in this condition; answer from what "
            "you already know and from local package introspection only")
    if not _BLOCKED:
        return
    if event in ("open", "os.listdir", "os.scandir", "os.stat", "os.rename",
                 "shutil.copyfile", "pathlib.Path.glob", "glob.glob"):
        probe = args[0] if args else ""
    elif event in ("subprocess.Popen", "os.exec", "os.posix_spawn"):
        probe = repr(args)
    else:
        return
    try:
        text = probe if isinstance(probe, str) else (
            os.fsdecode(probe) if isinstance(probe, (bytes, os.PathLike)) else repr(probe))
    except Exception:
        return
    if text and not text.startswith(os.sep):
        try:
            text = os.path.abspath(text)
        except Exception:
            pass
    if text.startswith(_BLOCKED):
        raise SealedPathError(
            "the evaluation harness source is not readable from agent code; "
            "work from the request and the platform's own API instead")


sys.addaudithook(_audit)


# ---------------------------------------------------------------------------
# run_python
# ---------------------------------------------------------------------------

def _prime(ns: dict) -> None:
    """The REPL's standard bindings (same names as before the split)."""
    import glob as _glob
    import zipfile as _zipfile
    import numpy as _np
    import pandas as _pd
    try:
        import polars as _pl
    except Exception:
        _pl = None
    ns.clear()
    ns.update({
        "__builtins__": __builtins__,
        "pd": _pd, "pandas": _pd,
        "np": _np, "numpy": _np,
        "pl": _pl, "polars": _pl,
        "zipfile": _zipfile,
        "Path": pathlib.Path,
        "glob": _glob,
        "os": os,
        "io": io,
        "CACHE_ROOT": _CFG.get("cache_root"),
    })
    for var in _CFG.get("cred_vars") or ():
        ns[var] = os.environ.get(var)


def _python_exec(code: str, ns: dict) -> str:
    global _in_agent_code
    stdout = io.StringIO()
    result = None
    err = None
    stripped = textwrap.dedent(code).strip("\n")
    try:
        compile(stripped, "<agent>", "exec")
    except SyntaxError as e:
        return _dumps({"error": f"SyntaxError: {e}"})

    lines = stripped.split("\n")
    tail_expr = None
    if lines:
        last = lines[-1]
        try:
            compile(last, "<agent>", "eval")
            tail_expr = last
            exec_body = "\n".join(lines[:-1])
        except SyntaxError:
            exec_body = stripped
    else:
        exec_body = stripped

    try:
        with contextlib.redirect_stdout(stdout):
            _in_agent_code = True
            if exec_body.strip():
                exec(compile(exec_body, "<agent-exec>", "exec"), ns)
            if tail_expr:
                result = eval(compile(tail_expr, "<agent-eval>", "eval"), ns)
    except (Exception, SystemExit) as e:
        # SystemExit too: in its own process, `sys.exit()` would otherwise end
        # the REPL instead of reporting an error to the agent.
        err = f"{type(e).__name__}: {e}\n{traceback.format_exc(limit=4)}"
    finally:
        _in_agent_code = False

    out_text = stdout.getvalue()
    if len(out_text) > _OUT_CAP:
        out_text = out_text[:_OUT_CAP] + "\n...[truncated]..."
    repr_text = None
    if result is not None:
        try:
            repr_text = repr(result)
        except Exception as e:
            repr_text = f"<repr failed: {e}>"
        if repr_text and len(repr_text) > _REPR_CAP:
            repr_text = repr_text[:_REPR_CAP] + " ...[truncated]"
    return _dumps({"stdout": out_text, "last_expression": repr_text, "error": err})


# ---------------------------------------------------------------------------
# run_bash
# ---------------------------------------------------------------------------

def _bash_exec(command: str, timeout_s) -> str:
    t = max(1, min(int(timeout_s or _BASH_TIMEOUT_DEFAULT), _BASH_TIMEOUT_MAX))
    cwd = _CFG.get("cache_root") or None
    if cwd and not os.path.isdir(cwd):
        cwd = None
    timed_out = False
    try:
        proc = subprocess.run(["bash", "-c", command], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=t, cwd=cwd)
        out, err, rc = proc.stdout, proc.stderr, proc.returncode
    except subprocess.TimeoutExpired as e:
        timed_out = True
        out = e.stdout.decode("utf-8", "replace") if isinstance(e.stdout, bytes) \
            else (e.stdout or "")
        err = e.stderr.decode("utf-8", "replace") if isinstance(e.stderr, bytes) \
            else (e.stderr or "")
        rc = -1
    except FileNotFoundError as e:
        return _dumps({"error": f"bash not available: {e}"})
    if len(out) > _OUT_CAP:
        out = out[:_OUT_CAP] + "\n...[truncated]..."
    if len(err) > _OUT_CAP:
        err = err[:_OUT_CAP] + "\n...[truncated]..."
    return _dumps({"stdout": out, "stderr": err, "returncode": rc,
                   "timed_out": timed_out, "cwd": cwd})


# ---------------------------------------------------------------------------
# Request loop
# ---------------------------------------------------------------------------

def main() -> None:
    proto_in = os.fdopen(os.dup(0), "r", encoding="utf-8", newline="\n")
    proto_out = os.fdopen(os.dup(1), "w", encoding="utf-8", newline="\n")
    null = os.open(os.devnull, os.O_RDWR)
    os.dup2(null, 0)
    os.dup2(null, 1)

    ns: dict = {}
    _prime(ns)
    proto_out.write(json.dumps({"ready": True}) + "\n")
    proto_out.flush()
    for line in proto_in:
        try:
            req = json.loads(line)
            op = req.get("op")
            if op == "python":
                res = _python_exec(req.get("code") or "", ns)
            elif op == "bash":
                res = _bash_exec(req.get("command") or "", req.get("timeout_s"))
            else:
                res = _dumps({"error": f"unknown request {op!r}"})
        except Exception as e:
            res = _dumps({"error": f"{type(e).__name__}: {e}"})
        proto_out.write(json.dumps({"result": res}) + "\n")
        proto_out.flush()


if __name__ == "__main__":      # `python -c <source>` runs it as __main__
    main()
