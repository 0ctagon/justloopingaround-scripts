"""Studio's action buttons: the ``datafactory`` commands, run as subprocesses.

Each one prints exactly what it prints in a terminal (colors included); the overview's log panel
shows that output while it comes. One action runs at a time (two builds must not write
``out/db.json`` together). A crash of the command can't take studio down, and a page closed
meanwhile doesn't stop it: the job keeps its output for the next look.
"""

from __future__ import annotations

import datetime as dt
import os
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

# button -> arguments of the datafactory command it runs
ACTIONS: dict[str, tuple[str, ...]] = {
    "check": ("check",),
    "build": ("build",),
    "deploy": ("deploy",),
    "uploaded": ("deploy", "--uploaded"),  # after the FTP upload, behind a confirmation
    "backup": ("backup",),
    "plots": ("plots",),
}
WIDTH = "80"  # columns the commands draw their ━━ rules to


def cli_command(args: tuple[str, ...]) -> list[str]:
    """The datafactory command line, with the Python running studio."""
    return [sys.executable, "-m", "datafactory", *args]


class Busy(Exception):
    """Another action is still running (its name)."""


@dataclass
class Job:
    id: str
    name: str
    command: str  # as typed in a terminal: "datafactory deploy --uploaded"
    started: dt.datetime
    lines: list[str] = field(default_factory=list)
    exit: int | None = None  # set last, once every line is in
    seconds: float | None = None

    def view(self, since: int = 0) -> dict:
        """The job as JSON, with its output lines from ``since`` on."""
        code = self.exit  # read first: when it is set, every line is already there
        lines = self.lines[max(since, 0):]
        return {"id": self.id, "name": self.name, "command": self.command,
                "started": self.started.isoformat(timespec="seconds"), "count": max(since, 0) + len(lines),
                "lines": lines, "exit": code, "seconds": self.seconds}


class Actions:
    """Runs one action at a time in ``cwd``. ``command`` turns ACTIONS arguments into a command
    line (tests give a harmless one); ``on_end(job)`` runs when a job has ended."""

    def __init__(self, cwd: Path, command: Callable[[tuple[str, ...]], list[str]] = cli_command,
                 on_end: Callable[[Job], None] | None = None):
        self.cwd = cwd
        self.command = command
        self.on_end = on_end
        self.job: Job | None = None  # the running or last job
        self._lock = threading.Lock()

    def start(self, name: str) -> Job:
        """Start an action. KeyError for an unknown one, Busy while another runs."""
        args = ACTIONS[name]
        now = dt.datetime.now()
        with self._lock:
            if self.job and self.job.exit is None:
                raise Busy(self.job.name)
            job = Job(f"{now:%Y%m%d-%H%M%S-%f}", name, " ".join(("datafactory", *args)), now)
            self.job = job
        env = {**os.environ, "FORCE_COLOR": "1", "COLUMNS": WIDTH, "PYTHONUNBUFFERED": "1"}
        env.pop("NO_COLOR", None)
        try:
            proc = subprocess.Popen(self.command(args), cwd=self.cwd, env=env, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                    encoding="utf-8", errors="replace")
        except OSError as e:
            job.lines.append(f"could not start {job.command}: {e}")
            self._end(job, 127, time.monotonic())
            return job
        threading.Thread(target=self._follow, args=(job, proc, time.monotonic()), daemon=True).start()
        return job

    def _follow(self, job: Job, proc: subprocess.Popen, t0: float) -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            job.lines.append(line.rstrip("\n"))
        self._end(job, proc.wait(), t0)

    def _end(self, job: Job, code: int, t0: float) -> None:
        job.seconds = round(time.monotonic() - t0, 1)
        job.exit = code
        if self.on_end:
            self.on_end(job)

    def wait(self, timeout: float = 30) -> Job | None:
        """The last job once it has ended (tests)."""
        end = time.monotonic() + timeout
        while self.job and self.job.exit is None and time.monotonic() < end:
            time.sleep(0.02)
        return self.job
