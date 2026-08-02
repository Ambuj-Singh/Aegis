from __future__ import annotations

import hashlib
import os
import re
import shlex
import shutil
import stat
import sys
from pathlib import Path, PurePosixPath

from .models import (
    CommandClassification,
    ExecutableIdentity,
    ValidationLimits,
)


ENV_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=.*")
WINDOWS_ABSOLUTE = re.compile(r"[A-Za-z]:[\\/]")
FORBIDDEN_RAW_FRAGMENTS = (
    "&&",
    "||",
    ";",
    "|",
    ">",
    "<",
    "`",
    "$(",
    "${",
    "\x00",
    "\n",
    "\r",
)
PYTEST_FLAGS = frozenset(
    {
        "-q",
        "-v",
        "-vv",
        "-x",
        "-s",
        "--collect-only",
        "--disable-warnings",
        "--strict-markers",
    }
)
PYTEST_VALUE_FLAGS = frozenset({"-k", "-m", "-c"})
MYPY_FLAGS = frozenset(
    {
        "--strict",
        "--check-untyped-defs",
        "--ignore-missing-imports",
        "--no-incremental",
        "--warn-unused-ignores",
    }
)
RUFF_FLAGS = frozenset({"-q", "--quiet", "--no-cache"})
GRADLE_FLAGS = frozenset({"--offline", "--no-daemon", "--stacktrace", "--info", "--quiet"})
MAVEN_FLAGS = frozenset({"--offline", "-o", "-q", "--batch-mode", "-B"})
TRUSTED_STARTUP_INTERPRETER = Path(os.path.abspath(sys.executable))


class ValidationPolicyError(RuntimeError):
    """Raised when validation policy state is unsafe."""


