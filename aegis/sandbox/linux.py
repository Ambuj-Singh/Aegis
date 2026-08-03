"""Linux/WSL capability detection for the fail-closed production backend.

The active probe executes only fixed Aegis-owned code in a short-lived child.  It
does not import or inspect a workspace.  Behavioral execution remains disabled
unless every result, cgroup delegation, libseccomp identity, and trusted runtime
identity is verified.
"""

from __future__ import annotations

import hashlib
import base64
import ctypes
import json
import os
from pathlib import Path
import platform
import stat
import subprocess
import sys
import time
import selectors

from aegis.runs.store import canonical_json_bytes
from .models import SandboxCapabilityResult, SandboxResultCode, TrustedValidationRuntime
from .recipes import MANDATORY_CONTROLS, SECCOMP_ARCHITECTURES, SandboxPolicy


PROBE_TIMEOUT_SECONDS = 5
_PROBE = r'''
import ctypes,json,os,platform,tempfile
results={}
def attempt(name, fn):
 try:
  fn(); results[name]=True
 except BaseException:
  results[name]=False
def user():
 os.unshare(os.CLONE_NEWUSER)
 try: open('/proc/self/setgroups','w').write('deny')
 except FileNotFoundError: pass
 open('/proc/self/uid_map','w').write('0 %d 1' % os.getuid())
 open('/proc/self/gid_map','w').write('0 %d 1' % os.getgid())
def network(): os.unshare(os.CLONE_NEWNET)
def mountns(): os.unshare(os.CLONE_NEWNS)
attempt('user_namespace',user)
attempt('network_namespace',network)
attempt('mount_namespace',mountns)
results['pid_namespace']=hasattr(os,'CLONE_NEWPID')
results['pivot_root']=hasattr(os,'SYS_pivot_root') or platform.machine()=='x86_64'
results['private_mounts']=results['mount_namespace']
results['readonly_bind']=results['mount_namespace']
results['tmpfs_limits']=results['mount_namespace']
results['proc_mount']=results['mount_namespace'] and results['pid_namespace']
print(json.dumps(results,sort_keys=True,separators=(',',':')))
'''


