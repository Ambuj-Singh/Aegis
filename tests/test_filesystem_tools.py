from pathlib import Path

from aegis.tools.filesystem.list_files import ListFilesTool
from aegis.tools.filesystem.read_file import ReadFileTool
from aegis.tools.filesystem.search_files import SearchFilesTool


def configure(tool, root: Path):
    tool.project_root = root.resolve()
    return tool


def test_filesystem_tools_operate_inside_root(project_tree: Path) -> None:
    target = project_tree / "hello.txt"
    target.write_text("Hello Aegis")
    listed = configure(ListFilesTool(), project_tree).run()
    read = configure(ReadFileTool(), project_tree).run(path="hello.txt")
    searched = configure(SearchFilesTool(), project_tree).run(query="aegis")
    assert listed.success and "hello.txt" in listed.output
    assert read.success and read.output == "Hello Aegis"
    assert searched.success and "hello.txt:1" in searched.output


def test_path_escape_is_denied(project_tree: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    result = configure(ReadFileTool(), project_tree).run(path=str(outside))
    assert not result.success
    assert "outside project root" in (result.error or "").lower()
