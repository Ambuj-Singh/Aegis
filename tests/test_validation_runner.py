import json
import io
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from aegis.validation import ValidationLimits, ValidationPolicy, ValidationRunner
from aegis.cli.code import (
    _render_validation_classifications,
    _render_validation_result,
)


SCRIPT = r'''#!{python}
import json
import os
import subprocess
import sys
import time

mode = sys.argv[1] if len(sys.argv) > 1 else "pass"
if mode == "fail":
    print("failed output")
    print("failed error", file=sys.stderr)
    raise SystemExit(3)
if mode == "output":
    sys.stdout.write("o" * 200000)
    sys.stderr.write("e" * 200000)
    raise SystemExit(0)
if mode == "environment":
    print(json.dumps(dict(os.environ), sort_keys=True))
    raise SystemExit(0)
if mode == "stdin":
    print(len(sys.stdin.read()))
    raise SystemExit(0)
if mode == "timeout":
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    with open("child.pid", "w") as stream:
        stream.write(str(child.pid))
    time.sleep(60)
print("passed output")
'''


def runner_project(tmp_path: Path, timeout: int = 5, output: int = 10_000):
    root = tmp_path / "project"
    root.mkdir()
    tools = tmp_path / "tools"
    tools.mkdir()
    pytest_tool = tools / "pytest"
    pytest_tool.write_text(SCRIPT.format(python=Path(sys.executable).resolve()))
    pytest_tool.chmod(0o755)
    policy = ValidationPolicy(
        root,
        ValidationLimits(timeout_seconds=timeout, max_output_bytes=output),
    )
    policy.search_directories = (tools,)
    policy.environment["PATH"] = str(tools)
    runner = ValidationRunner(policy)
    return root, policy, runner


def classify_mode(root: Path, policy: ValidationPolicy, mode: str):
    (root / mode).touch()
    classification = policy.classify(f"pytest {mode}")
    assert classification.allowed, classification.reason
    return classification


