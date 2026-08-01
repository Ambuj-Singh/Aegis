import os
from pathlib import Path

import pytest

from aegis.validation import ValidationLimits, ValidationPolicy, ValidationPolicyError


def executable(path: Path, content: str = "#!/bin/true\n") -> Path:
    path.write_text(content)
    path.chmod(0o755)
    return path


def policy_with_tools(tmp_path: Path, *names: str) -> ValidationPolicy:
    root = tmp_path / "project"
    root.mkdir()
    tools = tmp_path / "tools"
    tools.mkdir()
    for name in names:
        executable(tools / name)
    policy = ValidationPolicy(root)
    policy.search_directories = (tools,)
    policy.environment["PATH"] = str(tools)
    return policy


@pytest.mark.parametrize(
    "command",
    [
        "pytest -q tests/test_app.py",
        "python -m pytest -q",
        "python -m compileall -q .",
        "ruff check .",
        "mypy --strict src",
        "npm test",
        "npm run test",
        "npm run lint",
        "npm run build",
        "npx --no-install eslint src",
        "npx --no-install tsc --noEmit",
        "make test",
        "make lint",
        "make check",
    ],
)
def test_narrow_allowed_commands(tmp_path: Path, command: str) -> None:
    policy = policy_with_tools(
        tmp_path, "pytest", "ruff", "mypy", "npm", "npx", "make"
    )
    classification = policy.classify(command)
    assert classification.allowed, classification.reason
    assert classification.executable is not None


def test_allowed_gradle_and_maven_wrappers_are_hashed(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    executable(root / "gradlew")
    executable(root / "mvnw")
    policy = ValidationPolicy(root)
    gradle = policy.classify("./gradlew --offline test")
    maven = policy.classify("./mvnw -o verify")
    assert gradle.allowed and maven.allowed
    assert "Project wrapper hash" in gradle.warnings[-1]
    assert len(gradle.executable.sha256) == 64


@pytest.mark.parametrize(
    "command",
    [
        "pytest && touch marker",
        "pytest || true",
        "pytest | tee output",
        "pytest > output",
        "pytest < input",
        "pytest; touch marker",
        "pytest $(touch marker)",
        "pytest `touch marker`",
        "SECRET=value pytest",
        "/usr/bin/pytest",
        "pytest ../outside.py",
        "pytest @commands.txt",
        "python script.py",
        "python -c 'print(1)'",
        "python -m arbitrary",
        "pip install package",
        "npm install",
        "npx eslint src",
        "curl https://example.com",
        "wget https://example.com",
        "git commit -am change",
        "bash -c pytest",
        "sh -c pytest",
        "docker build .",
        "sudo pytest",
        "rm -rf build",
        "mv one two",
        "cp one two",
        "sed -i file",
        "awk program file",
        "find .",
        "ruff check --fix .",
        "npm run arbitrary",
        "make install",
    ],
)
def test_hostile_or_broad_commands_are_rejected(
    tmp_path: Path, command: str
) -> None:
    policy = policy_with_tools(
        tmp_path, "pytest", "ruff", "npm", "npx", "make"
    )
    assert not policy.classify(command).allowed


def test_symlinked_and_outside_wrappers_are_rejected(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    outside = executable(tmp_path / "outside-wrapper")
    (root / "gradlew").symlink_to(outside)
    policy = ValidationPolicy(root)
    classification = policy.classify("./gradlew test")
    assert not classification.allowed
    assert "Symlinked" in classification.reason


def test_wrapper_identity_change_is_rejected_before_launch(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    wrapper = executable(root / "gradlew", "#!/bin/true\n")
    policy = ValidationPolicy(root)
    classification = policy.classify("./gradlew test")
    assert classification.allowed
    wrapper.write_text("#!/bin/false\n")
    wrapper.chmod(0o755)
    with pytest.raises(ValidationPolicyError, match="identity changed"):
        policy.revalidate(classification)


def test_command_count_is_bounded(tmp_path: Path) -> None:
    policy = policy_with_tools(tmp_path, "pytest")
    policy.limits = ValidationLimits(max_commands=2)
    classifications = policy.classify_all(["pytest", "pytest", "pytest"])
    assert [item.allowed for item in classifications] == [True, True, False]
    assert "limit of 2" in classifications[-1].reason


def test_sanitized_environment_has_only_policy_values(
    monkeypatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("AEGIS_TEST_SECRET", "hidden")
    monkeypatch.setenv("HTTPS_PROXY", "http://secret-proxy")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret")
    policy = policy_with_tools(tmp_path, "pytest")
    assert "AEGIS_TEST_SECRET" not in policy.environment
    assert "HTTPS_PROXY" not in policy.environment
    assert "AWS_SECRET_ACCESS_KEY" not in policy.environment
    assert set(policy.environment) == {
        "PATH",
        "HOME",
        "LANG",
        "LC_ALL",
        "CI",
        "NO_COLOR",
        "PYTHONNOUSERSITE",
        "PYTHONDONTWRITEBYTECODE",
    }