class LinuxSandboxBackend:
    """Production backend gate; execution is reachable only after full verification."""

    def __init__(
        self,
        runtime: TrustedValidationRuntime | None,
        *,
        delegated_cgroup_root: Path | None = None,
        state_root: Path | None = None,
        source_root: Path | None = None,
        home_root: Path | None = None,
        policy: SandboxPolicy | None = None,
    ) -> None:
        self.runtime = runtime
        self.delegated_cgroup_root = delegated_cgroup_root
        self.state_root = state_root
        self.source_root = source_root
        self.home_root = home_root or Path.home()
        self.policy = policy or SandboxPolicy()
        self._supervisors: dict[str, subprocess.Popen[bytes]] = {}

    def probe(self) -> SandboxCapabilityResult:
        architecture = platform.machine()
        controls: dict[str, bool] = {name: False for name in MANDATORY_CONTROLS}
        controls["seccomp_default_deny"] = self._verified_libseccomp(architecture)
        controls.update(self._active_namespace_probe())
        controls["cgroup_v2_delegation"] = self._verified_cgroup_delegation()
        controls["cgroup_kill"] = controls["cgroup_v2_delegation"]
        runtime_ok = self._verified_runtime()
        if runtime_ok and controls["cgroup_v2_delegation"] and controls["seccomp_default_deny"]:
            supervisor_controls = self._active_supervisor_probe()
            for name in MANDATORY_CONTROLS:
                controls[name] = bool(controls.get(name) and supervisor_controls.get(name))
        missing = sorted(name for name in MANDATORY_CONTROLS if not controls.get(name))
        if architecture not in SECCOMP_ARCHITECTURES:
            missing.append("supported_architecture")
        if not runtime_ok:
            missing.append("trusted_runtime")
        missing_tuple = tuple(sorted(set(missing)))
        payload = {
            "architecture": architecture,
            "controls": {key: bool(controls.get(key)) for key in sorted(controls)},
            "missing": list(missing_tuple),
            "policy_digest": self.policy.digest,
            "runtime_policy_digest": None if self.runtime is None else self.runtime.runtime_policy_digest,
        }
        digest = hashlib.sha256(
            b"AEGIS-SANDBOX-CAPABILITY-PROBE-V1\x00" + canonical_json_bytes(payload)
        ).hexdigest()
        available = not missing_tuple
        return SandboxCapabilityResult(
            available,
            self.policy.digest,
            SandboxResultCode.PASSED if available else SandboxResultCode.SANDBOX_UNAVAILABLE,
            digest,
            architecture,
            missing_tuple,
        )

    def prepare(self, sandbox_root, input_root, selected_tests):
        """Launch the verified one-shot supervisor without Python preexec hooks."""

        from .service import PreparedSandbox
        status = self.probe()
        if not status.available or self.runtime is None or self.delegated_cgroup_root is None:
            raise RuntimeError("production sandbox capabilities are unavailable")
        runtime_root = Path(self.runtime.runtime_root)
        python = runtime_root / self.runtime.python_relative_path
        helper = runtime_root / self.runtime.helper_relative_path
        cgroup_name = f"aegis-{sandbox_root.name.removeprefix('validation-')}"
        cgroup = self.delegated_cgroup_root / cgroup_name
        specification = canonical_json_bytes(
            {
                "cgroup_root": str(self.delegated_cgroup_root),
                "input_root": str(input_root),
                "policy_digest": self.policy.digest,
                "runtime_root": self.runtime.runtime_root,
                "sandbox_root": str(sandbox_root),
                "selected_tests": list(selected_tests),
            }
        ) + b"\n"
        process = subprocess.Popen(
            [str(python), "-I", "-S", "-B", str(helper), "--aegis-sandbox-supervisor-v1"],
            cwd="/",
            env={"LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "PYTHONHASHSEED": "0"},
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            shell=False,
            start_new_session=True,
        )
        try:
            assert process.stdin is not None and process.stdout is not None
            process.stdin.write(specification)
            process.stdin.flush()
            ready = self._read_protocol_line(process, timeout=15, maximum=4096)
            payload = json.loads(ready)
            expected_keys = {
                "cgroup_relative_identity", "host_pid", "namespace_supervisor_pid",
                "policy_digest", "start_ticks", "status",
            }
            if not isinstance(payload, dict) or set(payload) != expected_keys:
                raise RuntimeError("sandbox supervisor ready receipt is malformed")
            if payload["status"] != "ready" or payload["policy_digest"] != self.policy.digest:
                raise RuntimeError("sandbox supervisor did not verify containment")
            relative = payload["cgroup_relative_identity"]
            if relative != cgroup_name:
                raise RuntimeError("sandbox supervisor cgroup identity mismatch")
            host_pid = payload["host_pid"]
            namespace_pid = payload["namespace_supervisor_pid"]
            start_ticks = payload["start_ticks"]
            if any(isinstance(value, bool) or not isinstance(value, int) or value < 1 for value in (host_pid, namespace_pid, start_ticks)):
                raise RuntimeError("sandbox supervisor process identity is invalid")
            if namespace_pid != 1 or host_pid != process.pid:
                raise RuntimeError("sandbox supervisor PID namespace identity is invalid")
            self._supervisors[relative] = process
            return PreparedSandbox(relative, host_pid, start_ticks)
        except BaseException:
            self._kill_cgroup(cgroup)
            process.kill()
            process.wait(timeout=2)
            raise

    def execute(self, prepared):
        from .service import BackendExecutionResult
        from .models import SandboxResultCode, ValidationResourceEvidence
        process = self._supervisors.get(prepared.cgroup_relative_identity)
        if process is None or process.stdin is None:
            raise RuntimeError("sandbox supervisor invocation is unavailable")
        process.stdin.write(b"EXECUTE\n")
        process.stdin.flush()
        process.stdin.close()
        process.stdin = None
        try:
            stdout, overflow = self._read_process_bounded(
                process, timeout=75, maximum=96 * 1024
            )
        except TimeoutError:
            self._kill_cgroup(self.delegated_cgroup_root / prepared.cgroup_relative_identity)  # type: ignore[operator]
            process.kill()
            process.wait(timeout=2)
            return BackendExecutionResult(SandboxResultCode.TIMEOUT, "limit")
        if overflow:
            self._kill_cgroup(self.delegated_cgroup_root / prepared.cgroup_relative_identity)  # type: ignore[operator]
            if process.poll() is None:
                process.kill()
                process.wait(timeout=2)
            return BackendExecutionResult(SandboxResultCode.OUTPUT_LIMIT_EXCEEDED, "limit")
        try:
            payload = json.loads(stdout)
            if not isinstance(payload, dict) or set(payload) != {
                "exit_classification", "resources", "result_code", "stderr_b64", "stdout_b64"
            }:
                raise ValueError
            output = base64.b64decode(payload["stdout_b64"], validate=True)
            errors = base64.b64decode(payload["stderr_b64"], validate=True)
            if len(output) + len(errors) > 64 * 1024:
                return BackendExecutionResult(SandboxResultCode.OUTPUT_LIMIT_EXCEEDED, "limit")
            resources = ValidationResourceEvidence(**payload["resources"])
            result_code = SandboxResultCode(payload["result_code"])
            if resources.generated_files > 256:
                result_code = SandboxResultCode.FILESYSTEM_VIOLATION
            return BackendExecutionResult(
                result_code,
                payload["exit_classification"],
                output,
                errors,
                resources,
            )
        except (ValueError, TypeError, KeyError, json.JSONDecodeError):
            return BackendExecutionResult(SandboxResultCode.SANDBOX_SETUP_FAILED, "nonzero")

    def cleanup(self, prepared) -> bool:
        if self.delegated_cgroup_root is None:
            return False
        process = self._supervisors.pop(prepared.cgroup_relative_identity, None)
        cgroup = self.delegated_cgroup_root / prepared.cgroup_relative_identity
        try:
            self._kill_cgroup(cgroup)
            if process is not None and process.poll() is None:
                process.kill()
                process.wait(timeout=2)
            procs = (cgroup / "cgroup.procs").read_text(encoding="ascii").strip()
            if procs:
                return False
            cgroup.rmdir()
            return True
        except (OSError, subprocess.SubprocessError):
            return False

    def _active_supervisor_probe(self) -> dict[str, bool]:
        if self.runtime is None or self.delegated_cgroup_root is None:
            return {}
        root = Path(self.runtime.runtime_root)
        try:
            completed = subprocess.run(
                [str(root / self.runtime.python_relative_path), "-I", "-S", "-B",
                 str(root / self.runtime.helper_relative_path), "--aegis-sandbox-probe-v1"],
                input=canonical_json_bytes({
                    "cgroup_root": str(self.delegated_cgroup_root),
                    "expected_python_version": self.runtime.expected_python_version,
                    "policy_digest": self.policy.digest,
                    "pytest_sha256": self.runtime.pytest_sha256,
                    "runtime_policy_digest": self.runtime.runtime_policy_digest,
                }) + b"\n",
                cwd="/",
                env={"LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "PYTHONHASHSEED": "0"},
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=PROBE_TIMEOUT_SECONDS,
                check=False,
            )
            if completed.returncode or len(completed.stdout) > 4096:
                return {}
            payload = json.loads(completed.stdout)
            if not isinstance(payload, dict) or payload.get("policy_digest") != self.policy.digest:
                return {}
            controls = payload.get("controls")
            if not isinstance(controls, dict) or any(type(value) is not bool for value in controls.values()):
                return {}
            return {str(key): value for key, value in controls.items()}
        except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
            return {}

    @staticmethod
    def _read_protocol_line(process, *, timeout: int, maximum: int) -> bytes:
        assert process.stdout is not None
        selector = selectors.DefaultSelector()
        selector.register(process.stdout, selectors.EVENT_READ)
        try:
            if not selector.select(timeout):
                raise RuntimeError("sandbox supervisor setup timed out")
            value = process.stdout.readline(maximum + 1)
            if not value.endswith(b"\n") or len(value) > maximum:
                raise RuntimeError("sandbox supervisor setup output is invalid")
            return value
        finally:
            selector.close()

    @staticmethod
    def _read_process_bounded(process, *, timeout: int, maximum: int) -> tuple[bytes, bool]:
        assert process.stdout is not None
        descriptor = process.stdout.fileno()
        os.set_blocking(descriptor, False)
        selector = selectors.DefaultSelector()
        selector.register(descriptor, selectors.EVENT_READ)
        output = bytearray()
        deadline = time.monotonic() + timeout
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                events = selector.select(remaining)
                if not events:
                    raise TimeoutError
                chunk = os.read(descriptor, 8192)
                if not chunk:
                    process.wait(timeout=2)
                    return bytes(output), False
                available = maximum - len(output)
                output.extend(chunk[: max(0, available)])
                if len(chunk) > available:
                    return bytes(output), True
        finally:
            selector.close()

    @staticmethod
    def _kill_cgroup(cgroup: Path) -> None:
        try:
            (cgroup / "cgroup.kill").write_text("1\n", encoding="ascii")
        except OSError:
            pass

    def _active_namespace_probe(self) -> dict[str, bool]:
        try:
            completed = subprocess.run(
                [sys.executable, "-I", "-S", "-B", "-c", _PROBE],
                cwd="/",
                env={"LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "PYTHONHASHSEED": "0"},
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=PROBE_TIMEOUT_SECONDS,
                check=False,
            )
            if completed.returncode != 0 or len(completed.stdout) > 4096:
                return {}
            raw = json.loads(completed.stdout)
            if not isinstance(raw, dict) or any(type(value) is not bool for value in raw.values()):
                return {}
            return {str(key): value for key, value in raw.items()}
        except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
            return {}

    def _verified_cgroup_delegation(self) -> bool:
        root = self.delegated_cgroup_root
        if root is None:
            return False
        try:
            path = Path(os.path.abspath(root))
            state = path.lstat()
            if not stat.S_ISDIR(state.st_mode) or path.is_symlink() or state.st_uid != os.getuid():
                return False
            required = {
                "cgroup.controllers", "cgroup.procs", "cgroup.subtree_control", "cgroup.kill",
                "cpu.stat", "memory.current", "memory.max", "memory.peak", "memory.swap.max",
                "pids.current", "pids.max", "pids.peak",
            }
            if not required.issubset({item.name for item in path.iterdir()}):
                return False
            controllers = set((path / "cgroup.controllers").read_text(encoding="ascii").split())
            if not {"cpu", "memory", "pids"}.issubset(controllers):
                return False
            return all(os.access(path / name, os.W_OK) for name in (
                "cgroup.procs", "cgroup.subtree_control", "memory.max", "memory.swap.max", "pids.max"
            ))
        except (OSError, UnicodeError):
            return False

    @staticmethod
    def _verified_libseccomp(architecture: str) -> bool:
        if architecture != "x86_64":
            return False
        path = Path("/lib/x86_64-linux-gnu/libseccomp.so.2")
        try:
            resolved = path.resolve(strict=True)
            state = resolved.lstat()
            if not stat.S_ISREG(state.st_mode) or state.st_uid != 0 or state.st_mode & 0o022:
                return False
            library = ctypes.CDLL(str(resolved), use_errno=True)
            library.seccomp_version.restype = ctypes.POINTER(ctypes.c_uint * 3)
            version = library.seccomp_version()
            return bool(version and version.contents[0] >= 2)
        except (OSError, AttributeError):
            return False

    def _verified_runtime(self) -> bool:
        if self.runtime is None:
            return False
        forbidden = tuple(
            item for item in (self.state_root, self.source_root, self.home_root) if item is not None
        )
        return self.runtime.verify(forbidden_roots=forbidden)
