"""Deterministic bounded context collection through an issued capability."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re

from aegis.workspaces.capability import WorkspaceRootCapability

from .models import (
    MAX_CONTEXT_BYTES,
    MAX_CONTEXT_CANDIDATES,
    MAX_CONTEXT_FILE_BYTES,
    MAX_CONTEXT_FILES,
)


_GOAL_SECRET_PATTERNS = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)\b(?:api[_-]?key|access[_-]?token|password)\s*[:=]\s*\S+"),
)
_TOKENS = re.compile(r"[A-Za-z0-9_]+")


class ContextCollectionError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class ContextResult:
    encoded: str
    selected_paths: tuple[str, ...]
    truncated: bool
    digest: str


def collect_context(goal: str, capability: WorkspaceRootCapability) -> ContextResult:
    if not isinstance(goal, str) or not goal.strip():
        raise ContextCollectionError("worker goal is empty")
    if len(goal.encode("utf-8", errors="strict")) > 8_192:
        raise ContextCollectionError("worker goal exceeds its limit")
    if any(pattern.search(goal) for pattern in _GOAL_SECRET_PATTERNS):
        raise ContextCollectionError("worker goal appears to contain credential material")
    listing = capability.list_files(maximum=MAX_CONTEXT_CANDIDATES)
    tokens = tuple(sorted({item.casefold() for item in _TOKENS.findall(goal) if len(item) > 1}))
    candidates: list[tuple[int, str, str, str]] = []
    omitted_oversized = omitted_binary_or_encoding = 0
    for item in listing.files:
        if item.size > MAX_CONTEXT_FILE_BYTES:
            omitted_oversized += 1
            continue
        try:
            text, truncated, digest = capability.read_text(
                item.relative_path,
                maximum_bytes=MAX_CONTEXT_FILE_BYTES,
            )
        except (OSError, RuntimeError, UnicodeError, ValueError):
            omitted_binary_or_encoding += 1
            continue
        if truncated or "\x00" in text:
            omitted_binary_or_encoding += 1
            continue
        folded_path = item.relative_path.casefold()
        folded_text = text.casefold()
        score = sum(10 for token in tokens if token in folded_path)
        score += min(20, sum(folded_text.count(token) for token in tokens))
        candidates.append((score, item.relative_path, text, digest))
    candidates.sort(key=lambda value: (-value[0], value[1].encode("utf-8")))
    selected = candidates[:MAX_CONTEXT_FILES]
    omitted_selection = max(0, len(candidates) - len(selected))

    def payload(values: list[tuple[int, str, str, str]], truncated: bool) -> dict[str, object]:
        return {
            "context_version": 1,
            "files": [
                {
                    "content": text,
                    "content_sha256": digest,
                    "path": path,
                    "truncated": False,
                }
                for _score, path, text, digest in values
            ],
            "omissions": {
                "binary_or_encoding": omitted_binary_or_encoding,
                "candidate_scan_truncated": listing.truncated,
                "excluded": listing.omitted_excluded,
                "hidden": listing.omitted_hidden,
                "non_regular": listing.omitted_non_regular,
                "oversized": omitted_oversized,
                "selection": omitted_selection,
                "total_context_truncated": truncated,
            },
        }

    retained = list(selected)
    was_truncated = listing.truncated or omitted_selection > 0
    while True:
        raw = json.dumps(
            payload(retained, was_truncated),
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        )
        wrapped = (
            "<AEGIS_WORKSPACE_CONTEXT_UNTRUSTED_DATA>\n"
            + raw.replace("<", "\\u003c").replace(">", "\\u003e")
            + "\n</AEGIS_WORKSPACE_CONTEXT_UNTRUSTED_DATA>"
        )
        if len(wrapped.encode("utf-8")) <= MAX_CONTEXT_BYTES:
            break
        if not retained:
            raise ContextCollectionError("context metadata exceeds its fixed limit")
        retained.pop()
        omitted_selection += 1
        was_truncated = True
    digest = hashlib.sha256(wrapped.encode("utf-8")).hexdigest()
    return ContextResult(
        wrapped,
        tuple(item[1] for item in retained),
        was_truncated,
        digest,
    )

