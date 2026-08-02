from __future__ import annotations

import json
from pathlib import Path

import pytest

from aegis.agents.coder import PatchChange, PatchProposal
from aegis.analysis import (
    PythonStaticAnalyzer,
    StaticAnalysisLimits,
    static_diagnostics_payload,
)
from aegis.execution.models import ExecutionPreview, PreparedChange


def make_preview(
    root: Path,
    *changes: tuple[str, str, bytes | None],
) -> ExecutionPreview:
    prepared = []
    patch_changes = []
    for path, operation, output in changes:
        change = PatchChange(path, operation, "reason", "patch")
        patch_changes.append(change)
        prepared.append(
            PreparedChange(change, root / path, None, output)
        )
    proposal = PatchProposal(
        "proposal",
        tuple(patch_changes),
        validation_version=1,
    )
    return ExecutionPreview(proposal, root, tuple(prepared))


def analyze_source(
    tmp_path: Path,
    source: str,
    *,
    path: str = "test_example.py",
    limits: StaticAnalysisLimits | None = None,
):
    preview = make_preview(tmp_path, (path, "modify", source.encode("utf-8")))
    return PythonStaticAnalyzer(limits).analyze(preview)


def test_exact_missing_subtract_import_is_blocking(tmp_path: Path) -> None:
    result = analyze_source(
        tmp_path,
        "from calculator import add\n\n"
        "def test_subtract() -> None:\n"
        "    assert subtract(5, 3) == 2\n",
        path="test_calculator.py",
    )

    assert len(result.diagnostics) == 1
    diagnostic = result.diagnostics[0]
    assert diagnostic.path == "test_calculator.py"
    assert diagnostic.line == 4
    assert diagnostic.column == 12
    assert diagnostic.code == "python_unresolved_name"
    assert diagnostic.blocking is True
    assert diagnostic.message == (
        "Direct name 'subtract' is referenced but is not imported or defined."
    )


def test_valid_imported_subtract_has_no_diagnostics(tmp_path: Path) -> None:
    result = analyze_source(
        tmp_path,
        "from calculator import add, subtract\n\n"
        "def test_subtract() -> None:\n"
        "    assert subtract(5, 3) == 2\n",
    )
    assert result.diagnostics == ()


def test_syntax_error_is_always_blocking(tmp_path: Path) -> None:
    result = analyze_source(
        tmp_path,
        "def test_broken(:\n    pass\n",
        path="module.py",
    )
    assert result.has_blocking
    assert result.diagnostics[0].code == "python_syntax_error"


def test_builtins_parameters_fixtures_locals_and_imports_are_defined(
    tmp_path: Path,
) -> None:
    result = analyze_source(
        tmp_path,
        "import math as mathematics\n"
        "from pathlib import Path as FilePath\n\n"
        "def test_names(tmp_path, fixture_value, parameter=1):\n"
        "    local = len([parameter])\n"
        "    assert all([local, fixture_value, tmp_path])\n"
        "    assert mathematics.sqrt(4) == 2\n"
        "    assert FilePath('.')\n",
    )
    assert result.diagnostics == ()


def test_module_definitions_declared_later_are_precollected(tmp_path: Path) -> None:
    result = analyze_source(
        tmp_path,
        "def test_later():\n"
        "    assert helper() == VALUE\n\n"
        "VALUE = 3\n\n"
        "def helper():\n"
        "    return VALUE\n",
    )
    assert result.diagnostics == ()


def test_module_direct_loads_and_annotated_assignments_are_checked(
    tmp_path: Path,
) -> None:
    valid = analyze_source(
        tmp_path,
        "value: int = 3\nassert value == 3\n",
    )
    assert valid.diagnostics == ()

    missing = analyze_source(tmp_path, "assert unresolved_module_name\n")
    assert [item.code for item in missing.diagnostics] == [
        "python_unresolved_name"
    ]


def test_nested_scopes_closures_and_lambdas_are_respected(tmp_path: Path) -> None:
    result = analyze_source(
        tmp_path,
        "def test_nested(outer_parameter):\n"
        "    outer_local = 2\n"
        "    def nested(inner_parameter):\n"
        "        return outer_parameter + outer_local + inner_parameter\n"
        "    transform = lambda value: value + outer_local\n"
        "    assert transform(nested(3))\n",
    )
    assert result.diagnostics == ()


def test_comprehensions_loops_with_except_walrus_and_patterns_are_respected(
    tmp_path: Path,
) -> None:
    result = analyze_source(
        tmp_path,
        "def test_bindings(tmp_path, value):\n"
        "    for item in [1]:\n"
        "        loop_value = item\n"
        "    values = [entry for entry in range(3) if entry]\n"
        "    with open(tmp_path) as stream:\n"
        "        context_value = stream\n"
        "    try:\n"
        "        raise ValueError('x')\n"
        "    except ValueError as error:\n"
        "        exception_value = str(error)\n"
        "    if captured := len(values):\n"
        "        walrus_value = captured\n"
        "    match value:\n"
        "        case {'name': matched, **rest}:\n"
        "            pattern_value = matched or rest\n"
        "    assert loop_value and context_value and exception_value\n"
        "    assert walrus_value and pattern_value\n",
    )
    assert result.diagnostics == ()


def test_attributes_are_not_treated_as_direct_names(tmp_path: Path) -> None:
    result = analyze_source(
        tmp_path,
        "import calculator\n\n"
        "def test_attribute():\n"
        "    assert calculator.subtract(5, 3) == 2\n",
    )
    assert result.diagnostics == ()


