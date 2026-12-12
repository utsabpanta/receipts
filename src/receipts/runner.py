"""Run commands against a checkout: locally, or in a network-less container.

Repro tests are model-written code, so the environment they see is scrubbed of
anything that looks like a credential before they run.
"""

from __future__ import annotations

import contextlib
import os
import re
import shlex
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from .records import RunResult

_SECRET = re.compile(r"(TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|API_?KEY|PRIVATE|AUTH)", re.I)
_ALWAYS_DROP = {
    "ANTHROPIC_API_KEY",
    "GITHUB_TOKEN",
    "GH_TOKEN",
    "ACTIONS_RUNTIME_TOKEN",
    "ACTIONS_ID_TOKEN_REQUEST_TOKEN",
    "ACTIONS_ID_TOKEN_REQUEST_URL",
}

MAX_OUTPUT = 12_000


def scrubbed_env(worktree: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _ALWAYS_DROP and not _SECRET.search(k)}
    # Make the worktree's own sources win over an editable install of the main
    # checkout, otherwise "base" runs would silently import head code.
    paths = [str(worktree / "src"), str(worktree)]
    if env.get("PYTHONPATH"):
        paths.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(paths)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["CI"] = "1"
    env.setdefault("NO_COLOR", "1")
    if extra:
        env.update(extra)
    return env


def tail(text: str, limit: int = MAX_OUTPUT) -> str:
    if len(text) <= limit:
        return text
    return f"[... {len(text) - limit} earlier characters cut ...]\n" + text[-limit:]


@dataclass
class Sandbox:
    kind: str = "local"
    image: str = "python:3.12-slim"

    def run(self, command: str, cwd: Path, timeout: int) -> RunResult:
        if self.kind == "docker":
            argv = [
                "docker",
                "run",
                "--rm",
                "--network",
                "none",
                "--memory",
                "2g",
                "--pids-limit",
                "512",
                "-v",
                f"{cwd}:/work",
                "-w",
                "/work",
                "-e",
                "PYTHONPATH=/work/src:/work",
                "-e",
                "CI=1",
                self.image,
                "sh",
                "-c",
                command.replace(str(cwd), "/work"),
            ]
            return _exec(argv, cwd, timeout, shell=False, display=command)
        return _exec(command, cwd, timeout, shell=True, display=command)


def _exec(cmd: str | list[str], cwd: Path, timeout: int, *, shell: bool, display: str) -> RunResult:
    start = time.monotonic()
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        shell=shell,
        env=scrubbed_env(cwd),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        errors="replace",
        start_new_session=True,
    )
    timed_out = False
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        out, _ = proc.communicate()
        out = (out or "") + f"\n[receipts] killed after {timeout}s"
    return RunResult(
        command=display if isinstance(display, str) else shlex.join(display),
        exit_code=proc.returncode if not timed_out else 124,
        output=tail(out or ""),
        duration=round(time.monotonic() - start, 2),
        timed_out=timed_out,
    )
