"""Run git and gh commands that reach the network: a timeout, and a bounded retry of transient failures.

Shared by the scripts beside it; import it, do not run it.
"""

from __future__ import annotations

import os
import random
import re
import signal
import subprocess
import sys
import time
from typing import Callable

Runner = Callable[[list[str]], subprocess.CompletedProcess]

# Transient network faults worth another try; anything else fails fast. The last line is the Windows
# socket wording that gh prints.
TRANSIENT = re.compile(r"timed? ?out|connection (was |to \S+ )?(reset|refused|closed)|could not resolve host|"
                       r"error connecting to|failed to connect to|network is unreachable|: EOF\b|"
                       r"temporarily unavailable|(HTTP|error:) 50[0234]\b|TLS handshake|no such host|unexpected EOF|"
                       r"\b50[0234] (Bad Gateway|Internal Server Error|Service Unavailable|Gateway Timeout)|"
                       r"forcibly closed|actively refused|did not properly respond",
                       re.IGNORECASE)
# Never retried, whatever else the message says. Rate limits: gh exposes no Retry-After, and GitHub's
# limits outlast a short backoff. A refused certificate stays refused.
PERMANENT = re.compile(r"rate limit|\b429\b|certificate (problem|verif)|verify certificate|x509: ", re.IGNORECASE)
ATTEMPTS = 3
TIMEOUT_SECONDS = 120
# English messages for the classifier, and no credential prompt (terminal or Git Credential Manager)
# that would hang a headless session.
ENV = {**os.environ, "LC_ALL": "C", "LANG": "C", "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never",
       "GH_PROMPT_DISABLED": "1"}
USERINFO = re.compile(r"//[^@/\s]+@")


def redact(text: str) -> str:
    """Drop URL userinfo from tool output before it reaches a result or the log: it can hold a token."""
    return USERINFO.sub("//", text)


def kill_tree(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True)
    else:
        try:
            os.killpg(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass  # The group already exited (macOS reports a zombie-only group as EPERM); nothing is left to end.


def run(cmd: list[str], cwd: str | None = None) -> subprocess.CompletedProcess:
    """Run one command with a timeout that ends its whole process tree.

    git's helpers (git-remote-https, a credential manager) inherit the output pipes, so killing git
    alone would leave the read waiting on them.
    """
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, encoding="utf-8", errors="replace", env=ENV, cwd=cwd,
                                start_new_session=os.name != "nt")
    except OSError as exc:  # Missing from PATH, or not runnable: the caller handles both alike.
        return subprocess.CompletedProcess(cmd, 127, "", f"{cmd[0]} could not start: {exc}")
    try:
        out, err = proc.communicate(timeout=TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        kill_tree(proc.pid)
        try:
            proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            pass  # A process outside the tree still holds a pipe; the result is the timeout either way.
        return subprocess.CompletedProcess(cmd, 124, "", f"timed out after {TIMEOUT_SECONDS}s")
    except BaseException:  # Ctrl-C and the like: do not leave the child running unseen.
        kill_tree(proc.pid)
        raise
    return subprocess.CompletedProcess(cmd, proc.returncode, out, err)


def run_with_retry(runner: Runner, cmd: list[str], sleep: Callable[[float], None] = time.sleep) -> subprocess.CompletedProcess:
    """Run a read-only network command, retrying only transient failures with exponential backoff and jitter."""
    for attempt in range(1, ATTEMPTS + 1):
        proc = runner(cmd)
        stderr = proc.stderr or ""
        if (proc.returncode == 0 or attempt == ATTEMPTS
                or not TRANSIENT.search(stderr) or PERMANENT.search(stderr)):
            return proc
        delay = 2 ** attempt + random.uniform(0, 1)
        print(f"retry {attempt}/{ATTEMPTS - 1} in {delay:.1f}s: {' '.join(cmd)}: {redact(stderr.strip())}", file=sys.stderr)
        sleep(delay)
    raise AssertionError("unreachable")