def process_exists(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_allowed_command_uses_no_shell_sanitized_env_and_no_stdin(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("AEGIS_TEST_SECRET", "hidden")
    monkeypatch.setenv("HTTP_PROXY", "http://secret")
    root, policy, runner = runner_project(tmp_path)
    environment_result = runner.run((classify_mode(root, policy, "environment"),))
    stdin_result = runner.run((classify_mode(root, policy, "stdin"),))
    environment = json.loads(environment_result.results[0].stdout)
    assert environment_result.status == "passed"
    assert "AEGIS_TEST_SECRET" not in environment
    assert "HTTP_PROXY" not in environment
    assert environment == policy.environment
    assert stdin_result.results[0].stdout.strip() == "0"


def test_rejected_command_never_reaches_popen(tmp_path: Path) -> None:
    root, policy, _ = runner_project(tmp_path)
    hostile = policy.classify("pytest && touch marker")

    def forbidden_popen(*args, **kwargs):
        raise AssertionError("Popen must not be called")

    result = ValidationRunner(policy, popen_factory=forbidden_popen).run((hostile,))
    assert result.status == "failed"
    assert result.results[0].status == "rejected"
    assert not (root / "marker").exists()


def test_output_is_bounded_while_pipes_are_drained(tmp_path: Path) -> None:
    root, policy, runner = runner_project(tmp_path, output=1_024)
    result = runner.run((classify_mode(root, policy, "output"),))
    command = result.results[0]
    assert result.status == "passed"
    assert len(command.stdout.encode()) == 1_024
    assert len(command.stderr.encode()) == 1_024
    assert command.stdout_truncated and command.stderr_truncated


@pytest.mark.skipif(os.name != "posix", reason="POSIX process-group assertion")
def test_timeout_kills_parent_and_child_process_group(tmp_path: Path) -> None:
    root, policy, runner = runner_project(tmp_path, timeout=1)
    result = runner.run((classify_mode(root, policy, "timeout"),))
    command = result.results[0]
    child_pid = int((root / "child.pid").read_text())
    for _ in range(20):
        if not process_exists(child_pid):
            break
        time.sleep(0.05)
    assert command.status == "timed_out"
    assert command.timed_out
    assert not process_exists(child_pid)


def test_stop_on_failure_and_continue_policy(tmp_path: Path) -> None:
    root, policy, runner = runner_project(tmp_path)
    failed = classify_mode(root, policy, "fail")
    passed = classify_mode(root, policy, "pass")
    stopped = runner.run((failed, passed))
    continued = runner.run((failed, passed), continue_on_failure=True)
    assert stopped.status == "failed"
    assert stopped.results[0].exit_code == 3
    assert stopped.not_executed == ("pytest pass",)
    assert len(continued.results) == 2
    assert continued.results[1].status == "passed"
    assert continued.status == "failed"


def test_identity_change_is_rejected_without_launch(tmp_path: Path) -> None:
    root, policy, _ = runner_project(tmp_path)
    classification = classify_mode(root, policy, "pass")
    classification.executable.path.write_text("changed")
    classification.executable.path.chmod(0o755)

    def forbidden_popen(*args, **kwargs):
        raise AssertionError("Popen must not be called")

    result = ValidationRunner(policy, popen_factory=forbidden_popen).run(
        (classification,)
    )
    assert result.status == "failed"
    assert result.results[0].status == "rejected"
    assert "identity changed" in result.results[0].message


def test_runner_does_not_touch_database_or_git_state(tmp_path: Path) -> None:
    root, policy, runner = runner_project(tmp_path)
    git_marker = root / ".git-state"
    git_marker.write_text("unchanged")
    before = git_marker.read_bytes()
    result = runner.run((classify_mode(root, policy, "pass"),))
    assert result.status == "passed"
    assert git_marker.read_bytes() == before
    assert not (root / "aegis.db").exists()
    assert not (root / "data" / "project_index.db").exists()


def test_python_execution_uses_startup_interpreter_shell_false_and_exact_env(
    capsys, tmp_path: Path
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    policy = ValidationPolicy(root)
    classification = policy.classify(
        "python3 -m pytest -q test_calculator.py"
    )
    assert classification.allowed, classification.reason
    captured = {}

    class CompletedProcess:
        pid = 12345

        def __init__(self):
            self.stdout = io.BytesIO(b"ok\n")
            self.stderr = io.BytesIO(b"")

        def wait(self, timeout=None):
            return 0

        def poll(self):
            return 0

    def fake_popen(argv, **kwargs):
        captured["argv"] = argv
        captured["kwargs"] = kwargs
        return CompletedProcess()

    result = ValidationRunner(policy, popen_factory=fake_popen).run(
        (classification,)
    )
    expected_argv = [
        str(policy.startup_interpreter),
        "-m",
        "pytest",
        "-q",
        "test_calculator.py",
    ]
    assert captured["argv"] == expected_argv
    assert captured["kwargs"]["shell"] is False
    assert captured["kwargs"]["env"] == policy.environment
    assert captured["kwargs"]["stdin"] is subprocess.DEVNULL
    command_result = result.results[0]
    assert command_result.resolved_executable == str(policy.startup_interpreter)
    assert command_result.actual_argv == tuple(expected_argv)

    _render_validation_classifications((classification,))
    _render_validation_result(result)
    rendered = capsys.readouterr().out
    assert "Suggested command: python3 -m pytest -q test_calculator.py" in rendered
    assert f"Resolved executable: {policy.startup_interpreter}" in rendered
    assert 'Classified argv: ["python3", "-m", "pytest", "-q"' in rendered
    assert f'Actual argv: ["{policy.startup_interpreter}", "-m", "pytest"' in rendered


def test_python_validation_succeeds_with_pytest_from_startup_environment_only(
    tmp_path: Path,
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    (root / "pytest.ini").write_text("[pytest]\naddopts = -p no:cacheprovider\n")
    (root / "test_calculator.py").write_text(
        "def test_add():\n    assert 2 + 3 == 5\n"
    )
    git_marker = root / ".git-state"
    git_marker.write_text("unchanged\n")
    policy = ValidationPolicy(root)
    empty_tools = tmp_path / "empty-tools"
    empty_tools.mkdir()
    policy.search_directories = (empty_tools,)
    policy.environment["PATH"] = str(empty_tools)
    classification = policy.classify(
        "python -m pytest -q test_calculator.py"
    )
    before = {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }

    result = ValidationRunner(policy).run((classification,))

    after = {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }
    assert result.status == "passed", result.results[0].stderr
    assert result.results[0].actual_argv == (
        str(policy.startup_interpreter),
        "-m",
        "pytest",
        "-q",
        "test_calculator.py",
    )
    assert after == before
    assert git_marker.read_text() == "unchanged\n"
    assert not (root / "aegis.db").exists()
    assert not (root / "data" / "project_index.db").exists()
