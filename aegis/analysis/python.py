from __future__ import annotations

import ast
import builtins
import json
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from aegis.execution.models import ExecutionPreview


DEFAULT_MAX_DIAGNOSTICS_PER_FILE = 25
DEFAULT_MAX_TOTAL_DIAGNOSTICS = 100
DEFAULT_MAX_DIAGNOSTIC_PATH_BYTES = 512
DEFAULT_MAX_DIAGNOSTIC_CODE_BYTES = 64
DEFAULT_MAX_DIAGNOSTIC_MESSAGE_BYTES = 500
DEFAULT_MAX_SERIALIZED_DIAGNOSTIC_BYTES = 50_000

SYNTAX_ERROR = "python_syntax_error"
UNRESOLVED_NAME = "python_unresolved_name"
ANALYSIS_INCOMPLETE = "python_analysis_incomplete"
ANALYSIS_TRUNCATED = "python_analysis_truncated"

_IMPLICIT_NAMES = frozenset({"__builtins__", "__file__", "__name__", "__package__"})
_DYNAMIC_CALLS = frozenset(
    {"__import__", "compile", "eval", "exec", "globals", "locals", "vars"}
)


@dataclass(frozen=True, slots=True)
class StaticAnalysisLimits:
    max_diagnostics_per_file: int = DEFAULT_MAX_DIAGNOSTICS_PER_FILE
    max_total_diagnostics: int = DEFAULT_MAX_TOTAL_DIAGNOSTICS
    max_path_bytes: int = DEFAULT_MAX_DIAGNOSTIC_PATH_BYTES
    max_code_bytes: int = DEFAULT_MAX_DIAGNOSTIC_CODE_BYTES
    max_message_bytes: int = DEFAULT_MAX_DIAGNOSTIC_MESSAGE_BYTES
    max_serialized_bytes: int = DEFAULT_MAX_SERIALIZED_DIAGNOSTIC_BYTES

    def __post_init__(self) -> None:
        for name in self.__dataclass_fields__:
            if getattr(self, name) < 1:
                raise ValueError(f"{name} must be a positive integer.")
        if self.max_serialized_bytes < 256:
            raise ValueError("max_serialized_bytes must be at least 256 bytes.")


@dataclass(frozen=True, slots=True)
class StaticDiagnostic:
    path: str
    line: int
    column: int
    code: str
    message: str
    blocking: bool


@dataclass(frozen=True, slots=True)
class StaticAnalysisResult:
    diagnostics: tuple[StaticDiagnostic, ...]
    truncated: bool = False

    @property
    def has_blocking(self) -> bool:
        return any(item.blocking for item in self.diagnostics)


def static_diagnostics_payload(result: StaticAnalysisResult) -> dict[str, Any]:
    return {
        "diagnostics": [
            {
                "blocking": item.blocking,
                "code": item.code,
                "column": item.column,
                "line": item.line,
                "message": item.message,
                "path": item.path,
            }
            for item in result.diagnostics
        ],
        "truncated": result.truncated,
    }


