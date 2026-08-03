"""Copied immutable validation-input projection."""

from __future__ import annotations

import hashlib
from pathlib import Path

from aegis.runs.store import canonical_json_bytes
from aegis.workspaces.models import ProjectionLimits
from aegis.workspaces.snapshot import SnapshotBackend, SnapshotManifest

from .models import (
    MAX_PROJECTED_BYTES,
    MAX_PROJECTED_DIRECTORIES,
    MAX_PROJECTED_FILE_BYTES,
    MAX_PROJECTED_FILES,
)


def copy_validation_input(
    source: Path,
    destination: Path,
    *,
    expected_tree_fingerprint: str,
    selected_test_paths: tuple[str, ...],
    recipe_digest: str,
    policy_digest: str,
) -> tuple[SnapshotManifest, str]:
    """Copy the existing safe projection, then verify the copy independently."""

    limits = ProjectionLimits(
        max_files=MAX_PROJECTED_FILES,
        max_directories=MAX_PROJECTED_DIRECTORIES,
        max_file_bytes=MAX_PROJECTED_FILE_BYTES,
        max_projection_bytes=MAX_PROJECTED_BYTES,
    )
    backend = SnapshotBackend(limits)
    projected = backend.project(source, destination)
    if projected.manifest.tree_fingerprint != expected_tree_fingerprint:
        raise ValueError("validation source fingerprint changed during materialization")
    copied = backend.project(destination)
    if copied.manifest != projected.manifest:
        raise ValueError("validation input copy failed independent verification")
    included = {item.relative_path for item in copied.manifest.entries if item.entry_type == "file"}
    if any(path not in included for path in selected_test_paths):
        raise ValueError("selected validation test is absent from copied input")
    digest = hashlib.sha256(
        b"AEGIS-VALIDATION-INPUT-V1\x00"
        + canonical_json_bytes(
            {
                "manifest_sha256": copied.manifest.manifest_sha256,
                "policy_digest": policy_digest,
                "recipe_digest": recipe_digest,
                "selected_test_paths": list(selected_test_paths),
                "tree_fingerprint": copied.manifest.tree_fingerprint,
            }
        )
    ).hexdigest()
    return copied.manifest, digest
