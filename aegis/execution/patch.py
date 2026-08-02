from __future__ import annotations

import re
from dataclasses import dataclass, replace


HUNK_HEADER = re.compile(
    r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(?: .*)?"
)
NO_NEWLINE_MARKER = r"\ No newline at end of file"


class PatchError(RuntimeError):
    """Raised when untrusted unified-diff data is unsafe or inapplicable."""


class HunkCountMismatchError(PatchError):
    """Raised when hunk body counts do not match an otherwise parseable header."""


@dataclass(frozen=True, slots=True)
class HunkLine:
    kind: str
    content: str
    no_newline: bool = False


@dataclass(frozen=True, slots=True)
class PatchHunk:
    old_start: int
    old_count: int
    new_start: int
    new_count: int
    lines: tuple[HunkLine, ...]


@dataclass(frozen=True, slots=True)
class UnifiedPatch:
    old_header: str
    new_header: str
    hunks: tuple[PatchHunk, ...]


@dataclass(frozen=True, slots=True)
class _TextLine:
    content: str
    ending: str


@dataclass(frozen=True, slots=True)
class _HunkCountRecord:
    line_index: int
    old_count: int
    new_count: int


def parse_unified_patch(
    patch: str,
    target_path: str,
    operation: str,
) -> UnifiedPatch:
    parsed, _, _ = _scan_unified_patch(
        patch,
        target_path,
        operation,
        allow_count_mismatch=False,
    )
    return parsed


def canonicalize_unified_diff_hunk_counts(
    patch: str,
    target_path: str,
    operation: str,
) -> str:
    _, count_records, has_count_mismatch = _scan_unified_patch(
        patch,
        target_path,
        operation,
        allow_count_mismatch=True,
    )
    if not has_count_mismatch:
        raise PatchError("Patch does not contain a hunk count mismatch.")

    logical_lines = patch.splitlines()
    physical_lines = patch.splitlines(keepends=True)
    if len(logical_lines) != len(physical_lines):
        raise PatchError("Patch line structure cannot be preserved safely.")

    canonical_lines = list(physical_lines)
    for record in count_records:
        logical = logical_lines[record.line_index]
        physical = physical_lines[record.line_index]
        if not physical.startswith(logical):
            raise PatchError("Patch line endings cannot be preserved safely.")
        header_match = HUNK_HEADER.fullmatch(logical)
        if header_match is None:
            raise PatchError(
                f"Malformed hunk header at patch line {record.line_index + 1}."
            )
        old_count_end = (
            header_match.end(2)
            if header_match.group(2) is not None
            else header_match.end(1)
        )
        new_count_end = (
            header_match.end(4)
            if header_match.group(4) is not None
            else header_match.end(3)
        )
        canonical_header = (
            logical[:header_match.end(1)]
            + f",{record.old_count}"
            + logical[old_count_end:header_match.end(3)]
            + f",{record.new_count}"
            + logical[new_count_end:]
        )
        canonical_lines[record.line_index] = (
            canonical_header + physical[len(logical):]
        )

    canonical_patch = "".join(canonical_lines)
    parse_unified_patch(canonical_patch, target_path, operation)
    return canonical_patch


def _scan_unified_patch(
    patch: str,
    target_path: str,
    operation: str,
    *,
    allow_count_mismatch: bool,
) -> tuple[UnifiedPatch, tuple[_HunkCountRecord, ...], bool]:
    if not isinstance(patch, str) or not patch or "\x00" in patch:
        raise PatchError("Patch must be non-empty UTF-8 text.")
    try:
        patch.encode("utf-8", errors="strict")
    except UnicodeEncodeError as exc:
        raise PatchError("Patch contains invalid Unicode data.") from exc

    lines = patch.splitlines()
    if len(lines) < 3 or not lines[0].startswith("--- "):
        raise PatchError("Patch must begin with an old-file header.")
    if not lines[1].startswith("+++ "):
        raise PatchError("Patch must contain a matching new-file header.")

    old_header = lines[0][4:].split("\t", 1)[0]
    new_header = lines[1][4:].split("\t", 1)[0]
    expected_headers = {
        "create": ("/dev/null", f"b/{target_path}"),
        "modify": (f"a/{target_path}", f"b/{target_path}"),
        "delete": (f"a/{target_path}", "/dev/null"),
    }
    try:
        expected_old, expected_new = expected_headers[operation]
    except KeyError as exc:
        raise PatchError(f"Unsupported patch operation: {operation}") from exc
    if (old_header, new_header) != (expected_old, expected_new):
        raise PatchError(
            "Patch headers do not exactly match the declared target and operation."
        )

    hunks: list[PatchHunk] = []
    count_records: list[_HunkCountRecord] = []
    has_count_mismatch = False
    index = 2
    changed_lines = 0
    while index < len(lines):
        header_index = index
        header_match = HUNK_HEADER.fullmatch(lines[index])
        if header_match is None:
            raise PatchError(
                f"Unexpected or multi-file patch data at line {index + 1}."
            )
        old_start = int(header_match.group(1))
        old_count = _count(header_match.group(2))
        new_start = int(header_match.group(3))
        new_count = _count(header_match.group(4))
        _validate_start(old_start, old_count, "old")
        _validate_start(new_start, new_count, "new")
        index += 1
        hunk_lines: list[HunkLine] = []
        while index < len(lines) and not lines[index].startswith("@@ "):
            line = lines[index]
            if line == NO_NEWLINE_MARKER:
                if not hunk_lines or hunk_lines[-1].no_newline:
                    raise PatchError("Misplaced no-newline marker.")
                hunk_lines[-1] = replace(hunk_lines[-1], no_newline=True)
                index += 1
                continue
            if line.startswith(("--- ", "+++ ")):
                raise PatchError("Multi-file patch headers are not allowed.")
            if not line or line[0] not in {" ", "+", "-"}:
                raise PatchError(
                    f"Malformed hunk line at patch line {index + 1}."
                )
            kind = line[0]
            if kind in {"+", "-"}:
                changed_lines += 1
            hunk_lines.append(HunkLine(kind, line[1:]))
            index += 1

        consumed_old = sum(line.kind in {" ", "-"} for line in hunk_lines)
        produced_new = sum(line.kind in {" ", "+"} for line in hunk_lines)
        if consumed_old != old_count or produced_new != new_count:
            has_count_mismatch = True
            if not allow_count_mismatch:
                raise HunkCountMismatchError(
                    "Hunk line counts do not match its header."
                )
        if not hunk_lines and (consumed_old or produced_new):
            raise PatchError("Hunk contains no patch lines.")
        effective_old_count = consumed_old if allow_count_mismatch else old_count
        effective_new_count = produced_new if allow_count_mismatch else new_count
        _validate_start(old_start, effective_old_count, "old")
        _validate_start(new_start, effective_new_count, "new")
        hunk = PatchHunk(
            old_start,
            effective_old_count,
            new_start,
            effective_new_count,
            tuple(hunk_lines),
        )
        if hunks:
            _validate_hunk_order(hunks[-1], hunk, len(hunks) + 1)
        hunks.append(hunk)
        count_records.append(
            _HunkCountRecord(
                header_index,
                consumed_old,
                produced_new,
            )
        )

    if not hunks:
        raise PatchError("Patch must contain at least one hunk.")
    if not changed_lines:
        raise PatchError("Patch does not contain a proposed change.")
    return (
        UnifiedPatch(old_header, new_header, tuple(hunks)),
        tuple(count_records),
        has_count_mismatch,
    )


