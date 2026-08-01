import json
from pathlib import Path

import pytest

from aegis.agents.coder import agent as coder_module
from aegis.agents.coder.agent import (
    PLANNER_CONTEXT_END,
    PLANNER_CONTEXT_START,
    CoderAgent,
)
from aegis.agents.coder.models import CoderLimits
from aegis.agents.planner import ExecutionPlan, PlanStep
from aegis.project.retrieval import SourceRetriever


def valid_proposal(path: str = "app.py") -> dict:
    return {
        "summary": "Update the application safely.",
        "changes": [{
            "path": path,
            "operation": "modify",
            "reason": "Implement the requested behavior.",
            "patch": f"--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-old\n+new",
        }],
        "validation_commands": ["pytest"],
        "risks": ["Review the proposed behavior."],
    }


def run_agent(monkeypatch, root: Path, payload: dict, **kwargs):
    raw = kwargs.pop("raw", json.dumps(payload))

    def fake_stream(*, messages, model):
        yield raw

    monkeypatch.setattr(coder_module.llm, "chat_stream", fake_stream)
    return CoderAgent().propose(
        "Change app",
        project_context=(
            "<AEGIS_PROJECT_CONTEXT_UNTRUSTED_DATA>\n{}\n"
            "</AEGIS_PROJECT_CONTEXT_UNTRUSTED_DATA>"
        ),
        source_context=(
            "<AEGIS_SOURCE_CONTEXT_UNTRUSTED_DATA>\n{}\n"
            "</AEGIS_SOURCE_CONTEXT_UNTRUSTED_DATA>"
        ),
        retriever=SourceRetriever(root),
        **kwargs,
    )


