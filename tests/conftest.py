from pathlib import Path

import pytest


@pytest.fixture
def project_tree(tmp_path: Path) -> Path:
    root = tmp_path / "sample"
    root.mkdir()
    return root
