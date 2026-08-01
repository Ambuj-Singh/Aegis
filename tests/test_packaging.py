from importlib.util import find_spec
from pathlib import Path
import tomllib


def test_all_runtime_subpackages_are_discoverable() -> None:
    root = Path(__file__).resolve().parents[1]
    metadata = tomllib.loads((root / "pyproject.toml").read_text())
    assert metadata["tool"]["setuptools"]["packages"]["find"] == {
        "include": ["aegis*"]
    }

    for package in (
        "aegis.cli",
        "aegis.core.orchestrator",
        "aegis.database.database",
        "aegis.project.indexer",
        "aegis.providers.ollama",
        "aegis.tools.filesystem",
    ):
        assert find_spec(package) is not None
