"""Immutable behavioral-validation policy and recipe definitions."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib

from aegis.runs.store import canonical_json_bytes

from .models import (
    MAX_COLLECTED_TESTS,
    MAX_COLLECTION_OUTPUT_BYTES,
    MAX_COLLECTION_SECONDS,
    MAX_CPU_SECONDS,
    MAX_DIAGNOSTIC_BYTES,
    MAX_FIXTURE_BYTES,
    MAX_GENERATED_FILE_BYTES,
    MAX_GENERATED_FILES,
    MAX_IMPORTED_PROJECT_FILES,
    MAX_INPUT_PATHS,
    MAX_MEMORY_BYTES,
    MAX_OPEN_FILES,
    MAX_OUTPUT_BYTES,
    MAX_PROCESSES,
    MAX_PROJECTED_BYTES,
    MAX_PROJECTED_DIRECTORIES,
    MAX_PROJECTED_FILES,
    MAX_RECEIPT_PATHS,
    MAX_SELECTED_TEST_FILES,
    MAX_WALL_SECONDS,
    MAX_WRITABLE_BYTES,
    PYTEST_RECIPE_ID,
    PYTEST_RECIPE_VERSION,
    SANDBOX_POLICY_VERSION,
)


SECCOMP_ARCHITECTURES = ("x86_64",)
SECCOMP_STRATEGY = "libseccomp_default_deny_allowlist_v1"
SECCOMP_ALLOWED_SYSCALLS_X86_64 = tuple(sorted({
    "accept", "accept4", "access", "arch_prctl", "bind", "brk", "chdir",
    "chmod", "clock_gettime", "clock_nanosleep", "clone", "close", "connect",
    "dup", "dup2", "dup3", "epoll_create1", "epoll_ctl", "epoll_pwait",
    "epoll_wait", "execve", "exit", "exit_group", "faccessat2", "fchdir",
    "fcntl", "fdatasync", "flock", "fork", "fstat", "fsync", "ftruncate",
    "futex", "getcwd", "getdents64", "getegid", "geteuid", "getgid",
    "getpeername", "getpid", "getppid", "getrandom", "getresgid", "getresuid",
    "getrlimit", "getrusage", "getsockname", "getsockopt", "gettid", "getuid",
    "ioctl", "kill", "linkat", "listen", "lseek", "madvise", "memfd_create",
    "mincore", "mkdirat", "mmap", "mprotect", "mremap", "msync", "munmap",
    "nanosleep", "newfstatat", "openat", "pipe2", "poll", "ppoll", "prlimit64",
    "read", "readlinkat", "readv", "recvfrom", "recvmsg", "renameat2", "rseq",
    "rt_sigaction", "rt_sigprocmask", "rt_sigreturn", "sched_getaffinity",
    "sched_yield", "select", "sendmsg", "sendto", "set_robust_list",
    "set_tid_address", "setsockopt", "shutdown", "sigaltstack", "socket",
    "socketpair", "statx", "sysinfo", "tgkill", "times", "truncate", "umask",
    "uname", "unlinkat", "vfork", "wait4", "waitid", "write", "writev",
}))
SECCOMP_CONSTRAINED_RULES_X86_64 = (
    "clone:deny_new_namespace_flags",
    "socket:allow_af_unix_af_inet_af_inet6_only",
    "openat:filesystem_policy_still_authoritative",
)
MANDATORY_CONTROLS = (
    "cgroup_kill",
    "cgroup_v2_delegation",
    "mount_namespace",
    "network_namespace",
    "pid_namespace",
    "pivot_root",
    "private_mounts",
    "readonly_bind",
    "seccomp_default_deny",
    "tmpfs_limits",
    "trusted_pytest_identity",
    "trusted_python_version",
    "trusted_runtime_readonly",
    "user_namespace",
)


@dataclass(frozen=True, slots=True)
class SandboxPolicy:
    version: int = SANDBOX_POLICY_VERSION
    maximum_wall_seconds: int = MAX_WALL_SECONDS
    maximum_cpu_seconds: int = MAX_CPU_SECONDS
    maximum_memory_bytes: int = MAX_MEMORY_BYTES
    maximum_processes: int = MAX_PROCESSES
    maximum_open_files: int = MAX_OPEN_FILES
    maximum_output_bytes: int = MAX_OUTPUT_BYTES
    maximum_writable_bytes: int = MAX_WRITABLE_BYTES

    def __post_init__(self) -> None:
        if (
            self.version,
            self.maximum_wall_seconds,
            self.maximum_cpu_seconds,
            self.maximum_memory_bytes,
            self.maximum_processes,
            self.maximum_open_files,
            self.maximum_output_bytes,
            self.maximum_writable_bytes,
        ) != (
            SANDBOX_POLICY_VERSION,
            MAX_WALL_SECONDS,
            MAX_CPU_SECONDS,
            MAX_MEMORY_BYTES,
            MAX_PROCESSES,
            MAX_OPEN_FILES,
            MAX_OUTPUT_BYTES,
            MAX_WRITABLE_BYTES,
        ):
            raise ValueError("sandbox policy limits are immutable in version 1")

    @property
    def digest(self) -> str:
        return hashlib.sha256(
            b"AEGIS-SANDBOX-POLICY-V1\x00"
            + canonical_json_bytes(
                {
                    "mandatory_controls": list(MANDATORY_CONTROLS),
                    "maximum_cpu_seconds": self.maximum_cpu_seconds,
                    "maximum_memory_bytes": self.maximum_memory_bytes,
                    "maximum_open_files": self.maximum_open_files,
                    "maximum_output_bytes": self.maximum_output_bytes,
                    "maximum_processes": self.maximum_processes,
                    "maximum_wall_seconds": self.maximum_wall_seconds,
                    "maximum_writable_bytes": self.maximum_writable_bytes,
                    "seccomp_architectures": list(SECCOMP_ARCHITECTURES),
                    "seccomp_allowed_syscalls_x86_64": list(SECCOMP_ALLOWED_SYSCALLS_X86_64),
                    "seccomp_constrained_rules_x86_64": list(SECCOMP_CONSTRAINED_RULES_X86_64),
                    "seccomp_strategy": SECCOMP_STRATEGY,
                    "version": self.version,
                }
            )
        ).hexdigest()


@dataclass(frozen=True, slots=True)
class PytestExplicitRecipe:
    recipe_id: str = PYTEST_RECIPE_ID
    version: int = PYTEST_RECIPE_VERSION
    permit_conftest: bool = True

    def __post_init__(self) -> None:
        if self.recipe_id != PYTEST_RECIPE_ID or self.version != PYTEST_RECIPE_VERSION:
            raise ValueError("pytest recipe identity is immutable")
        if self.permit_conftest is not True:
            raise ValueError("pytest recipe conftest policy is immutable")

    @property
    def fixed_environment(self) -> tuple[tuple[str, str], ...]:
        return (
            ("HOME", "/home/aegis"),
            ("LANG", "C.UTF-8"),
            ("LC_ALL", "C.UTF-8"),
            ("PYTHONHASHSEED", "0"),
            ("PYTHONNOUSERSITE", "1"),
            ("PYTHONDONTWRITEBYTECODE", "1"),
            ("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1"),
            ("TMPDIR", "/tmp"),
        )

    @property
    def fixed_pytest_arguments(self) -> tuple[str, ...]:
        return (
            "-q",
            "--color=no",
            "--tb=short",
            "--disable-warnings",
            "-p", "no:cacheprovider",
            "-p", "no:faulthandler",
            "-c", "/runtime/aegis/pytest-empty.ini",
            "--rootdir=/input",
            "--basetemp=/work/pytest",
        )

    @property
    def digest(self) -> str:
        return hashlib.sha256(
            b"AEGIS-PYTEST-EXPLICIT-RECIPE-V1\x00"
            + canonical_json_bytes(
                {
                    "environment": list(self.fixed_environment),
                    "fixed_arguments": list(self.fixed_pytest_arguments),
                    "limits": {
                        "collected_tests": MAX_COLLECTED_TESTS,
                        "collection_output_bytes": MAX_COLLECTION_OUTPUT_BYTES,
                        "collection_seconds": MAX_COLLECTION_SECONDS,
                        "diagnostic_bytes": MAX_DIAGNOSTIC_BYTES,
                        "fixture_bytes": MAX_FIXTURE_BYTES,
                        "generated_file_bytes": MAX_GENERATED_FILE_BYTES,
                        "generated_files": MAX_GENERATED_FILES,
                        "imported_project_files": MAX_IMPORTED_PROJECT_FILES,
                        "input_paths": MAX_INPUT_PATHS,
                        "projected_bytes": MAX_PROJECTED_BYTES,
                        "projected_directories": MAX_PROJECTED_DIRECTORIES,
                        "projected_files": MAX_PROJECTED_FILES,
                        "receipt_paths": MAX_RECEIPT_PATHS,
                        "selected_tests": MAX_SELECTED_TEST_FILES,
                    },
                    "permit_conftest": self.permit_conftest,
                    "recipe_id": self.recipe_id,
                    "version": self.version,
                }
            )
        ).hexdigest()