class ValidationPolicy:
    def __init__(
        self,
        project_root: str | Path,
        limits: ValidationLimits | None = None,
    ) -> None:
        requested = Path(project_root).expanduser()
        self._reject_path_symlinks(requested)
        self.root = requested.resolve()
        if not self.root.is_dir() or self.root.is_symlink():
            raise ValidationPolicyError("Validation project root is not a safe directory.")
        root_state = self.root.stat()
        self.root_identity = (root_state.st_dev, root_state.st_ino)
        self.limits = limits or ValidationLimits()
        self.startup_interpreter = TRUSTED_STARTUP_INTERPRETER
        self.search_directories = self._search_directories()
        self.environment = self._sanitized_environment()

    def classify_all(
        self,
        commands: tuple[str, ...] | list[str],
    ) -> tuple[CommandClassification, ...]:
        return tuple(
            self.classify(command, index)
            if index <= self.limits.max_commands
            else CommandClassification(
                index,
                str(command),
                (),
                False,
                f"Command exceeds the limit of {self.limits.max_commands}.",
            )
            for index, command in enumerate(commands, start=1)
        )

    def classify(self, command: str, index: int = 1) -> CommandClassification:
        try:
            self._validate_root()
        except ValidationPolicyError as exc:
            return self._rejected(index, str(command), str(exc))
        if not isinstance(command, str) or not command.strip():
            return self._rejected(index, str(command), "Command is empty.")
        raw = command.strip()
        forbidden = next(
            (fragment for fragment in FORBIDDEN_RAW_FRAGMENTS if fragment in raw),
            None,
        )
        if forbidden is not None:
            return self._rejected(
                index,
                raw,
                f"Forbidden shell syntax: {forbidden!r}.",
            )
        if "$" in raw or "&" in raw:
            return self._rejected(index, raw, "Shell expansion syntax is forbidden.")
        try:
            argv = tuple(shlex.split(raw, posix=True))
        except ValueError as exc:
            return self._rejected(index, raw, f"Command cannot be parsed: {exc}")
        if not argv:
            return self._rejected(index, raw, "Command is empty.")
        if ENV_ASSIGNMENT.fullmatch(argv[0]):
            return self._rejected(
                index, raw, "Environment assignment prefixes are forbidden."
            )
        if any(token.startswith("@") for token in argv):
            return self._rejected(index, raw, "Response-file arguments are forbidden.")
        unsafe_argument = self._unsafe_argument(argv[1:])
        if unsafe_argument is not None:
            return self._rejected(index, raw, unsafe_argument)

        executable_name = argv[0]
        wrapper = executable_name in {"./gradlew", "./mvnw"}
        if Path(executable_name).is_absolute() or WINDOWS_ABSOLUTE.match(executable_name):
            return self._rejected(index, raw, "Absolute executables are forbidden.")
        if "/" in executable_name and not wrapper:
            return self._rejected(index, raw, "Executable paths are forbidden.")

        grammar_error, warning = self._validate_grammar(argv)
        if grammar_error is not None:
            return self._rejected(index, raw, grammar_error, argv)
        try:
            identity = (
                self._wrapper_identity(executable_name)
                if wrapper
                else self._executable_identity(executable_name)
            )
        except ValidationPolicyError as exc:
            return self._rejected(index, raw, str(exc), argv)
        warnings = (warning,) if warning else ()
        if wrapper:
            warnings += (
                f"Project wrapper hash: {identity.sha256}; approved execution "
                "trusts project-controlled code.",
            )
        return CommandClassification(
            index,
            raw,
            argv,
            True,
            "Allowed by the narrow validation policy.",
            identity,
            warnings,
        )

    def revalidate(self, classification: CommandClassification) -> Path:
        if not classification.allowed or classification.executable is None:
            raise ValidationPolicyError("Rejected command cannot be launched.")
        self._validate_root()
        expected = classification.executable
        if classification.argv and classification.argv[0] in {"python", "python3"}:
            if expected.path != self.startup_interpreter:
                raise ValidationPolicyError(
                    "Python validation interpreter does not match Aegis startup."
                )
            current = self._startup_interpreter_identity()
        else:
            current = self._identity_for_path(expected.path)
        if current != expected:
            raise ValidationPolicyError(
                "Executable or wrapper identity changed after classification."
            )
        return expected.path

    def _validate_grammar(self, argv: tuple[str, ...]) -> tuple[str | None, str | None]:
        executable = argv[0]
        args = argv[1:]
        if executable == "pytest":
            return self._pytest_arguments(args), None
        if executable in {"python", "python3"}:
            if len(args) < 2 or args[0] != "-m":
                return "Python is limited to approved -m modules.", None
            if args[1] == "pytest":
                return self._pytest_arguments(args[2:]), None
            if args[1] == "compileall":
                return self._compileall_arguments(args[2:]), None
            return "Arbitrary Python modules and scripts are forbidden.", None
        if executable == "ruff":
            if not args or args[0] != "check":
                return "Ruff is limited to the check command.", None
            return self._ruff_arguments(args[1:]), None
        if executable == "mypy":
            return self._mypy_arguments(args), None
        if executable == "npm":
            if args not in {("test",), ("run", "test"), ("run", "lint"), ("run", "build")}:
                return "npm is limited to test, lint, and build scripts.", None
            return None, "Approved npm scripts execute project-controlled code."
        if executable == "npx":
            return self._npx_arguments(args), None
        if executable == "./gradlew":
            return self._wrapper_arguments(args, {"test", "check"}, GRADLE_FLAGS), None
        if executable == "./mvnw":
            return self._wrapper_arguments(args, {"test", "verify"}, MAVEN_FLAGS), None
        if executable == "make":
            if args not in {("test",), ("lint",), ("check",)}:
                return "make is limited to test, lint, and check targets.", None
            return None, "Approved Make targets execute project-controlled code."
        return "Executable is not in the validation allowlist.", None

    def _pytest_arguments(self, args: tuple[str, ...]) -> str | None:
        index = 0
        while index < len(args):
            argument = args[index]
            if argument in PYTEST_FLAGS:
                index += 1
                continue
            if argument in PYTEST_VALUE_FLAGS:
                if index + 1 >= len(args):
                    return f"pytest option {argument} requires a value."
                value = args[index + 1]
                if argument == "-c" and self._contained_path(value) is not None:
                    return "pytest configuration must remain inside the project."
                index += 2
                continue
            if argument.startswith("--maxfail=") and argument[10:].isdigit():
                index += 1
                continue
            if re.fullmatch(r"--tb=(auto|long|short|line|native|no)", argument):
                index += 1
                continue
            if argument.startswith("-"):
                return f"pytest option is not allowlisted: {argument}"
            path_value = argument.split("::", 1)[0]
            if self._contained_path(path_value) is not None:
                return f"pytest path is unsafe: {argument}"
            index += 1
        return None

    def _compileall_arguments(self, args: tuple[str, ...]) -> str | None:
        paths = 0
        index = 0
        while index < len(args):
            argument = args[index]
            if argument in {"-q", "-f"}:
                index += 1
                continue
            if argument == "-j":
                if index + 1 >= len(args) or not args[index + 1].isdigit():
                    return "compileall -j requires an integer."
                index += 2
                continue
            if argument.startswith("-"):
                return f"compileall option is not allowlisted: {argument}"
            if self._contained_path(argument) is not None:
                return f"compileall path is unsafe: {argument}"
            paths += 1
            index += 1
        return None if paths else "compileall requires a contained target path."

    def _ruff_arguments(self, args: tuple[str, ...]) -> str | None:
        for argument in args:
            if argument in RUFF_FLAGS or argument.startswith("--output-format="):
                continue
            if argument.startswith("-"):
                return f"Ruff option is not allowlisted: {argument}"
            if self._contained_path(argument) is not None:
                return f"Ruff path is unsafe: {argument}"
        return None

    def _mypy_arguments(self, args: tuple[str, ...]) -> str | None:
        paths = 0
        for argument in args:
            if argument in MYPY_FLAGS:
                continue
            if argument.startswith("-"):
                return f"mypy option is not allowlisted: {argument}"
            if self._contained_path(argument) is not None:
                return f"mypy path is unsafe: {argument}"
            paths += 1
        return None if paths else "mypy requires a contained target path."

    def _npx_arguments(self, args: tuple[str, ...]) -> str | None:
        if len(args) < 2 or args[0] != "--no-install":
            return "npx requires --no-install to prevent package installation."
        tool = args[1]
        tool_args = args[2:]
        if tool == "eslint":
            for argument in tool_args:
                if argument in {"--fix", "--fix-dry-run"}:
                    return "Mutating eslint options are forbidden."
                if argument.startswith("-"):
                    if argument not in {"--quiet", "--no-error-on-unmatched-pattern"}:
                        return f"eslint option is not allowlisted: {argument}"
                elif self._contained_path(argument) is not None:
                    return f"eslint path is unsafe: {argument}"
            return None
        if tool == "tsc":
            if "--noEmit" not in tool_args:
                return "tsc requires --noEmit."
            index = 0
            while index < len(tool_args):
                argument = tool_args[index]
                if argument in {"--noEmit", "--pretty"}:
                    index += 1
                    continue
                if argument in {"-p", "--project"}:
                    if index + 1 >= len(tool_args):
                        return "tsc project option requires a path."
                    if self._contained_path(tool_args[index + 1]) is not None:
                        return "tsc project path is unsafe."
                    index += 2
                    continue
                return f"tsc option is not allowlisted: {argument}"
            return None
        return "npx is limited to eslint and tsc --noEmit."

    @staticmethod
    def _wrapper_arguments(
        args: tuple[str, ...],
        tasks: set[str],
        flags: frozenset[str],
    ) -> str | None:
        selected = [argument for argument in args if argument in tasks]
        if len(selected) != 1:
            return "Wrapper command requires exactly one approved task."
        if any(argument not in tasks and argument not in flags for argument in args):
            return "Wrapper contains an option or task outside the allowlist."
        return None

    def _unsafe_argument(self, arguments: tuple[str, ...]) -> str | None:
        for argument in arguments:
            candidate = argument.split("=", 1)[-1] if "=" in argument else argument
            if WINDOWS_ABSOLUTE.match(candidate) or Path(candidate).is_absolute():
                return f"Absolute argument paths are forbidden: {argument}"
            if "\\" in candidate:
                return f"Backslash paths are forbidden: {argument}"
            if ".." in PurePosixPath(candidate).parts:
                return f"Path traversal is forbidden: {argument}"
        return None

    def _contained_path(self, value: str) -> str | None:
        if not value:
            return "empty path"
        path = self.root / value
        try:
            lexical = path.relative_to(self.root)
        except ValueError:
            return "outside project"
        current = self.root
        for part in lexical.parts:
            current = current / part
            if current.is_symlink():
                return "symlink traversal"
        try:
            path.resolve(strict=False).relative_to(self.root)
        except (OSError, ValueError):
            return "outside project"
        return None

    def _wrapper_identity(self, executable: str) -> ExecutableIdentity:
        path = self.root / executable[2:]
        if path.parent != self.root:
            raise ValidationPolicyError("Wrapper must be directly inside project root.")
        return self._identity_for_path(path, project_wrapper=True)

    def _executable_identity(self, executable: str) -> ExecutableIdentity:
        if executable in {"python", "python3"}:
            return self._startup_interpreter_identity()
        found = shutil.which(executable, path=os.pathsep.join(map(str, self.search_directories)))
        if found is None:
            raise ValidationPolicyError(f"Allowed executable is not installed: {executable}")
        path = Path(found)
        if path.is_symlink():
            raise ValidationPolicyError(f"Symlinked executable is rejected: {executable}")
        return self._identity_for_path(path)

    def _startup_interpreter_identity(self) -> ExecutableIdentity:
        path = self.startup_interpreter
        if not path.is_absolute():
            raise ValidationPolicyError(
                "Aegis startup interpreter is not an absolute path."
            )
        self._reject_path_symlinks(path.parent)
        try:
            resolved_target = path.resolve(strict=True)
        except OSError as exc:
            raise ValidationPolicyError(
                f"Unable to resolve Aegis startup interpreter: {exc}"
            ) from exc
        target_identity = self._identity_for_path(resolved_target)
        return ExecutableIdentity(
            path,
            target_identity.device,
            target_identity.inode,
            target_identity.size,
            target_identity.mtime_ns,
            target_identity.sha256,
        )

    def _identity_for_path(
        self,
        path: Path,
        project_wrapper: bool = False,
    ) -> ExecutableIdentity:
        self._reject_path_symlinks(path.parent)
        if path.is_symlink():
            raise ValidationPolicyError(f"Symlinked executable is rejected: {path.name}")
        try:
            state_before = path.lstat()
            if not stat.S_ISREG(state_before.st_mode) or not os.access(path, os.X_OK):
                raise ValidationPolicyError(f"Executable is not a regular executable: {path.name}")
            descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            try:
                digest = hashlib.sha256()
                while True:
                    chunk = os.read(descriptor, 65_536)
                    if not chunk:
                        break
                    digest.update(chunk)
                state_after = os.fstat(descriptor)
            finally:
                os.close(descriptor)
            lexical_after = path.lstat()
        except OSError as exc:
            raise ValidationPolicyError(f"Unable to inspect executable: {exc}") from exc
        identity_before = (
            state_before.st_dev,
            state_before.st_ino,
            state_before.st_size,
            state_before.st_mtime_ns,
        )
        identity_after = (
            state_after.st_dev,
            state_after.st_ino,
            state_after.st_size,
            state_after.st_mtime_ns,
        )
        lexical_identity = (
            lexical_after.st_dev,
            lexical_after.st_ino,
            lexical_after.st_size,
            lexical_after.st_mtime_ns,
        )
        if (
            identity_before != identity_after
            or identity_after != lexical_identity
            or not stat.S_ISREG(lexical_after.st_mode)
        ):
            raise ValidationPolicyError("Executable changed while being inspected.")
        if project_wrapper:
            try:
                path.resolve().relative_to(self.root)
            except ValueError as exc:
                raise ValidationPolicyError("Wrapper resolves outside project root.") from exc
        return ExecutableIdentity(
            path.resolve(),
            state_after.st_dev,
            state_after.st_ino,
            state_after.st_size,
            state_after.st_mtime_ns,
            digest.hexdigest(),
        )

    def _search_directories(self) -> tuple[Path, ...]:
        candidates = (
            self.startup_interpreter.parent,
            Path("/usr/local/bin"),
            Path("/usr/bin"),
            Path("/bin"),
        )
        result: list[Path] = []
        for candidate in candidates:
            if not candidate.is_dir() or candidate.is_symlink():
                continue
            resolved = candidate.resolve()
            if resolved not in result:
                result.append(resolved)
        return tuple(result)

    def _sanitized_environment(self) -> dict[str, str]:
        return {
            "PATH": os.pathsep.join(map(str, self.search_directories)),
            "HOME": str(self.root),
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "CI": "1",
            "NO_COLOR": "1",
            "PYTHONNOUSERSITE": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }

    def _validate_root(self) -> None:
        self._reject_path_symlinks(self.root)
        if self.root.is_symlink() or not self.root.is_dir():
            raise ValidationPolicyError("Validation project root is no longer safe.")
        state = self.root.stat()
        if (state.st_dev, state.st_ino) != self.root_identity:
            raise ValidationPolicyError("Validation project root identity changed.")

    @staticmethod
    def _reject_path_symlinks(path: Path) -> None:
        lexical = path if path.is_absolute() else Path.cwd() / path
        current = Path(lexical.anchor)
        for part in lexical.parts[1:]:
            if part in {"", "."}:
                continue
            if part == "..":
                current = current.parent
                continue
            current = current / part
            if current.is_symlink():
                raise ValidationPolicyError(
                    f"Symlink traversal is forbidden: {path}"
                )

    @staticmethod
    def _rejected(
        index: int,
        command: str,
        reason: str,
        argv: tuple[str, ...] = (),
    ) -> CommandClassification:
        return CommandClassification(index, command, argv, False, reason)
