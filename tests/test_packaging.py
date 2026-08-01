from importlib.metadata import distribution


def test_all_runtime_subpackages_are_discoverable() -> None:
    installed_files = {
        str(path)
        for path in distribution("aegis").files or []
    }
    assert {
        "aegis/cli/__init__.py",
        "aegis/core/orchestrator.py",
        "aegis/database/database.py",
        "aegis/project/indexer.py",
        "aegis/providers/ollama.py",
        "aegis/tools/filesystem/__init__.py",
    } <= installed_files
