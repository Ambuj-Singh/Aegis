from __future__ import annotations

import email.parser
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest


pytestmark = pytest.mark.clean_install
ROOT = Path(__file__).resolve().parents[1]
VERSION = "0.1.0b1"
SOURCE_ITEMS = (
    "aegis",
    "docs",
    "examples",
    "scripts",
    "tests",
    "CHANGELOG.md",
    "CONTRIBUTING.md",
    "LICENSE",
    "MANIFEST.in",
    "README.md",
    "ROADMAP.md",
    "ARCHITECTURE.md",
    "pyproject.toml",
    "requirements.txt",
)
EXCLUDED_PARTS = (
    "/.git/",
    "/.venv/",
    "/__pycache__/",
    "/backups/",
    "/restore_manifest/",
    "/restore_snapshot/",
)
EXCLUDED_SUFFIXES = (".db", ".sqlite", ".sqlite3", ".pyc")


def copy_release_source(destination: Path) -> Path:
    source = destination / "source"
    source.mkdir()
    for relative in SOURCE_ITEMS:
        item = ROOT / relative
        target = source / relative
        if item.is_dir():
            shutil.copytree(
                item,
                target,
                ignore=shutil.ignore_patterns(
                    "__pycache__",
                    ".pytest_cache",
                    "*.pyc",
                    "*.db",
                    "*.sqlite",
                    "*.sqlite3",
                    ".aegis-executor-*.tmp",
                    ".aegis-executor-rollback-*.tmp",
                ),
            )
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)
    return source


def build_release(tmp_path: Path) -> tuple[Path, Path, Path]:
    source = copy_release_source(tmp_path)
    artifacts = tmp_path / "artifacts"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "build",
            "--no-isolation",
            "--wheel",
            "--sdist",
            "--outdir",
            str(artifacts),
        ],
        cwd=source,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    wheel = artifacts / f"aegis-{VERSION}-py3-none-any.whl"
    sdist = artifacts / f"aegis-{VERSION}.tar.gz"
    assert wheel.is_file()
    assert sdist.is_file()
    return source, wheel, sdist


def metadata_version(raw: bytes) -> str:
    message = email.parser.BytesParser().parsebytes(raw)
    return str(message["Version"])


def assert_no_license_claim(raw: bytes) -> None:
    message = email.parser.BytesParser().parsebytes(raw)
    assert message["License"] is None
    assert message["License-Expression"] is None
    assert message.get_all("License-File", []) == []


def assert_archive_safe(names: list[str]) -> None:
    normalized = [f"/{name}" for name in names]
    for name in normalized:
        assert not any(part in name for part in EXCLUDED_PARTS), name
        assert not name.endswith(EXCLUDED_SUFFIXES), name
        assert ".aegis-executor-" not in name, name
        assert "local-model" not in name.casefold(), name


def test_wheel_and_sdist_metadata_inventory_and_exclusions(tmp_path: Path) -> None:
    _, wheel, sdist = build_release(tmp_path)

    with zipfile.ZipFile(wheel) as archive:
        wheel_names = archive.namelist()
        metadata_name = next(
            name for name in wheel_names if name.endswith(".dist-info/METADATA")
        )
        wheel_metadata = archive.read(metadata_name)
        assert metadata_version(wheel_metadata) == VERSION
        assert_no_license_claim(wheel_metadata)
        for required in (
            "aegis/cli/code.py",
            "aegis/agents/planner/agent.py",
            "aegis/agents/coder/agent.py",
            "aegis/agents/reviewer/agent.py",
            "aegis/execution/executor.py",
            "aegis/project/retrieval.py",
            "aegis/validation/runner.py",
            "aegis/tools/filesystem/read_file.py",
        ):
            assert required in wheel_names
        assert_archive_safe(wheel_names)

    with tarfile.open(sdist, "r:gz") as archive:
        sdist_names = archive.getnames()
        pkg_info = next(name for name in sdist_names if name.endswith("/PKG-INFO"))
        metadata = archive.extractfile(pkg_info)
        assert metadata is not None
        sdist_metadata = metadata.read()
        assert metadata_version(sdist_metadata) == VERSION
        assert_no_license_claim(sdist_metadata)
        for required_suffix in (
            "/CHANGELOG.md",
            "/docs/BETA.md",
            "/docs/SECURITY.md",
            "/examples/demo-python-project/calculator.py",
            "/scripts/beta_check.sh",
            "/tests/test_beta_acceptance.py",
        ):
            assert any(name.endswith(required_suffix) for name in sdist_names)
        assert_archive_safe(sdist_names)


def test_build_version_discovery_does_not_import_aegis_package(
    tmp_path: Path,
) -> None:
    source = copy_release_source(tmp_path)
    (source / "aegis" / "__init__.py").write_text(
        "raise RuntimeError('build imported aegis package')\n"
    )
    artifacts = tmp_path / "artifacts"
    runtime = tmp_path / "runtime"
    environment = os.environ.copy()
    environment["AEGIS_PROJECT_ROOT"] = str(runtime)
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "build",
            "--no-isolation",
            "--wheel",
            "--outdir",
            str(artifacts),
        ],
        cwd=source,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert (artifacts / f"aegis-{VERSION}-py3-none-any.whl").is_file()
    assert not (runtime / "aegis.db").exists()
    assert not (runtime / "data" / "project_index.db").exists()


def test_installed_wheel_imports_and_help_are_persistence_free(
    tmp_path: Path,
) -> None:
    _, wheel, _ = build_release(tmp_path)
    target = tmp_path / "installed"
    install = subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "--no-deps",
            "--target",
            str(target),
            str(wheel),
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert install.returncode == 0, install.stdout + install.stderr

    runtime = tmp_path / "runtime"
    runtime.mkdir()
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(target)
    environment["AEGIS_PROJECT_ROOT"] = str(runtime)
    commands = (
        [sys.executable, "-c", "import aegis; print(aegis.__version__)"],
        [
            sys.executable,
            "-c",
            (
                "import aegis.agents.coder, aegis.agents.planner, "
                "aegis.agents.reviewer, aegis.execution, aegis.project, "
                "aegis.validation; print('imports-ok')"
            ),
        ],
        [sys.executable, "-m", "aegis.cli", "--help"],
        [sys.executable, "-m", "aegis.cli", "code", "--help"],
        [sys.executable, "-m", "aegis.cli", "project", "--help"],
    )
    outputs = []
    for command in commands:
        result = subprocess.run(
            command,
            cwd=tmp_path,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        outputs.append(result.stdout)

    assert outputs[0].strip() == VERSION
    assert "imports-ok" in outputs[1]
    assert "Aegis local-first software engineering assistant" in outputs[2]
    assert not (runtime / "aegis.db").exists()
    assert not (runtime / "data" / "project_index.db").exists()
