from pathlib import Path

from aegis.project.indexer import ProjectIndexRepository, ProjectIndexer


def test_index_crud(project_tree: Path, tmp_path: Path) -> None:
    (project_tree / "main.py").write_text("print('hello')")
    repository = ProjectIndexRepository(tmp_path / "index.db")
    indexer = ProjectIndexer(repository=repository)

    created = indexer.index(project_tree)
    assert created.total_files == 1
    assert indexer.get_project(str(created.id)) == created
    assert indexer.get_project(project_tree.name) == created
    assert indexer.list_projects() == [created]
    assert indexer.delete_project(str(created.id))
    assert indexer.list_projects() == []
