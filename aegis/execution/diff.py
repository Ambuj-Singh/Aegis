from __future__ import annotations

import difflib
from dataclasses import dataclass

from aegis.execution.patch import (
    NO_NEWLINE_MARKER,
    PatchError,
    apply_unified_patch,
    parse_unified_patch,
)


class DiffGenerationError(RuntimeError):
    """Raised when an exact deterministic unified diff cannot be produced."""


@dataclass(frozen=True, slots=True)
class _ContentLine:
    content: str
    ending: str


_UNSUPPORTED_LINE_SEPARATORS = (
    "\v",
    "\f",
    "\x1c",
    "\x1d",
    "\x1e",
    "\x85",
    "\u2028",
    "\u2029",
)


def generate_unified_diff(
    target_path: str,
    operation: str,
    original: bytes | None,
    desired: bytes | None,
    *,
    context_lines: int = 3,
) -> str:
    """Generate and verify a canonical patch without touching the filesystem."""
    if operation == "create":
        if original is not None or desired is None:
            raise DiffGenerationError(
                "Create diff requires an absent original and desired content."
            )
        old_header, new_header = "/dev/null", f"b/{target_path}"
    elif operation == "modify":
        if original is None or desired is None:
            raise DiffGenerationError(
                "Modify diff requires original and desired content."
            )
        old_header, new_header = f"a/{target_path}", f"b/{target_path}"
    elif operation == "delete":
        if original is None or desired is not None:
            raise DiffGenerationError(
                "Delete diff requires original content and no desired content."
            )
        old_header, new_header = f"a/{target_path}", "/dev/null"
    else:
        raise DiffGenerationError(f"Unsupported diff operation: {operation}")

    if context_lines < 0:
        raise DiffGenerationError("context_lines must not be negative.")

    old_bytes = b"" if original is None else original
    new_bytes = b"" if desired is None else desired
    old_lines = _decode_lines(old_bytes, "original")
    new_lines = _decode_lines(new_bytes, "desired")
    if old_bytes == new_bytes:
        if operation == "create":
            raise DiffGenerationError(
                "Empty-file creation is not representable by the strict patch format."
            )
        if operation == "delete":
            raise DiffGenerationError(
                "Empty-file deletion is not representable by the strict patch format."
            )
        raise DiffGenerationError("Desired content is identical to the original.")

    matcher = difflib.SequenceMatcher(
        None,
        old_lines,
        new_lines,
        autojunk=False,
    )
    groups = tuple(matcher.get_grouped_opcodes(context_lines))
    if not groups:
        raise DiffGenerationError("Desired content does not produce a patch hunk.")

    output = [f"--- {old_header}\n", f"+++ {new_header}\n"]
    for group in groups:
        old_start = group[0][1]
        old_stop = group[-1][2]
        new_start = group[0][3]
        new_stop = group[-1][4]
        output.append(
            "@@ "
            f"-{_format_range(old_start, old_stop)} "
            f"+{_format_range(new_start, new_stop)} @@\n"
        )
        for tag, old_first, old_last, new_first, new_last in group:
            if tag == "equal":
                _append_lines(output, " ", old_lines[old_first:old_last])
            elif tag == "delete":
                _append_lines(output, "-", old_lines[old_first:old_last])
            elif tag == "insert":
                _append_lines(output, "+", new_lines[new_first:new_last])
            elif tag == "replace":
                _append_lines(output, "-", old_lines[old_first:old_last])
                _append_lines(output, "+", new_lines[new_first:new_last])
            else:  # pragma: no cover - guarded by difflib's documented contract
                raise DiffGenerationError(f"Unsupported diff opcode: {tag}")

    patch = "".join(output)
    try:
        parse_unified_patch(patch, target_path, operation)
        actual = apply_unified_patch(patch, target_path, operation, original)
    except PatchError as exc:
        raise DiffGenerationError(
            f"Generated patch failed strict validation: {exc}"
        ) from exc
    if actual != new_bytes:
        raise DiffGenerationError(
            "Desired content cannot be represented exactly by the current patch "
            "format without changing newline bytes."
        )
    return patch


def _decode_lines(data: bytes, label: str) -> tuple[_ContentLine, ...]:
    try:
        text = data.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise DiffGenerationError(
            f"The {label} content is not strict UTF-8."
        ) from exc

    result: list[_ContentLine] = []
    for physical in text.splitlines(keepends=True):
        if physical.endswith("\r\n"):
            line = _ContentLine(physical[:-2], "\r\n")
        elif physical.endswith("\n"):
            line = _ContentLine(physical[:-1], "\n")
        elif physical.endswith("\r"):
            line = _ContentLine(physical[:-1], "\r")
        elif physical.endswith(_UNSUPPORTED_LINE_SEPARATORS):
            raise DiffGenerationError(
                f"The {label} content contains an unsupported line separator."
            )
        else:
            line = _ContentLine(physical, "")
        result.append(line)
    if any(not line.ending for line in result[:-1]):
        raise DiffGenerationError(
            f"The {label} content has an unrepresentable embedded line ending."
        )
    return tuple(result)


def _format_range(start: int, stop: int) -> str:
    count = stop - start
    display_start = start if count == 0 else start + 1
    return f"{display_start},{count}"


def _append_lines(
    output: list[str],
    prefix: str,
    lines: tuple[_ContentLine, ...],
) -> None:
    for line in lines:
        output.append(f"{prefix}{line.content}\n")
        if not line.ending:
            output.append(f"{NO_NEWLINE_MARKER}\n")
