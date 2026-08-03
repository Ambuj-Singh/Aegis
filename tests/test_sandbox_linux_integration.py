from __future__ import annotations

from pathlib import Path

import pytest

from aegis.sandbox.linux import LinuxSandboxBackend
from aegis.sandbox.models import SandboxResultCode


def test_active_probe_fails_closed_without_runtime_or_delegated_cgroup(tmp_path: Path) -> None:
    result = LinuxSandboxBackend(None, state_root=tmp_path).probe()
    assert not result.available
    assert result.result_code is SandboxResultCode.SANDBOX_UNAVAILABLE
    assert "trusted_runtime" in result.missing_controls
    assert "cgroup_v2_delegation" in result.missing_controls
    assert len(result.probe_digest) == 64


@pytest.mark.real_sandbox
def test_real_python_pytest_explicit_v1_requires_provisioned_runtime() -> None:
    result = LinuxSandboxBackend(None).probe()
    if not result.available:
        pytest.skip("mandatory delegated cgroup/trusted runtime/supervisor is unavailable")
    pytest.fail("real runtime fixture must be explicitly provisioned")
