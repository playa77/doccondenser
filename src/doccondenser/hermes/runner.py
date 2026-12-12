"""HermesRunner: one `hermes chat -q` child session per analysis/research run.

Design §2.3 — the invocation is exactly ``chat -q <prompt> --quiet --yolo
--max-turns 200``; ``--yolo`` is per-invocation approval bypass (never a
config change) so the headless child cannot stall on an approval prompt.
Output lines stream to the caller for the UI log; the last lines are kept
as a failure tail. Cancel terminates the child's whole process group
(SIGTERM, 5s grace, SIGKILL) so no orphan survives.
"""

from __future__ import annotations

import os
import queue
import shutil
import signal
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from doccondenser.domain.errors import CancelledError, HermesRunError

MAX_TURNS = "200"
MAX_TAIL = 30
_POLL_SECONDS = 0.25
_KILL_GRACE_SECONDS = 5.0


@dataclass(frozen=True)
class HermesRunSpec:
    """One child run: the prompt, its slug, and the expected deliverable."""

    prompt: str
    slug: str
    label: str
    report_path: Path


@dataclass(frozen=True)
class HermesRunResult:
    ok: bool
    error: str = ""
    cancelled: bool = False
    tail: tuple[str, ...] = ()


class HermesRunner:
    """Spawns Hermes one-shot sessions and verifies their deliverable."""

    def __init__(self, command: str = "hermes") -> None:
        self._command = command

    def resolve(self) -> str:
        """Fail fast when the CLI is not usable — before any spawning."""
        command = self._command.strip()
        if not command:
            raise HermesRunError("Hermes CLI command is empty.")
        if os.sep in command:
            if os.path.isfile(command) and os.access(command, os.X_OK):
                return command
            raise HermesRunError(f"Hermes CLI not found at {command!r}.")
        found = shutil.which(command)
        if found is None:
            raise HermesRunError(
                f"Hermes CLI {command!r} not found on PATH — install Hermes "
                "Agent or set the Hermes CLI command in Settings."
            )
        return found

    def run(
        self,
        spec: HermesRunSpec,
        cancel_event: threading.Event,
        on_line: Callable[[str], None],
    ) -> HermesRunResult:
        """Run one child session; block until it exits or is cancelled."""
        command = self.resolve()
        argv = [
            command, "chat", "-q", spec.prompt,
            "--quiet", "--yolo", "--max-turns", MAX_TURNS,
        ]
        if cancel_event.is_set():
            raise CancelledError("Cancelled before Hermes launch.")

        try:
            process = subprocess.Popen(
                argv,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                start_new_session=True,  # own process group for clean kill
            )
        except OSError as exc:
            raise HermesRunError(f"Could not launch Hermes ({command!r}): {exc}") from exc

        lines: list[str] = []
        line_queue: queue.Queue[str | None] = queue.Queue()

        def reader() -> None:
            assert process.stdout is not None
            for line in process.stdout:
                line_queue.put(line.rstrip("\n"))
            line_queue.put(None)  # EOF sentinel

        threading.Thread(target=reader, daemon=True).start()

        stream_done = False
        while not stream_done:
            if cancel_event.is_set():
                self._kill(process)
                return HermesRunResult(
                    ok=False,
                    error="Cancelled — Hermes session terminated.",
                    cancelled=True,
                    tail=tuple(lines[-MAX_TAIL:]),
                )
            try:
                line = line_queue.get(timeout=_POLL_SECONDS)
            except queue.Empty:
                continue
            if line is None:
                stream_done = True
            else:
                lines.append(line)
                on_line(line)

        returncode = process.wait()
        tail = tuple(lines[-MAX_TAIL:])
        if returncode != 0:
            return HermesRunResult(
                ok=False,
                error=(
                    f"Hermes exited with code {returncode} ({spec.label}). "
                    "Last output lines are in the log; see `hermes sessions "
                    "browse` for the full session."
                ),
                tail=tail,
            )
        if not spec.report_path.is_file():
            return HermesRunResult(
                ok=False,
                error=(
                    f"No report at {spec.report_path} ({spec.label}). The run "
                    "may have failed midway — see `hermes sessions browse`."
                ),
                tail=tail,
            )
        return HermesRunResult(ok=True, tail=tail)

    @staticmethod
    def _kill(process: subprocess.Popen) -> None:
        """Terminate the child's whole process group; escalate to SIGKILL."""
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            process.wait(timeout=_KILL_GRACE_SECONDS)
            return
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            process.wait(timeout=_KILL_GRACE_SECONDS)
        except subprocess.TimeoutExpired:  # pragma: no cover - SIGKILL is final
            pass