def test_valid_proposal_and_fenced_json(monkeypatch, tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("old")
    raw = f"```json\n{json.dumps(valid_proposal())}\n```"
    proposal = run_agent(monkeypatch, tmp_path, valid_proposal(), raw=raw)
    assert proposal.changes[0].path == "app.py"
    assert proposal.validation_commands == ("pytest",)
    assert proposal.validation_version == 1
    assert proposal.changes[0].expected_state is not None
    assert proposal.changes[0].expected_state.sha256 is not None
    assert proposal.changes[0].expected_state.resolved_path == (
        tmp_path / "app.py"
    ).resolve()
    assert (tmp_path / "app.py").read_text() == "old"


@pytest.mark.parametrize("operation", ["create", "modify", "delete"])
def test_valid_operation_proposals(
    monkeypatch, tmp_path: Path, operation: str
) -> None:
    path = "new.py" if operation == "create" else "app.py"
    if operation != "create":
        (tmp_path / path).write_text("old")
    payload = valid_proposal(path)
    payload["changes"][0]["operation"] = operation
    headers = {
        "create": "--- /dev/null\n+++ b/new.py",
        "modify": "--- a/app.py\n+++ b/app.py",
        "delete": "--- a/app.py\n+++ /dev/null",
    }[operation]
    hunks = {
        "create": "@@ -0,0 +1 @@\n+new",
        "modify": "@@ -1 +1 @@\n-old\n+new",
        "delete": "@@ -1 +0,0 @@\n-old",
    }
    payload["changes"][0]["patch"] = f"{headers}\n{hunks[operation]}"
    proposal = run_agent(monkeypatch, tmp_path, payload)
    assert proposal.changes[0].operation == operation
    assert not (tmp_path / "new.py").exists()
    if operation != "create":
        assert (tmp_path / "app.py").read_text() == "old"


def test_malformed_calculator_hunk_counts_are_rejected_before_snapshot(
    monkeypatch, tmp_path: Path
) -> None:
    calculator = tmp_path / "calculator.py"
    calculator.write_text(
        "def add(left: int, right: int) -> int:\n"
        "    return left + right\n"
        " \n"
    )
    payload = valid_proposal("calculator.py")
    payload["changes"][0]["patch"] = (
        "--- a/calculator.py\n"
        "+++ b/calculator.py\n"
        "@@ -1,3 +1,6 @@\n"
        " def add(left: int, right: int) -> int:\n"
        "     return left + right\n"
        "- \n"
        "+def subtract(left: int, right: int) -> int:\n"
        "+    return left - right"
    )

    with pytest.raises(
        RuntimeError,
        match=(
            "Coder change 1 has an invalid patch: "
            "Hunk line counts do not match its header"
        ),
    ):
        run_agent(monkeypatch, tmp_path, payload)
    assert calculator.read_text() == (
        "def add(left: int, right: int) -> int:\n"
        "    return left + right\n"
        " \n"
    )


@pytest.mark.parametrize(
    ("raw", "message"),
    [("not json", "did not return a JSON object"), ('{"summary":,}', "invalid JSON")],
)
def test_malformed_json_is_rejected(
    monkeypatch, tmp_path: Path, raw: str, message: str
) -> None:
    with pytest.raises(RuntimeError, match=message):
        run_agent(monkeypatch, tmp_path, {}, raw=raw)


def test_empty_changes_and_model_attempted_policy_fields_are_rejected(
    monkeypatch, tmp_path: Path
) -> None:
    payload = valid_proposal()
    payload["changes"] = []
    payload["allowed_operations"] = ["execute"]
    payload["override_safety"] = True
    with pytest.raises(RuntimeError, match="at least one change"):
        run_agent(monkeypatch, tmp_path, payload)


def test_planner_context_is_structured_and_omits_raw_response() -> None:
    plan = ExecutionPlan(
        goal="Goal",
        summary="Summary",
        complexity="low",
        steps=[PlanStep(1, "Inspect", "Read safely", "coder")],
        raw_response="RAW SECRET MODEL RESPONSE",
    )
    content = CoderAgent._build_user_content(
        "Goal", "<PROJECT>metadata</PROJECT>", "<SOURCE>code</SOURCE>", plan
    )
    assert PLANNER_CONTEXT_START in content
    assert PLANNER_CONTEXT_END in content
    assert "RAW SECRET MODEL RESPONSE" not in content
    assert content.index("<PROJECT>") < content.index("<SOURCE>")
    assert content.index("<SOURCE>") < content.index(PLANNER_CONTEXT_START)


def test_exact_utf8_response_and_patch_byte_limits(
    monkeypatch, tmp_path: Path
) -> None:
    (tmp_path / "app.py").write_text("old")
    payload = valid_proposal()
    payload["summary"] = "α" * 10
    payload["changes"][0]["patch"] = (
        "--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-old\n+α"
    )
    raw = json.dumps(payload, ensure_ascii=False)
    exact_size = len(raw.encode("utf-8"))
    proposal = run_agent(
        monkeypatch,
        tmp_path,
        payload,
        raw=raw,
        limits=CoderLimits(max_response_bytes=exact_size),
    )
    assert proposal.summary == "α" * 10
    with pytest.raises(RuntimeError, match="encoded response limit"):
        run_agent(
            monkeypatch,
            tmp_path,
            payload,
            raw=raw,
            limits=CoderLimits(max_response_bytes=exact_size - 1),
        )

    patch_size = len(payload["changes"][0]["patch"].encode("utf-8"))
    run_agent(
        monkeypatch,
        tmp_path,
        payload,
        raw=raw,
        limits=CoderLimits(max_patch_bytes=patch_size),
    )
    with pytest.raises(RuntimeError, match="encoded patch limit"):
        run_agent(
            monkeypatch,
            tmp_path,
            payload,
            raw=raw,
            limits=CoderLimits(max_patch_bytes=patch_size - 1),
        )


def test_change_command_and_risk_count_limits(monkeypatch, tmp_path: Path) -> None:
    (tmp_path / "one.py").write_text("old")
    (tmp_path / "two.py").write_text("old")
    payload = valid_proposal("one.py")
    second = valid_proposal("two.py")["changes"][0]
    payload["changes"].append(second)
    with pytest.raises(RuntimeError, match="change limit"):
        run_agent(
            monkeypatch, tmp_path, payload, limits=CoderLimits(max_changes=1)
        )

    payload["changes"] = payload["changes"][:1]
    payload["validation_commands"] = ["one", "two"]
    with pytest.raises(RuntimeError, match="validation_commands limit"):
        run_agent(
            monkeypatch,
            tmp_path,
            payload,
            limits=CoderLimits(max_validation_commands=1),
        )

    payload["validation_commands"] = []
    payload["risks"] = ["one", "two"]
    with pytest.raises(RuntimeError, match="risks limit"):
        run_agent(
            monkeypatch, tmp_path, payload, limits=CoderLimits(max_risks=1)
        )

@pytest.mark.parametrize("header_path", ["other.py", "../../outside.py", ".env"])
def test_patch_headers_cannot_reference_another_or_excluded_path(
    monkeypatch, tmp_path: Path, header_path: str
) -> None:
    (tmp_path / "app.py").write_text("old")
    payload = valid_proposal()
    payload["changes"][0]["patch"] = (
        f"--- a/{header_path}\n+++ b/{header_path}\n@@ -1 +1 @@\n-old\n+new"
    )
    with pytest.raises(RuntimeError, match="headers do not exactly match"):
        run_agent(monkeypatch, tmp_path, payload)


def test_duplicate_normalized_paths_are_rejected(
    monkeypatch, tmp_path: Path
) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("old")
    first = valid_proposal("src/app.py")["changes"][0]
    second = {
        **first,
        "path": "src/./app.py",
        "patch": "--- a/src/app.py\n+++ b/src/app.py\n@@ -1 +1 @@\n-old\n+new",
    }
    payload = valid_proposal()
    payload["changes"] = [first, second]
    with pytest.raises(RuntimeError, match="duplicate target"):
        run_agent(monkeypatch, tmp_path, payload)


def test_create_allows_missing_safe_parents_but_rejects_symlink_parent(
    monkeypatch, tmp_path: Path
) -> None:
    payload = valid_proposal("new/package/module.py")
    change = payload["changes"][0]
    change["operation"] = "create"
    change["patch"] = (
        "--- /dev/null\n+++ b/new/package/module.py\n@@ -0,0 +1 @@\n+new = True"
    )
    proposal = run_agent(monkeypatch, tmp_path, payload)
    assert proposal.changes[0].path == "new/package/module.py"
    assert proposal.changes[0].expected_state.exists is False
    assert not (tmp_path / "new").exists()

    outside = tmp_path.parent / "outside-coder"
    outside.mkdir(exist_ok=True)
    (tmp_path / "linked").symlink_to(outside, target_is_directory=True)
    change["path"] = "linked/new.py"
    change["patch"] = "--- /dev/null\n+++ b/linked/new.py\n@@ -0,0 +1 @@\n+x = 1"
    with pytest.raises(RuntimeError, match="Symlink traversal"):
        run_agent(monkeypatch, tmp_path, payload)


@pytest.mark.parametrize("operation", ["modify", "delete"])
def test_modify_and_delete_require_existing_permitted_file(
    monkeypatch, tmp_path: Path, operation: str
) -> None:
    payload = valid_proposal("missing.py")
    payload["changes"][0]["operation"] = operation
    if operation == "delete":
        payload["changes"][0]["patch"] = (
            "--- a/missing.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-old"
        )
    with pytest.raises(RuntimeError, match="does not exist"):
        run_agent(monkeypatch, tmp_path, payload)


def test_create_rejects_existing_target(monkeypatch, tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("old")
    payload = valid_proposal()
    payload["changes"][0]["operation"] = "create"
    payload["changes"][0]["patch"] = (
        "--- /dev/null\n+++ b/app.py\n@@ -0,0 +1 @@\n+new"
    )
    with pytest.raises(RuntimeError, match="already exists"):
        run_agent(monkeypatch, tmp_path, payload)


def test_validation_commands_are_untrusted_display_data_only(
    monkeypatch, tmp_path: Path
) -> None:
    (tmp_path / "app.py").write_text("old")
    marker = tmp_path / "must-not-exist"
    payload = valid_proposal()
    payload["validation_commands"] = [
        f"touch {marker} && rm -rf / > output.txt"
    ]
    proposal = run_agent(monkeypatch, tmp_path, payload)
    assert "&&" in proposal.validation_commands[0]
    assert not marker.exists()


@pytest.mark.parametrize(
    "path",
    ["../outside.py", "/absolute.py", ".env", "build/new.py", "bad\\file.py"],
)
def test_rejects_unsafe_targets(monkeypatch, tmp_path: Path, path: str) -> None:
    payload = valid_proposal(path)
    payload["changes"][0]["operation"] = "create"
    payload["changes"][0]["patch"] = (
        f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1 @@\n+x = 1"
    )
    with pytest.raises(RuntimeError, match="invalid target"):
        run_agent(monkeypatch, tmp_path, payload)
