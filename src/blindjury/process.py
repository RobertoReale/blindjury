"""Start a program, follow it, and stop it together with everything it started."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any


class Process:
    """A running agent. Output goes straight to files, so nothing is lost or truncated."""

    def __init__(self, argv: list[str], cwd: Path, env: dict[str, str], stdin: Path | None, logs: Path) -> None:
        self.started = time.monotonic()
        self.stdout_path, self.stderr_path = logs / "stdout.log", logs / "stderr.log"
        options: dict[str, Any] = {}
        if sys.platform == "win32":
            options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            options["start_new_session"] = True
        with (
            open(stdin or os.devnull, "rb") as source,
            open(self.stdout_path, "wb") as out,
            open(self.stderr_path, "wb") as err,
        ):
            self._popen = subprocess.Popen(
                argv, cwd=cwd, env=env, stdin=source, stdout=out, stderr=err, **options
            )

    @property
    def seconds(self) -> float:
        return time.monotonic() - self.started

    def poll(self) -> int | None:
        return self._popen.poll()

    def output(self) -> tuple[str, str]:
        return (
            self.stdout_path.read_text(encoding="utf-8", errors="replace"),
            self.stderr_path.read_text(encoding="utf-8", errors="replace"),
        )

    def stop(self) -> None:
        """End the whole process tree: agents start shells, tests and servers of their own."""
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/PID", str(self._popen.pid), "/T", "/F"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
            )
        else:
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(self._popen.pid, sig)
                except (ProcessLookupError, PermissionError):
                    # macOS answers EPERM, not ESRCH, when only zombies are left in the group:
                    # the program ended just as it was being stopped.
                    break
                try:
                    self._popen.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    continue
        try:
            self._popen.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self._popen.kill()