class PythonStaticAnalyzer:
    """Conservative diagnostics over exact in-memory executor outputs."""

    def __init__(self, limits: StaticAnalysisLimits | None = None) -> None:
        self.limits = limits or StaticAnalysisLimits()

    def analyze(self, preview: ExecutionPreview) -> StaticAnalysisResult:
        if not isinstance(preview, ExecutionPreview):
            raise RuntimeError("Static analysis requires a complete execution preview.")

        diagnostics: list[StaticDiagnostic] = []
        truncated = False
        for prepared in preview.changes:
            if prepared.change.operation not in {"create", "modify"}:
                continue
            if not prepared.change.path.casefold().endswith(".py"):
                continue
            if prepared.output is None:
                raise RuntimeError("Python analysis received a missing prepared output.")
            file_diagnostics, file_truncated = self._analyze_file(
                prepared.change.path,
                prepared.output,
            )
            diagnostics.extend(file_diagnostics)
            truncated = truncated or file_truncated

        diagnostics.sort(key=_diagnostic_key)
        if len(diagnostics) > self.limits.max_total_diagnostics:
            omitted = diagnostics[self.limits.max_total_diagnostics - 1]
            diagnostics = diagnostics[: self.limits.max_total_diagnostics - 1]
            diagnostics.append(
                self._bounded_diagnostic(
                    omitted.path,
                    omitted.line,
                    omitted.column,
                    ANALYSIS_TRUNCATED,
                    "Static diagnostics were truncated at the total count limit.",
                    False,
                )
            )
            truncated = True

        diagnostics.sort(key=_diagnostic_key)
        diagnostics, serialized_truncated = self._bound_serialized(diagnostics)
        truncated = truncated or serialized_truncated
        result = StaticAnalysisResult(tuple(diagnostics), truncated)
        encoded = _payload_bytes(result)
        if encoded > self.limits.max_serialized_bytes:
            raise RuntimeError("Serialized static diagnostics exceed their limit.")
        return result

    def analyze_contents(
        self,
        files: tuple[tuple[str, bytes], ...],
    ) -> StaticAnalysisResult:
        """Analyze only supplied complete bytes; never resolve or import anything."""

        if type(files) is not tuple or len(files) > 10:
            raise RuntimeError("in-memory static analysis input is invalid")
        diagnostics: list[StaticDiagnostic] = []
        truncated = False
        seen: set[str] = set()
        for item in files:
            if type(item) is not tuple or len(item) != 2:
                raise RuntimeError("in-memory static analysis file is malformed")
            path, output = item
            if not isinstance(path, str) or not isinstance(output, bytes) or path in seen:
                raise RuntimeError("in-memory static analysis file is malformed")
            seen.add(path)
            if not path.casefold().endswith(".py"):
                continue
            file_diagnostics, file_truncated = self._analyze_file(path, output)
            diagnostics.extend(file_diagnostics)
            truncated = truncated or file_truncated
        diagnostics.sort(key=_diagnostic_key)
        if len(diagnostics) > self.limits.max_total_diagnostics:
            omitted = diagnostics[self.limits.max_total_diagnostics - 1]
            diagnostics = diagnostics[: self.limits.max_total_diagnostics - 1]
            diagnostics.append(
                self._bounded_diagnostic(
                    omitted.path,
                    omitted.line,
                    omitted.column,
                    ANALYSIS_TRUNCATED,
                    "Static diagnostics were truncated at the total count limit.",
                    False,
                )
            )
            truncated = True
        diagnostics.sort(key=_diagnostic_key)
        diagnostics, serialized_truncated = self._bound_serialized(diagnostics)
        result = StaticAnalysisResult(tuple(diagnostics), truncated or serialized_truncated)
        if _payload_bytes(result) > self.limits.max_serialized_bytes:
            raise RuntimeError("Serialized static diagnostics exceed their limit.")
        return result

    def _analyze_file(
        self,
        relative_path: str,
        output: bytes,
    ) -> tuple[list[StaticDiagnostic], bool]:
        bounded_path, path_truncated = _truncate_utf8(
            relative_path,
            self.limits.max_path_bytes,
        )
        if path_truncated:
            return [
                self._bounded_diagnostic(
                    bounded_path,
                    0,
                    0,
                    ANALYSIS_INCOMPLETE,
                    "Python analysis was skipped because the relative path exceeds "
                    "the diagnostic path limit.",
                    False,
                )
            ], True
        if PurePosixPath(relative_path).is_absolute():
            raise RuntimeError("Static diagnostic path must remain relative.")
        try:
            source = output.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            return [
                self._bounded_diagnostic(
                    relative_path,
                    0,
                    0,
                    ANALYSIS_INCOMPLETE,
                    "Python analysis was skipped because output was not strict UTF-8.",
                    False,
                )
            ], False
        try:
            tree = ast.parse(source, filename=relative_path)
        except SyntaxError as exc:
            message = f"Python syntax error: {exc.msg}."
            return [
                self._bounded_diagnostic(
                    relative_path,
                    exc.lineno or 0,
                    exc.offset or 0,
                    SYNTAX_ERROR,
                    message,
                    True,
                )
            ], False

        if not _is_test_path(relative_path):
            return [], False
        incomplete = _dynamic_incomplete_reason(tree)
        if incomplete is not None:
            node, reason = incomplete
            return [
                self._bounded_diagnostic(
                    relative_path,
                    getattr(node, "lineno", 0),
                    getattr(node, "col_offset", -1) + 1,
                    ANALYSIS_INCOMPLETE,
                    reason,
                    False,
                )
            ], False

        module_bindings = _scope_bindings(tree.body)
        known_module = set(dir(builtins)) | set(_IMPLICIT_NAMES) | module_bindings
        unresolved: list[tuple[ast.Name, str]] = []
        visitor = _ScopeVisitor(
            known_module,
            unresolved,
            current_names=module_bindings,
            check_loads=True,
        )
        visitor.visit_module(tree)
        raw = [
            self._bounded_diagnostic(
                relative_path,
                node.lineno,
                node.col_offset + 1,
                UNRESOLVED_NAME,
                f"Direct name '{name}' is referenced but is not imported or defined.",
                True,
            )
            for node, name in unresolved
        ]
        raw.sort(key=_diagnostic_key)
        if len(raw) <= self.limits.max_diagnostics_per_file:
            return raw, False
        kept = raw[: self.limits.max_diagnostics_per_file - 1]
        omitted = raw[self.limits.max_diagnostics_per_file - 1]
        kept.append(
            self._bounded_diagnostic(
                relative_path,
                omitted.line,
                omitted.column,
                ANALYSIS_TRUNCATED,
                "Static diagnostics were truncated at the per-file count limit.",
                False,
            )
        )
        kept.sort(key=_diagnostic_key)
        return kept, True

    def _bounded_diagnostic(
        self,
        path: str,
        line: int,
        column: int,
        code: str,
        message: str,
        blocking: bool,
    ) -> StaticDiagnostic:
        bounded_path, _ = _truncate_utf8(path, self.limits.max_path_bytes)
        bounded_code, _ = _truncate_utf8(code, self.limits.max_code_bytes)
        bounded_message, _ = _truncate_utf8(
            message,
            self.limits.max_message_bytes,
        )
        return StaticDiagnostic(
            bounded_path,
            max(line, 0),
            max(column, 0),
            bounded_code,
            bounded_message,
            blocking,
        )

    def _bound_serialized(
        self,
        diagnostics: list[StaticDiagnostic],
    ) -> tuple[list[StaticDiagnostic], bool]:
        candidate = StaticAnalysisResult(tuple(diagnostics), False)
        if _payload_bytes(candidate) <= self.limits.max_serialized_bytes:
            return diagnostics, False

        retained = list(diagnostics)
        while retained:
            omitted = retained.pop()
            truncation = self._bounded_diagnostic(
                omitted.path,
                omitted.line,
                omitted.column,
                ANALYSIS_TRUNCATED,
                "Static diagnostic evidence was truncated at its byte limit.",
                False,
            )
            bounded = sorted([*retained, truncation], key=_diagnostic_key)
            candidate = StaticAnalysisResult(tuple(bounded), True)
            if _payload_bytes(candidate) <= self.limits.max_serialized_bytes:
                return bounded, True
        raise RuntimeError(
            "Static diagnostic byte limit is too small for truncation evidence."
        )