def test_methods_do_not_inherit_class_bindings_but_self_attributes_are_safe(
    tmp_path: Path,
) -> None:
    result = analyze_source(
        tmp_path,
        "class TestCalculator:\n"
        "    helper = 3\n"
        "    def test_valid(self):\n"
        "        assert self.helper == 3\n"
        "    def test_invalid(self):\n"
        "        assert helper == 3\n",
    )
    assert [item.message for item in result.diagnostics] == [
        "Direct name 'helper' is referenced but is not imported or defined."
    ]


@pytest.mark.parametrize(
    ("source", "reason"),
    [
        (
            "from helpers import *\n\ndef test_dynamic():\n    assert supplied\n",
            "wildcard import",
        ),
        (
            "def test_dynamic():\n    exec('value = 1')\n    assert value\n",
            "dynamic exec()",
        ),
        (
            "def test_dynamic():\n    globals()['value'] = 1\n    assert value\n",
            "dynamic globals()",
        ),
        (
            "def test_dynamic():\n    eval('value')\n    assert value\n",
            "dynamic eval()",
        ),
        (
            "def test_dynamic():\n    vars()['value'] = 1\n    assert value\n",
            "dynamic vars()",
        ),
    ],
)
def test_dynamic_resolution_is_nonblocking_and_incomplete(
    tmp_path: Path,
    source: str,
    reason: str,
) -> None:
    result = analyze_source(tmp_path, source)
    assert len(result.diagnostics) == 1
    diagnostic = result.diagnostics[0]
    assert diagnostic.code == "python_analysis_incomplete"
    assert diagnostic.blocking is False
    assert reason in diagnostic.message


def test_diagnostic_order_is_deterministic(tmp_path: Path) -> None:
    preview = make_preview(
        tmp_path,
        ("test_z.py", "create", b"def test_z():\n    assert zed\n"),
        ("test_a.py", "create", b"def test_a():\n    assert beta and alpha\n"),
    )
    first = PythonStaticAnalyzer().analyze(preview)
    second = PythonStaticAnalyzer().analyze(preview)
    assert first == second
    assert [(item.path, item.line, item.column) for item in first.diagnostics] == [
        ("test_a.py", 2, 12),
        ("test_a.py", 2, 21),
        ("test_z.py", 2, 12),
    ]


def test_per_file_and_total_diagnostic_limits_emit_truncation(
    tmp_path: Path,
) -> None:
    per_file = analyze_source(
        tmp_path,
        "def test_many():\n    assert one and two and three\n",
        limits=StaticAnalysisLimits(max_diagnostics_per_file=2),
    )
    assert len(per_file.diagnostics) == 2
    assert per_file.truncated
    assert any(item.code == "python_analysis_truncated" for item in per_file.diagnostics)

    preview = make_preview(
        tmp_path,
        ("test_a.py", "create", b"def test_a():\n    assert one\n"),
        ("test_b.py", "create", b"def test_b():\n    assert two\n"),
        ("test_c.py", "create", b"def test_c():\n    assert three\n"),
    )
    total = PythonStaticAnalyzer(
        StaticAnalysisLimits(max_total_diagnostics=2)
    ).analyze(preview)
    assert len(total.diagnostics) == 2
    assert total.truncated
    assert any(item.code == "python_analysis_truncated" for item in total.diagnostics)


def test_utf8_field_and_serialized_evidence_limits_are_exact(tmp_path: Path) -> None:
    source = "def test_many():\n    assert " + " and ".join(
        f"missing_{number}_α" for number in range(20)
    ) + "\n"
    limits = StaticAnalysisLimits(
        max_message_bytes=70,
        max_serialized_bytes=700,
    )
    result = analyze_source(tmp_path, source, limits=limits)
    payload = json.dumps(
        static_diagnostics_payload(result),
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    assert len(payload) <= limits.max_serialized_bytes
    assert all(
        len(item.path.encode("utf-8")) <= limits.max_path_bytes
        and len(item.code.encode("utf-8")) <= limits.max_code_bytes
        and len(item.message.encode("utf-8")) <= limits.max_message_bytes
        for item in result.diagnostics
    )
    assert result.truncated


def test_non_python_and_deleted_files_are_skipped(tmp_path: Path) -> None:
    preview = make_preview(
        tmp_path,
        ("test_data.txt", "create", b"not python"),
        ("test_deleted.py", "delete", None),
    )
    assert PythonStaticAnalyzer().analyze(preview).diagnostics == ()


def test_analysis_is_read_only(tmp_path: Path) -> None:
    existing = tmp_path / "test_existing.py"
    existing.write_bytes(b"def test_existing():\n    assert True\n")
    before = {
        path.relative_to(tmp_path).as_posix(): path.read_bytes()
        for path in tmp_path.rglob("*")
        if path.is_file()
    }
    preview = make_preview(
        tmp_path,
        (
            "test_existing.py",
            "modify",
            b"def test_existing():\n    assert missing\n",
        ),
        ("test_new.py", "create", b"def test_new():\n    assert missing\n"),
    )

    result = PythonStaticAnalyzer().analyze(preview)

    after = {
        path.relative_to(tmp_path).as_posix(): path.read_bytes()
        for path in tmp_path.rglob("*")
        if path.is_file()
    }
    assert result.has_blocking
    assert after == before
    assert not (tmp_path / "test_new.py").exists()


def test_analysis_uses_only_preview_outputs_without_rereading_targets(
    monkeypatch, tmp_path: Path
) -> None:
    target = tmp_path / "test_existing.py"
    target.write_text("def test_existing():\n    assert True\n")
    preview = make_preview(
        tmp_path,
        (
            "test_existing.py",
            "modify",
            b"def test_existing():\n    assert unresolved\n",
        ),
    )

    def forbidden_read(*args, **kwargs):
        raise AssertionError("Static analysis must not reread project files")

    monkeypatch.setattr(Path, "read_bytes", forbidden_read)
    result = PythonStaticAnalyzer().analyze(preview)
    assert result.has_blocking
