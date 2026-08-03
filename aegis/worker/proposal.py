"""Strict proposal parsing and Aegis-authored deterministic diffs."""

from __future__ import annotations

import hashlib
import json
import math
import unicodedata
from typing import Any

from aegis.execution.diff import DiffGenerationError, generate_unified_diff
from aegis.runs.store import canonical_json_bytes
from aegis.workspaces.capability import WorkspaceRootCapability

from .models import (
    MAX_FILE_CONTENT_BYTES,
    MAX_FILE_DIFF_BYTES,
    MAX_PROPOSAL_CHANGES,
    MAX_PROPOSAL_DECODED_BYTES,
    MAX_PROPOSAL_JSON_ARRAY_ITEMS,
    MAX_PROPOSAL_JSON_DEPTH,
    MAX_PROPOSAL_JSON_OBJECTS,
    MAX_PROPOSAL_JSON_STRINGS,
    MAX_PROPOSAL_PATH_BYTES,
    MAX_PROPOSAL_RESPONSE_BYTES,
    MAX_PROPOSAL_STRING_BYTES,
    MAX_REASON_BYTES,
    MAX_RISK_BYTES,
    MAX_RISKS,
    MAX_SUMMARY_BYTES,
    MAX_TOTAL_CONTENT_BYTES,
    MAX_TOTAL_DIFF_BYTES,
    MAX_VALIDATION_REQUESTS,
    ProductionProposal,
    ProposalOperation,
    ProposedChange,
    ValidationRequest,
)


class ProposalError(RuntimeError):
    pass


