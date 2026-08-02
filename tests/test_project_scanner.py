from pathlib import Path

import pytest

from aegis.project.scanner import ProjectScanner


def test_scans_languages_frameworks_and_ignores(project_tree: Path) -> None:
    (project_tree / ".git").mkdir()
    (project_tree / "src").mkdir()
    (project_tree / "src" / "app.py").write_text("print('ok')")
    (project_tree / "pyproject.toml").write_text("[project]")
    (project_tree / "node_modules").mkdir()
    (project_tree / "node_modules" / "ignored.js").write_text("ignored")

    project = ProjectScanner().scan(project_tree)
    assert project.is_git_repository
    assert "Python" in project.languages
    assert "FastAPI/Python" in project.frameworks
    assert all("node_modules" not in item.relative_path.parts for item in project.files)


def test_rejects_non_directory(tmp_path: Path) -> None:
    file_path = tmp_path / "file.txt"
    file_path.write_text("x")
    with pytest.raises(NotADirectoryError):
        ProjectScanner().scan(file_path)
