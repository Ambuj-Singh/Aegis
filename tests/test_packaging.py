from importlib.util import find_spec
from pathlib import Path
import tomllib

from aegis.version import __version__


def test_all_runtime_subpackages_are_discoverable() -> None:
    root = Path(__file__).resolve().parents[1]
    metadata = tomllib.loads((root / "pyproject.toml").read_text())
    assert metadata["tool"]["setuptools"]["packages"]["find"] == {
        "include": ["aegis*"]
    }

    for package in (
        "aegis.cli",
        "aegis.agents.coder",
        "aegis.agents.planner",
        "aegis.agents.reviewer",
        "aegis.core.orchestrator",
        "aegis.database.database",
        "aegis.execution.executor",
        "aegis.project.indexer",
        "aegis.project.retrieval",
        "aegis.providers.ollama",
        "aegis.tools.filesystem",
        "aegis.validation.runner",
    ):
        assert find_spec(package) is not None


def test_beta_version_has_one_canonical_source() -> None:
    root = Path(__file__).resolve().parents[1]
    metadata = tomllib.loads((root / "pyproject.toml").read_text())
    assert __version__ == "0.1.0b1"
    assert metadata["project"]["dynamic"] == ["version"]
    assert "version" not in metadata["project"]
    assert metadata["tool"]["setuptools"]["dynamic"]["version"] == {
        "attr": "aegis.version.__version__"
    }


def test_requirements_match_runtime_dependencies() -> None:
    root = Path(__file__).resolve().parents[1]
    metadata = tomllib.loads((root / "pyproject.toml").read_text())
    requirements = {
        line.strip()
        for line in (root / "requirements.txt").read_text().splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    assert set(metadata["project"]["dependencies"]) == requirements
