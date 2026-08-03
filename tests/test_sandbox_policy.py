from __future__ import annotations

from pathlib import Path

import pytest

from aegis.sandbox.models import SandboxResultCode
from aegis.sandbox.recipes import PytestExplicitRecipe, SandboxPolicy
from aegis.sandbox.redaction import redact_diagnostic
from aegis.sandbox.selection import TestSelectionError, select_python_tests


def test_recipe_is_fixed_and_disables_host_configuration_and_plugin_autoload() -> None:
    recipe = PytestExplicitRecipe()
    assert ("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1") in recipe.fixed_environment
    assert ("HOME", "/home/aegis") in recipe.fixed_environment
    assert "-c" in recipe.fixed_pytest_arguments
    assert "-p" in recipe.fixed_pytest_arguments
    assert len(recipe.digest) == 64
    with pytest.raises(ValueError):
        SandboxPolicy(maximum_wall_seconds=61)


def test_selection_is_deterministic_and_model_selectors_are_not_an_input() -> None:
    selected, digest = select_python_tests(
        ("pkg/item.py", "tests/test_direct.py"),
        ("tests/test_item.py", "tests/test_direct.py", "tests/test_other.py"),
    )
    assert selected == ("tests/test_direct.py", "tests/test_item.py")
    assert len(digest) == 64
    with pytest.raises(TestSelectionError):
        select_python_tests(("pkg/missing.py",), ("tests/test_other.py",))


def test_redaction_removes_absolute_paths_and_bounds_evidence() -> None:
    value = redact_diagnostic(
        "failure /input/tests/test_x.py /work/tmp /home/real/.ssh/id_rsa\x1b"
    )
    assert "<workspace>" in value
    assert "<sandbox>" in value
    assert "/home/real" not in value
    assert "\x1b" not in value

