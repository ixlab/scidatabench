"""Run the task agent's code in a process that can see only its own phase.

The harness has to read the scenario files, the gold snapshots and the
results tree, so anything it runs in its own process, or spawns from it,
shares that view. The audit hook in tools.py covered Python-level file access
by in-process agent code only: `run_bash`, `os.system` and C-level readers
such as pyarrow went past it, and in the paper's runs an agent read scenario
files and other runs' records through `run_bash`.

So the task agent's `run_python` and `run_bash` now run in a child process
(harness/_agent_server.py), one per phase. Inside the run_eval sandbox the
child is started in its own bwrap mount namespace where the sealed root, the
repository and HOME are empty except for

    the Python environment           read-only
    the scenario's CACHE_ROOT        read-only     phases 3 and 4
    the phase's agent directory      read-write    phases 3 and 4

at the same paths the requests name. Whatever the agent runs, there is
nothing else to read. Its PID namespace is separate, the network is shared
(cut with --unshare-net for the offline ablation), and its environment holds
only the platform credentials and the basics a Python process needs; the
model's API keys are not passed.

Without the sandbox (--no-sandbox, or bwrap missing) the child is a plain
process with the same protocol and no mount isolation.
"""
from __future__ import annotations

import atexit
import json
import os
import pathlib
import shutil
import subprocess
import sys

_REPO = pathlib.Path(__file__).resolve().parent.parent
_SERVER = pathlib.Path(__file__).with_name("_agent_server.py")
_SANDBOX_FLAG = "SCIDATABENCH_SANDBOXED"

# Harness source refused to agent code when there is no sandbox to hide it.
_HARNESS_DIRS = tuple(str(_REPO / d) + os.sep
                      for d in ("harness", "grading", "executor", "scripts"))

# What a Python process and the platform clients need from the environment.
_PASS_ENV = (
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "TERM",
    "LANG", "LANGUAGE", "LC_ALL", "LC_CTYPE", "TZ",
    "LD_LIBRARY_PATH", "CONDA_PREFIX", "CONDA_DEFAULT_ENV",
    "http_proxy", "https_proxy", "no_proxy",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
    "PROJ_LIB", "PROJ_DATA", "GDAL_DATA",
    "OMP_NUM_THREADS", "MKL_NUM_THREADS", "OPENBLAS_NUM_THREADS",
    "PYTHONDONTWRITEBYTECODE", "HDF5_USE_FILE_LOCKING",
)


def sandboxed() -> bool:
    """True inside the run_eval sandbox, where the child gets its own mounts."""
    return os.environ.get(_SANDBOX_FLAG) == "1" and shutil.which("bwrap") is not None


def _bwrap_prefix(cache_root: str | None, agent_dir: str | None,
                  offline: bool) -> list[str]:
    sealed = os.environ.get("SCIDATABENCH_SEALED_ROOT") or ""
    home = pathlib.Path.home()
    env_binds = {pathlib.Path(sys.prefix).resolve(),
                 pathlib.Path(sys.base_prefix).resolve()}
    if (home / ".conda").is_dir():
        env_binds.add(home / ".conda")
    env_binds = sorted(str(p) for p in env_binds if str(p).startswith(str(home)))

    argv = [shutil.which("bwrap"),
            "--ro-bind", "/", "/",
            "--dev", "/dev",
            "--proc", "/proc",
            "--tmpfs", "/tmp"]
    if sealed:
        argv += ["--tmpfs", sealed]        # scenarios, gold, results, skills
    argv += ["--tmpfs", str(home)]         # a fresh, writable HOME
    for p in env_binds:
        argv += ["--ro-bind", p, p]
    argv += ["--tmpfs", str(_REPO)]        # harness source and masked data
    # Bind sources resolve in this (the harness's) namespace, so the paths the
    # requests name are reachable again at exactly those paths.
    if cache_root:
        argv += ["--ro-bind", cache_root, cache_root]
    if agent_dir:
        argv += ["--bind", agent_dir, agent_dir]
    argv += ["--chdir", cache_root or "/tmp",
             "--unshare-pid", "--new-session", "--die-with-parent",
             "--unshare-net" if offline else "--share-net",
             "--"]
    return argv