def _duplicate_reject(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ProposalError("proposal JSON contains a duplicate object key")
        result[key] = value
    return result


def _nonfinite(value: str) -> None:
    raise ProposalError("proposal JSON contains a nonfinite number")


def _walk_bounds(value: Any, depth: int = 1) -> tuple[int, int, int, int]:
    if depth > MAX_PROPOSAL_JSON_DEPTH:
        raise ProposalError("proposal JSON exceeds its nesting-depth limit")
    objects = arrays = strings = array_items = 0
    if isinstance(value, dict):
        objects = 1
        if len(value) > MAX_PROPOSAL_JSON_ARRAY_ITEMS:
            raise ProposalError("proposal object has too many fields")
        for key, item in value.items():
            strings += 1
            if len(key.encode("utf-8", errors="strict")) > MAX_PROPOSAL_STRING_BYTES:
                raise ProposalError("proposal key exceeds its string limit")
            child = _walk_bounds(item, depth + 1)
            objects += child[0]
            arrays += child[1]
            strings += child[2]
            array_items += child[3]
    elif isinstance(value, list):
        arrays = 1
        array_items = len(value)
        if len(value) > MAX_PROPOSAL_JSON_ARRAY_ITEMS:
            raise ProposalError("proposal array exceeds its item limit")
        for item in value:
            child = _walk_bounds(item, depth + 1)
            objects += child[0]
            arrays += child[1]
            strings += child[2]
            array_items += child[3]
    elif isinstance(value, str):
        strings = 1
        if len(value.encode("utf-8", errors="strict")) > MAX_PROPOSAL_STRING_BYTES:
            raise ProposalError("proposal string exceeds its byte limit")
    elif isinstance(value, float) and not math.isfinite(value):
        raise ProposalError("proposal contains a nonfinite number")
    if objects > MAX_PROPOSAL_JSON_OBJECTS:
        raise ProposalError("proposal exceeds its object-count limit")
    if strings > MAX_PROPOSAL_JSON_STRINGS:
        raise ProposalError("proposal exceeds its string-count limit")
    if array_items > MAX_PROPOSAL_JSON_ARRAY_ITEMS:
        raise ProposalError("proposal exceeds its aggregate array-item limit")
    return objects, arrays, strings, array_items


def _display(value: Any, label: str, maximum: int) -> str:
    if not isinstance(value, str):
        raise ProposalError(f"proposal {label} must be text")
    sanitized = "".join(" " if ord(c) < 32 or ord(c) == 127 else c for c in value).strip()
    if not sanitized or len(sanitized.encode("utf-8")) > maximum:
        raise ProposalError(f"proposal {label} is empty or oversized")
    return sanitized


def parse_proposal(raw: bytes, capability: WorkspaceRootCapability) -> ProductionProposal:
    if not isinstance(raw, bytes) or not 1 <= len(raw) <= MAX_PROPOSAL_RESPONSE_BYTES:
        raise ProposalError("model response is empty or oversized")
    try:
        text = raw.decode("utf-8", errors="strict")
        payload = json.loads(
            text,
            object_pairs_hook=_duplicate_reject,
            parse_constant=_nonfinite,
        )
    except ProposalError:
        raise
    except (UnicodeError, json.JSONDecodeError, ValueError, TypeError) as exc:
        raise ProposalError("model response is not strict proposal JSON") from exc
    if not isinstance(payload, dict):
        raise ProposalError("proposal root must be an object")
    try:
        _walk_bounds(payload)
        decoded = canonical_json_bytes(payload)
    except (UnicodeError, ValueError, TypeError) as exc:
        raise ProposalError("proposal contains invalid Unicode or values") from exc
    if len(decoded) > MAX_PROPOSAL_DECODED_BYTES:
        raise ProposalError("decoded proposal exceeds its byte limit")
    if set(payload) != {"schema_version", "summary", "changes", "validation_requests", "risks"}:
        raise ProposalError("proposal root fields are invalid")
    if payload["schema_version"] != 1 or isinstance(payload["schema_version"], bool):
        raise ProposalError("proposal schema version is unsupported")
    summary = _display(payload["summary"], "summary", MAX_SUMMARY_BYTES)
    raw_changes = payload["changes"]
    if not isinstance(raw_changes, list) or not 1 <= len(raw_changes) <= MAX_PROPOSAL_CHANGES:
        raise ProposalError("proposal change count is invalid")
    changes: list[ProposedChange] = []
    seen: set[str] = set()
    total_content = total_diff = 0
    digest_payload: list[dict[str, object]] = []
    for index, item in enumerate(raw_changes, 1):
        if not isinstance(item, dict) or set(item) != {"path", "operation", "reason", "content"}:
            raise ProposalError(f"proposal change {index} fields are invalid")
        if not isinstance(item["path"], str):
            raise ProposalError(f"proposal change {index} path must be text")
        path = unicodedata.normalize("NFC", item["path"])
        if path != item["path"]:
            item = dict(item)
            item["path"] = path
        if not path or len(path.encode("utf-8")) > MAX_PROPOSAL_PATH_BYTES:
            raise ProposalError(f"proposal change {index} path is invalid")
        if path in seen:
            raise ProposalError("proposal contains duplicate normalized targets")
        seen.add(path)
        try:
            operation = ProposalOperation(item["operation"])
        except (ValueError, TypeError) as exc:
            raise ProposalError(f"proposal change {index} operation is invalid") from exc
        reason = _display(item["reason"], f"change {index} reason", MAX_REASON_BYTES)
        try:
            exists, preimage_digest, size = capability.inspect_target(path, operation.value)
        except Exception as exc:
            raise ProposalError(f"proposal change {index} target is unsafe") from exc
        original: bytes | None = None
        if operation is ProposalOperation.CREATE:
            if exists:
                raise ProposalError("create proposal target exists")
        else:
            if not exists or size > MAX_FILE_CONTENT_BYTES:
                raise ProposalError("modify/delete target is absent or oversized")
            try:
                original_text, truncated, observed_digest = capability.read_text(
                    path, maximum_bytes=MAX_FILE_CONTENT_BYTES
                )
            except Exception as exc:
                raise ProposalError("proposal preimage cannot be read safely") from exc
            if truncated or observed_digest != preimage_digest:
                raise ProposalError("proposal preimage changed during validation")
            original = original_text.encode("utf-8")
        content_value = item["content"]
        desired: bytes | None
        if operation is ProposalOperation.DELETE:
            if content_value is not None:
                raise ProposalError("delete proposal content must be null")
            desired = None
        else:
            if not isinstance(content_value, str):
                raise ProposalError("create/modify proposal content must be text")
            try:
                desired = content_value.encode("utf-8", errors="strict")
            except UnicodeError as exc:
                raise ProposalError("proposal content is not strict UTF-8") from exc
            if len(desired) > MAX_FILE_CONTENT_BYTES:
                raise ProposalError("proposal file content exceeds its limit")
            total_content += len(desired)
            if total_content > MAX_TOTAL_CONTENT_BYTES:
                raise ProposalError("proposal aggregate content exceeds its limit")
        try:
            diff = generate_unified_diff(path, operation.value, original, desired)
        except DiffGenerationError as exc:
            raise ProposalError("proposal cannot be represented by a deterministic diff") from exc
        diff_bytes = len(diff.encode("utf-8"))
        if diff_bytes > MAX_FILE_DIFF_BYTES:
            raise ProposalError("generated file diff exceeds its limit")
        total_diff += diff_bytes
        if total_diff > MAX_TOTAL_DIFF_BYTES:
            raise ProposalError("generated aggregate diff exceeds its limit")
        changes.append(ProposedChange(path, operation, reason, desired, preimage_digest, diff))
        digest_payload.append(
            {
                "content_sha256": None if desired is None else hashlib.sha256(desired).hexdigest(),
                "operation": operation.value,
                "path": path,
                "preimage_sha256": preimage_digest,
                "reason": reason,
            }
        )
    raw_validation = payload["validation_requests"]
    if not isinstance(raw_validation, list) or len(raw_validation) > MAX_VALIDATION_REQUESTS:
        raise ProposalError("proposal validation request count is invalid")
    validations: list[ValidationRequest] = []
    for item in raw_validation:
        if not isinstance(item, dict) or set(item) not in (
            {"recipe", "paths"}, {"recipe"}
        ):
            raise ProposalError("validation request fields are invalid")
        if item["recipe"] not in {"python_syntax", "python_pytest_explicit_v1"}:
            raise ProposalError("validation recipe is unsupported")
        if item["recipe"] == "python_pytest_explicit_v1":
            if set(item) != {"recipe"}:
                raise ProposalError("behavioral validation paths are selected only by Aegis")
            validations.append(ValidationRequest(item["recipe"], ()))
            continue
        if set(item) != {"recipe", "paths"} or not isinstance(item["paths"], list):
            raise ProposalError("syntax validation paths are invalid")
        paths = tuple(unicodedata.normalize("NFC", value) for value in item["paths"] if isinstance(value, str))
        if len(paths) != len(item["paths"]) or not paths or len(paths) > MAX_PROPOSAL_CHANGES:
            raise ProposalError("validation paths are invalid")
        if len(set(paths)) != len(paths) or any(path not in seen for path in paths):
            raise ProposalError("validation paths must be unique proposal targets")
        validations.append(ValidationRequest("python_syntax", paths))
    raw_risks = payload["risks"]
    if not isinstance(raw_risks, list) or len(raw_risks) > MAX_RISKS:
        raise ProposalError("proposal risk count is invalid")
    risks = tuple(_display(value, "risk", MAX_RISK_BYTES) for value in raw_risks)
    proposal_digest = hashlib.sha256(
        b"AEGIS-PRODUCTION-PROPOSAL-V1\x00"
        + canonical_json_bytes(
            {
                "changes": digest_payload,
                "risks": list(risks),
                "schema_version": 1,
                "summary": summary,
                "validation_requests": [
                    {"paths": list(item.paths), "recipe": item.recipe} for item in validations
                ],
            }
        )
    ).hexdigest()
    return ProductionProposal(summary, tuple(changes), tuple(validations), risks, proposal_digest)