def apply_unified_patch(
    patch: str,
    target_path: str,
    operation: str,
    preimage: bytes | None,
) -> bytes:
    parsed = parse_unified_patch(patch, target_path, operation)
    source_bytes = b"" if preimage is None else preimage
    try:
        source_text = source_bytes.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise PatchError("Patch target is not strict UTF-8 text.") from exc
    source = _split_text_lines(source_text)
    newline = _preferred_newline(source)
    output: list[_TextLine] = []
    cursor = 0

    for hunk_number, hunk in enumerate(parsed.hunks, start=1):
        old_position = _position(hunk.old_start, hunk.old_count)
        new_position = _position(hunk.new_start, hunk.new_count)
        if old_position < cursor:
            raise PatchError(f"Patch hunk {hunk_number} overlaps a prior hunk.")
        if old_position > len(source):
            raise PatchError(f"Patch hunk {hunk_number} starts beyond the file.")
        output.extend(source[cursor:old_position])
        if new_position != len(output):
            raise PatchError(
                f"Patch hunk {hunk_number} has ambiguous new-file coordinates."
            )
        cursor = old_position

        for patch_line in hunk.lines:
            if patch_line.kind in {" ", "-"}:
                if cursor >= len(source):
                    raise PatchError(
                        f"Patch hunk {hunk_number} is only partially applicable."
                    )
                current = source[cursor]
                if current.content != patch_line.content:
                    raise PatchError(
                        f"Patch hunk {hunk_number} context does not match."
                    )
                if patch_line.no_newline != (current.ending == ""):
                    raise PatchError(
                        f"Patch hunk {hunk_number} newline state does not match."
                    )
                cursor += 1
                if patch_line.kind == " ":
                    output.append(current)
            else:
                ending = "" if patch_line.no_newline else newline
                output.append(_TextLine(patch_line.content, ending))

    output.extend(source[cursor:])
    result = "".join(line.content + line.ending for line in output).encode("utf-8")
    if result == source_bytes:
        raise PatchError("Patch produces no content change.")
    if operation == "delete" and result:
        raise PatchError("Delete patch must remove all target content.")
    return result


def _count(value: str | None) -> int:
    return 1 if value is None else int(value)


def _validate_start(start: int, count: int, label: str) -> None:
    if count == 0:
        if start < 0:
            raise PatchError(f"Invalid {label}-file hunk start.")
    elif start < 1:
        raise PatchError(f"Invalid {label}-file hunk start.")


def _validate_hunk_order(
    previous: PatchHunk,
    current: PatchHunk,
    hunk_number: int,
) -> None:
    previous_old_end = _position(previous.old_start, previous.old_count) + (
        previous.old_count
    )
    previous_new_end = _position(previous.new_start, previous.new_count) + (
        previous.new_count
    )
    current_old_start = _position(current.old_start, current.old_count)
    current_new_start = _position(current.new_start, current.new_count)
    if (
        current_old_start < previous_old_end
        or current_new_start < previous_new_end
    ):
        raise PatchError(
            f"Patch hunk {hunk_number} overlaps or is out of order."
        )


def _position(start: int, count: int) -> int:
    return start if count == 0 else start - 1


def _split_text_lines(text: str) -> list[_TextLine]:
    result: list[_TextLine] = []
    for line in text.splitlines(keepends=True):
        if line.endswith("\r\n"):
            result.append(_TextLine(line[:-2], "\r\n"))
        elif line.endswith(("\n", "\r")):
            result.append(_TextLine(line[:-1], line[-1]))
        else:
            result.append(_TextLine(line, ""))
    return result


def _preferred_newline(lines: list[_TextLine]) -> str:
    counts: dict[str, int] = {}
    order: list[str] = []
    for line in lines:
        if not line.ending:
            continue
        if line.ending not in counts:
            counts[line.ending] = 0
            order.append(line.ending)
        counts[line.ending] += 1
    if not counts:
        return "\n"
    return max(order, key=lambda ending: counts[ending])