_LIVE: set = set()


@atexit.register
def _close_all() -> None:
    for p in list(_LIVE):
        p.close()


class AgentProcess:
    """One phase's REPL and shell, in a child process."""

    def __init__(self, *, cache_root: str | None = None,
                 agent_dir: str | None = None, offline: bool = False,
                 cred_vars: tuple[str, ...] = (),
                 extra_env: tuple[str, ...] = ()):
        self.cache_root = cache_root
        self.agent_dir = agent_dir
        self.offline = offline
        self.cred_vars = tuple(cred_vars)
        self.env_vars = _PASS_ENV + self.cred_vars + tuple(extra_env)
        self.sandboxed = sandboxed()
        self.proc: subprocess.Popen | None = None

    # -- lifecycle ---------------------------------------------------------
    def _argv(self) -> list[str]:
        cfg = {"cache_root": self.cache_root, "offline": self.offline,
               "cred_vars": list(self.cred_vars),
               "blocked_prefixes": [] if self.sandboxed else list(_HARNESS_DIRS)}
        py = [sys.executable, "-P", "-c", _SERVER.read_text(), json.dumps(cfg)]
        if not self.sandboxed:
            return py
        return _bwrap_prefix(self.cache_root, self.agent_dir, self.offline) + py

    def start(self) -> None:
        env = {k: os.environ[k] for k in self.env_vars if k in os.environ}
        cwd = None
        if not self.sandboxed and self.cache_root and os.path.isdir(self.cache_root):
            cwd = self.cache_root
        self.proc = subprocess.Popen(
            self._argv(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, env=env, cwd=cwd,
            text=True, encoding="utf-8", bufsize=1)
        _LIVE.add(self)
        try:
            line = self.proc.stdout.readline()
        except BaseException:
            self.close()            # e.g. the scenario budget fired mid-start
            raise
        if not line or not json.loads(line).get("ready"):
            code = self.proc.poll()
            self.close()
            raise RuntimeError(f"agent process did not start (exit code {code})")

    def close(self) -> None:
        p, self.proc = self.proc, None
        _LIVE.discard(self)
        if p is None:
            return
        try:
            if p.stdin:
                p.stdin.close()
            p.wait(timeout=5)
        except Exception:
            p.kill()
            try:
                p.wait(timeout=5)
            except Exception:
                pass

    # -- requests ----------------------------------------------------------
    def _request(self, payload: dict, crashed: dict) -> str:
        if self.proc is None or self.proc.poll() is not None:
            self.close()
            try:
                self.start()
            except Exception as e:
                return json.dumps(dict(crashed, error=f"agent process unavailable: {e}"))
        try:
            self.proc.stdin.write(json.dumps(payload) + "\n")
            self.proc.stdin.flush()
            line = self.proc.stdout.readline()
        except OSError:
            line = ""
        except BaseException:
            # The scenario budget (SIGALRM in run_eval) lands here while the
            # child is busy: stop the child, then let the timeout propagate.
            self.close()
            raise
        if not line:
            code = self.proc.poll() if self.proc else None
            self.close()
            msg = (f"the agent's process ended unexpectedly (exit code {code}); "
                   f"the next call starts a new one with a fresh namespace")
            return json.dumps(dict(crashed, error=msg))
        return json.loads(line)["result"]

    def python(self, code: str) -> str:
        return self._request({"op": "python", "code": code},
                             {"stdout": "", "last_expression": None})

    def bash(self, command: str, timeout_s: int = 60) -> str:
        return self._request({"op": "bash", "command": command,
                              "timeout_s": timeout_s}, {})
