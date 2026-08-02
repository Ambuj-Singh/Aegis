from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
from datetime import datetime, timezone
from typing import BinaryIO, Callable

from .models import (
    CommandClassification,
    ValidationCommandResult,
    ValidationLimits,
    ValidationRunResult,
)
from .policy import ValidationPolicy, ValidationPolicyError


class _BoundedCapture:
    def __init__(self, limit: int) -> None:
        self.limit = limit
        self.data = bytearray()
        self.truncated = False

    def drain(self, stream: BinaryIO) -> None:
        try:
            while True:
                chunk = stream.read(8_192)
                if not chunk:
                    return
                remaining = self.limit - len(self.data)
                if remaining > 0:
                    self.data.extend(chunk[:remaining])
                if len(chunk) > remaining:
                    self.truncated = True
        finally:
            stream.close()

    def text(self) -> str:
        return bytes(self.data).decode("utf-8", errors="replace")


class ValidationRunner:
    def __init__(
        self,
        policy: ValidationPolicy,
        limits: ValidationLimits | None = None,
        *,
        popen_factory: Callable = subprocess.Popen,
    ) -> None:
        self.policy = policy
        self.limits = limits or policy.limits
        self.popen_factory = popen_factory

    def run(
        self,
        classifications: tuple[CommandClassification, ...],
        *,
        continue_on_failure: bool = False,
    ) -> ValidationRunResult:
        results: list[ValidationCommandResult] = []
        stopped_at: int | None = None
        overall_failed = False

        for offset, classification in enumerate(classifications):
            if offset >= self.limits.max_commands:
                overall_failed = True
                results.append(
                    ValidationCommandResult(
                        command=classification.command,
                        classification="rejected",
                        status="rejected",
                        message=(
                            "Command exceeds the runner limit of "
                            f"{self.limits.max_commands}."
                        ),
                    )
                )
                if not continue_on_failure:
                    stopped_at = offset + 1
                    break
                continue
            if not classification.allowed:
                overall_failed = True
                results.append(
                    ValidationCommandResult(
                        command=classification.command,
                        classification="rejected",
                        status="rejected",
                        message=classification.reason,
                    )
                )
                if not continue_on_failure:
                    stopped_at = offset + 1
                    break
                continue

            result = self._run_allowed(classification)
            results.append(result)
            if result.status != "passed":
                overall_failed = True
                if not continue_on_failure:
                    stopped_at = offset + 1
                    break

        not_executed = (
            tuple(item.command for item in classifications[stopped_at:])
            if stopped_at is not None
            else ()
        )
        status = "failed" if overall_failed else "passed"
        if not classifications:
            status = "skipped"
        return ValidationRunResult(status, tuple(results), not_executed)

    def _run_allowed(
        self,
        classification: CommandClassification,
    ) -> ValidationCommandResult:
        try:
            executable = self.policy.revalidate(classification)
        except ValidationPolicyError as exc:
            return ValidationCommandResult(
                command=classification.command,
                classification="allowed",
                status="rejected",
                message=str(exc),
            )

        argv = [str(executable), *classification.argv[1:]]
        actual_argv = tuple(argv)
        started_at = datetime.now(timezone.utc).isoformat()
        started = time.monotonic()
        process = None
        try:
            process = self.popen_factory(
                argv,
                cwd=self.policy.root,
                env=dict(self.policy.environment),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                shell=False,
                **self._process_group_options(),
            )
        except OSError as exc:
            return ValidationCommandResult(
                command=classification.command,
                classification="allowed",
                status="launch_failed",
                started_at_utc=started_at,
                duration_seconds=time.monotonic() - started,
                message=str(exc),
                resolved_executable=str(executable),
                actual_argv=actual_argv,
            )

        if process.stdout is None or process.stderr is None:
            self._terminate_process_group(process)
            return ValidationCommandResult(
                command=classification.command,
                classification="allowed",
                status="launch_failed",
                started_at_utc=started_at,
                duration_seconds=time.monotonic() - started,
                message="Validation process did not expose output pipes.",
                resolved_executable=str(executable),
                actual_argv=actual_argv,
            )

        stdout_capture = _BoundedCapture(self.limits.max_output_bytes)
        stderr_capture = _BoundedCapture(self.limits.max_output_bytes)
        threads = (
            threading.Thread(
                target=stdout_capture.drain,
                args=(process.stdout,),
                daemon=True,
            ),
            threading.Thread(
                target=stderr_capture.drain,
                args=(process.stderr,),
                daemon=True,
            ),
        )
        for thread in threads:
            thread.start()

        timed_out = False
        lingering_children = False
        try:
            process.wait(timeout=self.limits.timeout_seconds)
        except subprocess.TimeoutExpired:
            timed_out = True
            self._terminate_process_group(process)

        for thread in threads:
            thread.join(timeout=1.0)
        if any(thread.is_alive() for thread in threads):
            lingering_children = True
            self._terminate_process_group(process)
            for thread in threads:
                thread.join(timeout=1.0)

        duration = time.monotonic() - started
        exit_code = process.poll()
        if timed_out:
            status = "timed_out"
            message = (
                f"Command exceeded {self.limits.timeout_seconds} seconds; "
                "its process group was terminated."
            )
        elif lingering_children:
            status = "failed"
            message = "Child processes outlived the command and were terminated."
        elif exit_code == 0:
            status = "passed"
            message = "Command completed successfully."
        else:
            status = "failed"
            message = f"Command exited with code {exit_code}."
        return ValidationCommandResult(
            command=classification.command,
            classification="allowed",
            status=status,
            started_at_utc=started_at,
            duration_seconds=duration,
            exit_code=exit_code,
            timed_out=timed_out,
            stdout=stdout_capture.text(),
            stderr=stderr_capture.text(),
            stdout_truncated=stdout_capture.truncated,
            stderr_truncated=stderr_capture.truncated,
            message=message,
            resolved_executable=str(executable),
            actual_argv=actual_argv,
        )

    @staticmethod
    def _process_group_options() -> dict[str, object]:
        if os.name == "posix":
            return {"start_new_session": True}
        creation_flag = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        return {"creationflags": creation_flag} if creation_flag else {}

    @staticmethod
    def _terminate_process_group(process) -> None:
        if os.name == "posix":
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass
            try:
                process.wait(timeout=0.2)
            except subprocess.TimeoutExpired:
                pass
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            try:
                process.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                pass
            return
        try:
            process.terminate()
            process.wait(timeout=0.5)
        except (OSError, subprocess.TimeoutExpired):
            try:
                process.kill()
                process.wait(timeout=1.0)
            except (OSError, subprocess.TimeoutExpired):
                pass