class _BindingCollector(ast.NodeVisitor):
    def __init__(self) -> None:
        self.names: set[str] = set()

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, ast.Store):
            self.names.add(node.id)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self.names.add(alias.asname or alias.name.split(".", 1)[0])

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        for alias in node.names:
            if alias.name != "*":
                self.names.add(alias.asname or alias.name)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self.names.add(node.name)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.names.add(node.name)

    def visit_Lambda(self, node: ast.Lambda) -> None:
        return

    def visit_ListComp(self, node: ast.ListComp) -> None:
        self._collect_named_expressions(node)

    visit_SetComp = visit_ListComp
    visit_DictComp = visit_ListComp
    visit_GeneratorExp = visit_ListComp

    def _collect_named_expressions(self, node: ast.AST) -> None:
        for item in ast.walk(node):
            if isinstance(item, ast.NamedExpr):
                self.visit(item.target)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.name:
            self.names.add(node.name)
        for statement in node.body:
            self.visit(statement)

    def visit_MatchAs(self, node: ast.MatchAs) -> None:
        if node.name:
            self.names.add(node.name)
        if node.pattern is not None:
            self.visit(node.pattern)

    def visit_MatchStar(self, node: ast.MatchStar) -> None:
        if node.name:
            self.names.add(node.name)

    def visit_MatchMapping(self, node: ast.MatchMapping) -> None:
        if node.rest:
            self.names.add(node.rest)
        self.generic_visit(node)


def _scope_bindings(body: list[ast.stmt]) -> set[str]:
    collector = _BindingCollector()
    for statement in body:
        collector.visit(statement)
    return collector.names


def _argument_names(arguments: ast.arguments) -> set[str]:
    result = {
        argument.arg
        for argument in (
            *arguments.posonlyargs,
            *arguments.args,
            *arguments.kwonlyargs,
        )
    }
    if arguments.vararg is not None:
        result.add(arguments.vararg.arg)
    if arguments.kwarg is not None:
        result.add(arguments.kwarg.arg)
    return result


class _ScopeVisitor(ast.NodeVisitor):
    def __init__(
        self,
        module_names: set[str],
        unresolved: list[tuple[ast.Name, str]],
        *,
        function_scopes: tuple[set[str], ...] = (),
        current_names: set[str] | None = None,
        check_loads: bool = False,
        class_scope: bool = False,
    ) -> None:
        self.module_names = module_names
        self.unresolved = unresolved
        self.function_scopes = function_scopes
        self.current_names = current_names or set()
        self.check_loads = check_loads
        self.class_scope = class_scope

    @property
    def known_names(self) -> set[str]:
        result = set(self.module_names)
        for scope in self.function_scopes:
            result.update(scope)
        result.update(self.current_names)
        return result

    def visit_module(self, node: ast.Module) -> None:
        for statement in node.body:
            self.visit(statement)

    def visit_Name(self, node: ast.Name) -> None:
        if (
            self.check_loads
            and isinstance(node.ctx, ast.Load)
            and node.id not in self.known_names
        ):
            self.unresolved.append((node, node.id))

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_definition_expressions(node)
        local = _scope_bindings(node.body) | _argument_names(node.args)
        enclosing = self.function_scopes
        if not self.class_scope:
            enclosing = (*enclosing, self.current_names)
        child = _ScopeVisitor(
            self.module_names,
            self.unresolved,
            function_scopes=enclosing,
            current_names=local,
            check_loads=True,
        )
        for statement in node.body:
            child.visit(statement)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Lambda(self, node: ast.Lambda) -> None:
        local = _argument_names(node.args)
        enclosing = self.function_scopes
        if not self.class_scope:
            enclosing = (*enclosing, self.current_names)
        child = _ScopeVisitor(
            self.module_names,
            self.unresolved,
            function_scopes=enclosing,
            current_names=local,
            check_loads=True,
        )
        child.visit(node.body)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        for decorator in node.decorator_list:
            self.visit(decorator)
        for base in node.bases:
            self.visit(base)
        for keyword in node.keywords:
            self.visit(keyword.value)
        enclosing_functions = self.function_scopes
        if self.check_loads and not self.class_scope:
            enclosing_functions = (*enclosing_functions, self.current_names)
        class_visitor = _ScopeVisitor(
            self.module_names,
            self.unresolved,
            function_scopes=enclosing_functions,
            current_names=_scope_bindings(node.body),
            check_loads=self.check_loads,
            class_scope=True,
        )
        for statement in node.body:
            class_visitor.visit(statement)

    def visit_ListComp(self, node: ast.ListComp) -> None:
        self._visit_comprehension(node.generators, (node.elt,))

    def visit_SetComp(self, node: ast.SetComp) -> None:
        self._visit_comprehension(node.generators, (node.elt,))

    def visit_GeneratorExp(self, node: ast.GeneratorExp) -> None:
        self._visit_comprehension(node.generators, (node.elt,))

    def visit_DictComp(self, node: ast.DictComp) -> None:
        self._visit_comprehension(node.generators, (node.key, node.value))

    def _visit_comprehension(
        self,
        generators: list[ast.comprehension],
        values: tuple[ast.expr, ...],
    ) -> None:
        if not generators:
            return
        self.visit(generators[0].iter)
        target_names: set[str] = set()
        for generator in generators:
            target_names.update(_target_names(generator.target))
        enclosing = self.function_scopes
        if not self.class_scope:
            enclosing = (*enclosing, self.current_names)
        child = _ScopeVisitor(
            self.module_names,
            self.unresolved,
            function_scopes=enclosing,
            current_names=target_names,
            check_loads=self.check_loads,
        )
        for index, generator in enumerate(generators):
            if index:
                child.visit(generator.iter)
            for condition in generator.ifs:
                child.visit(condition)
        for value in values:
            child.visit(value)

    def _visit_definition_expressions(
        self,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
    ) -> None:
        for decorator in node.decorator_list:
            self.visit(decorator)
        for default in (*node.args.defaults, *node.args.kw_defaults):
            if default is not None:
                self.visit(default)


def _target_names(node: ast.AST) -> set[str]:
    return {
        item.id
        for item in ast.walk(node)
        if isinstance(item, ast.Name) and isinstance(item.ctx, ast.Store)
    }


def _dynamic_incomplete_reason(
    tree: ast.AST,
) -> tuple[ast.AST, str] | None:
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and any(
            alias.name == "*" for alias in node.names
        ):
            return (
                node,
                "Direct-name analysis is incomplete because the file uses a "
                "wildcard import.",
            )
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in _DYNAMIC_CALLS
        ):
            return (
                node,
                "Direct-name analysis is incomplete because the file uses "
                f"dynamic {node.func.id}().",
            )
    return None


def _is_test_path(path: str) -> bool:
    value = PurePosixPath(path)
    name = value.name.casefold()
    return (
        name.startswith("test_")
        or name.endswith("_test.py")
        or any(part.casefold() in {"test", "tests"} for part in value.parts[:-1])
    )


def _diagnostic_key(item: StaticDiagnostic) -> tuple[str, int, int, str, str]:
    return (item.path, item.line, item.column, item.code, item.message)


def _payload_bytes(result: StaticAnalysisResult) -> int:
    serialized = json.dumps(
        static_diagnostics_payload(result),
        ensure_ascii=True,
        separators=(",", ":"),
        sort_keys=True,
    )
    return len(serialized.encode("utf-8"))


def _truncate_utf8(value: str, limit: int) -> tuple[str, bool]:
    encoded = value.encode("utf-8")
    if len(encoded) <= limit:
        return value, False
    return encoded[:limit].decode("utf-8", errors="ignore"), True
