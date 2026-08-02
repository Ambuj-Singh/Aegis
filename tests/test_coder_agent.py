import json
from pathlib import Path

import pytest

from aegis.agents.coder import agent as coder_module
from aegis.agents.coder.agent import (
    PLANNER_CONTEXT_END,
    PLANNER_CONTEXT_START,
    REPAIR_ERROR_END,
    REPAIR_ERROR_START,
    REPAIR_PROPOSAL_END,
    REPAIR_PROPOSAL_START,
    CoderAgent,
    _LegacyPatchCoderAgent,
)
from aegis.agents.coder.models import CoderLimits
from aegis.agents.planner import ExecutionPlan, PlanStep
from aegis.project.retrieval import RetrievedSource, SourceRetriever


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
    responses = kwargs.pop("responses", [raw])
    call_log = kwargs.pop("call_log", None)

    def fake_stream(*, messages, model):
        call_number = len(call_log) if call_log is not None else fake_stream.calls
        fake_stream.calls += 1
        if call_log is not None:
            call_log.append(messages)
        if call_number >= len(responses):
            raise AssertionError("Coder made more model calls than expected.")
        yield responses[call_number]

    fake_stream.calls = 0

    monkeypatch.setattr(coder_module.llm, "chat_stream", fake_stream)
    return _LegacyPatchCoderAgent().propose(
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


def malformed_proposal(path: str = "app.py") -> dict:
    payload = valid_proposal(path)
    payload["changes"][0]["patch"] = (
        f"--- a/{path}\n+++ b/{path}\n@@ -1,2 +1 @@\n-old\n+new"
    )
    return payload


def desired_content_proposal(
    path: str = "app.py",
    operation: str = "replace",
    content: str | None = "new",
) -> dict:
    change = {
        "path": path,
        "operation": operation,
        "reason": "Implement the requested behavior.",
    }
    if content is not None:
        change["content"] = content
    return {
        "summary": "Update the application safely.",
        "changes": [change],
        "validation_commands": ["pytest"],
        "risks": ["Review the proposed behavior."],
    }


def retrieved_source(
    path: str,
    content: str,
    *,
    truncated: bool = False,
) -> RetrievedSource:
    return RetrievedSource(Path(path), "Python", content, truncated, 1)


def run_content_agent(
    monkeypatch,
    root: Path,
    payload: dict,
    *,
    sources: tuple[RetrievedSource, ...] = (),
    limits: CoderLimits | None = None,
    calls: list[list[dict[str, str]]] | None = None,
    raw: str | None = None,
):
    response = raw if raw is not None else json.dumps(payload, ensure_ascii=False)

    def fake_stream(*, messages, model):
        if calls is not None:
            calls.append(messages)
        yield response

    monkeypatch.setattr(coder_module.llm, "chat_stream", fake_stream)
    return CoderAgent().propose(
        "Change app",
        project_context="<PROJECT>{}</PROJECT>",
        source_context="<SOURCE>{}</SOURCE>",
        retriever=SourceRetriever(root),
        retrieved_sources=sources,
        limits=limits,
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


def test_malformed_calculator_hunk_counts_are_repaired_before_snapshot(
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
    git_head = tmp_path / ".git" / "HEAD"
    git_head.parent.mkdir()
    git_head.write_bytes(b"ref: refs/heads/main\n")
    chat_database = tmp_path / "aegis.db"
    chat_database.write_bytes(b"chat-database")
    index_database = tmp_path / "data" / "project_index.db"
    index_database.parent.mkdir()
    index_database.write_bytes(b"index-database")
    calls: list[list[dict[str, str]]] = []

    def forbidden_popen(*args, **kwargs):
        raise AssertionError("Count canonicalization attempted command execution.")

    monkeypatch.setattr("subprocess.Popen", forbidden_popen)

    proposal = run_agent(
        monkeypatch,
        tmp_path,
        payload,
        responses=[json.dumps(payload), json.dumps(payload)],
        call_log=calls,
    )

    assert len(calls) == 2
    assert proposal.changes[0].patch == payload["changes"][0]["patch"].replace(
        "@@ -1,3 +1,6 @@",
        "@@ -1,3 +1,4 @@",
    )
    assert proposal.changes[0].hunk_counts_canonicalized is True
    assert all(
        "hunk_counts_canonicalized" not in message["content"]
        for messages in calls
        for message in messages
    )
    assert calculator.read_text() == (
        "def add(left: int, right: int) -> int:\n"
        "    return left + right\n"
        " \n"
    )
    assert git_head.read_bytes() == b"ref: refs/heads/main\n"
    assert chat_database.read_bytes() == b"chat-database"
    assert index_database.read_bytes() == b"index-database"


def test_structural_patch_failure_gets_one_complete_repair(
    monkeypatch, tmp_path: Path
) -> None:
    app = tmp_path / "app.py"
    app.write_text("old")
    git_head = tmp_path / ".git" / "HEAD"
    git_head.parent.mkdir()
    git_head.write_bytes(b"ref: refs/heads/main\n")
    chat_database = tmp_path / "aegis.db"
    chat_database.write_bytes(b"chat-database")
    index_database = tmp_path / "data" / "project_index.db"
    index_database.parent.mkdir()
    index_database.write_bytes(b"index-database")
    marker = tmp_path / "command-ran"

    original = malformed_proposal()
    original["summary"] = REPAIR_PROPOSAL_END
    repaired = valid_proposal()
    repaired["summary"] = "Replacement proposal only."
    repaired["validation_commands"] = [f"touch {marker}"]
    repaired["risks"] = ["Replacement risk."]
    calls: list[list[dict[str, str]]] = []

    def forbidden_popen(*args, **kwargs):
        raise AssertionError("Coder repair attempted to execute a command.")

    def forbidden_canonicalizer(*args, **kwargs):
        raise AssertionError("Original response was canonicalized.")

    monkeypatch.setattr("subprocess.Popen", forbidden_popen)
    monkeypatch.setattr(
        coder_module,
        "canonicalize_unified_diff_hunk_counts",
        forbidden_canonicalizer,
    )
    proposal = run_agent(
        monkeypatch,
        tmp_path,
        original,
        responses=[
            json.dumps(original),
            json.dumps(repaired),
        ],
        call_log=calls,
    )

    assert len(calls) == 2
    assert proposal.summary == "Replacement proposal only."
    assert proposal.validation_commands == (f"touch {marker}",)
    assert proposal.risks == ("Replacement risk.",)
    assert proposal.changes[0].hunk_counts_canonicalized is False
    repair_content = calls[1][1]["content"]
    assert repair_content.startswith(calls[0][1]["content"] + "\n\n")
    assert REPAIR_PROPOSAL_START in repair_content
    assert REPAIR_PROPOSAL_END in repair_content
    assert REPAIR_ERROR_START in repair_content
    assert REPAIR_ERROR_END in repair_content
    assert repair_content.count(REPAIR_PROPOSAL_END) == 1
    assert "\\u003c/AEGIS_ORIGINAL_PROPOSAL_UNTRUSTED_DATA\\u003e" in (
        repair_content
    )
    assert "Hunk line counts do not match its header." in repair_content
    assert "Recalculate every unified-diff hunk's old and new line counts" in (
        repair_content
    )
    assert app.read_text() == "old"
    assert git_head.read_bytes() == b"ref: refs/heads/main\n"
    assert chat_database.read_bytes() == b"chat-database"
    assert index_database.read_bytes() == b"index-database"
    assert not marker.exists()


def test_repair_proposal_and_error_delimiters_are_escaped_separately() -> None:
    content = _LegacyPatchCoderAgent._build_repair_user_content(
        "Original bounded request",
        {"summary": REPAIR_PROPOSAL_END},
        REPAIR_ERROR_END,
    )

    assert content.count(REPAIR_PROPOSAL_END) == 1
    assert content.count(REPAIR_ERROR_END) == 1
    assert "\\u003c/AEGIS_ORIGINAL_PROPOSAL_UNTRUSTED_DATA\\u003e" in content
    assert "\\u003c/AEGIS_PATCH_ERROR_UNTRUSTED_DATA\\u003e" in content


def test_invalid_repair_reports_both_errors_and_never_calls_model_again(
    monkeypatch, tmp_path: Path
) -> None:
    (tmp_path / "app.py").write_text("old")
    repaired = valid_proposal()
    repaired["changes"][0]["patch"] = "not a patch"
    calls: list[list[dict[str, str]]] = []

    def forbidden_canonicalizer(*args, **kwargs):
        raise AssertionError("Non-count PatchError reached canonicalization.")

    monkeypatch.setattr(
        coder_module,
        "canonicalize_unified_diff_hunk_counts",
        forbidden_canonicalizer,
    )

    with pytest.raises(RuntimeError) as caught:
        run_agent(
            monkeypatch,
            tmp_path,
            malformed_proposal(),
            responses=[
                json.dumps(malformed_proposal()),
                json.dumps(repaired),
            ],
            call_log=calls,
        )

    assert len(calls) == 2
    assert str(caught.value) == (
        "Coder patch repair failed. Original structural patch error: "
        "Coder change 1 has an invalid patch: Hunk line counts do not match "
        "its header. Repaired-response validation error: Coder change 1 has "
        "an invalid patch: Patch must begin with an old-file header."
    )
    assert (tmp_path / "app.py").read_text() == "old"


@pytest.mark.parametrize("path", ["../outside.py", ".env"])
def test_unsafe_and_excluded_targets_do_not_trigger_repair(
    monkeypatch, tmp_path: Path, path: str
) -> None:
    payload = valid_proposal(path)
    payload["changes"][0]["operation"] = "create"
    payload["changes"][0]["patch"] = (
        f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1 @@\n+new"
    )
    calls: list[list[dict[str, str]]] = []

    def forbidden_canonicalizer(*args, **kwargs):
        raise AssertionError("Unsafe target reached canonicalization.")

    monkeypatch.setattr(
        coder_module,
        "canonicalize_unified_diff_hunk_counts",
        forbidden_canonicalizer,
    )

    with pytest.raises(RuntimeError, match="invalid target"):
        run_agent(
            monkeypatch,
            tmp_path,
            payload,
            responses=[json.dumps(payload)],
            call_log=calls,
        )
    assert len(calls) == 1


def test_symlink_target_does_not_trigger_repair(
    monkeypatch, tmp_path: Path
) -> None:
    outside = tmp_path.parent / "outside-repair"
    outside.mkdir(exist_ok=True)
    (tmp_path / "linked").symlink_to(outside, target_is_directory=True)
    payload = valid_proposal("linked/new.py")
    payload["changes"][0]["operation"] = "create"
    payload["changes"][0]["patch"] = (
        "--- /dev/null\n+++ b/linked/new.py\n@@ -0,0 +1 @@\n+new"
    )
    calls: list[list[dict[str, str]]] = []

    def forbidden_canonicalizer(*args, **kwargs):
        raise AssertionError("Symlink target reached canonicalization.")

    monkeypatch.setattr(
        coder_module,
        "canonicalize_unified_diff_hunk_counts",
        forbidden_canonicalizer,
    )

    with pytest.raises(RuntimeError, match="Symlink traversal"):
        run_agent(
            monkeypatch,
            tmp_path,
            payload,
            responses=[json.dumps(payload)],
            call_log=calls,
        )
    assert len(calls) == 1


def test_response_and_patch_size_failures_do_not_trigger_repair(
    monkeypatch, tmp_path: Path
) -> None:
    (tmp_path / "app.py").write_text("old")
    payload = valid_proposal()
    raw = json.dumps(payload)
    response_calls: list[list[dict[str, str]]] = []
    with pytest.raises(RuntimeError, match="encoded response limit"):
        run_agent(
            monkeypatch,
            tmp_path,
            payload,
            responses=[raw],
            call_log=response_calls,
            limits=CoderLimits(max_response_bytes=len(raw.encode("utf-8")) - 1),
        )
    assert len(response_calls) == 1

    patch_calls: list[list[dict[str, str]]] = []
    patch_size = len(payload["changes"][0]["patch"].encode("utf-8"))
    with pytest.raises(RuntimeError, match="encoded patch limit"):
        run_agent(
            monkeypatch,
            tmp_path,
            payload,
            responses=[raw],
            call_log=patch_calls,
            limits=CoderLimits(max_patch_bytes=patch_size - 1),
        )
    assert len(patch_calls) == 1


def test_repaired_response_uses_the_same_response_and_patch_byte_limits(
    monkeypatch, tmp_path: Path
) -> None:
    (tmp_path / "app.py").write_text("old")
    original = malformed_proposal()
    original_raw = json.dumps(original)
    oversized_response = valid_proposal()
    oversized_response["summary"] = "x" * len(original_raw)
    oversized_raw = json.dumps(oversized_response)
    response_calls: list[list[dict[str, str]]] = []

    with pytest.raises(
        RuntimeError,
        match="Repaired-response validation error:.*encoded response limit",
    ):
        run_agent(
            monkeypatch,
            tmp_path,
            original,
            responses=[original_raw, oversized_raw],
            call_log=response_calls,
            limits=CoderLimits(max_response_bytes=len(original_raw.encode("utf-8"))),
        )
    assert len(response_calls) == 2

    oversized_patch = valid_proposal()
    oversized_patch["changes"][0]["patch"] = (
        "--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-old\n+"
        + ("x" * 200)
    )
    patch_calls: list[list[dict[str, str]]] = []
    first_patch_size = len(original["changes"][0]["patch"].encode("utf-8"))
    with pytest.raises(
        RuntimeError,
        match="Repaired-response validation error:.*encoded patch limit",
    ):
        run_agent(
            monkeypatch,
            tmp_path,
            original,
            responses=[original_raw, json.dumps(oversized_patch)],
            call_log=patch_calls,
            limits=CoderLimits(max_patch_bytes=first_patch_size),
        )
    assert len(patch_calls) == 2


def test_canonicalized_payload_rechecks_response_and_patch_byte_limits(
    monkeypatch, tmp_path: Path
) -> None:
    payload = valid_proposal("new.py")
    payload["changes"][0]["operation"] = "create"
    payload["changes"][0]["patch"] = (
        "--- /dev/null\n+++ b/new.py\n@@ -0,0 +1 @@\n+one\n+two"
    )
    raw = json.dumps(payload)
    response_calls: list[list[dict[str, str]]] = []

    with pytest.raises(
        RuntimeError,
        match=(
            "Canonicalization or final-revalidation error: "
            "Coder canonicalized response exceeds the encoded response limit"
        ),
    ):
        run_agent(
            monkeypatch,
            tmp_path,
            payload,
            responses=[raw, raw],
            call_log=response_calls,
            limits=CoderLimits(max_response_bytes=len(raw.encode("utf-8"))),
        )
    assert len(response_calls) == 2
    assert not (tmp_path / "new.py").exists()

    patch_calls: list[list[dict[str, str]]] = []
    raw_patch_size = len(payload["changes"][0]["patch"].encode("utf-8"))
    with pytest.raises(
        RuntimeError,
        match=(
            "Canonicalization or final-revalidation error: Coder change 1 "
            "canonicalized patch exceeds the encoded patch limit"
        ),
    ):
        run_agent(
            monkeypatch,
            tmp_path,
            payload,
            responses=[raw, raw],
            call_log=patch_calls,
            limits=CoderLimits(max_patch_bytes=raw_patch_size),
        )
    assert len(patch_calls) == 2
    assert not (tmp_path / "new.py").exists()


def test_multiple_changes_are_canonicalized_atomically_with_fresh_snapshots(
    monkeypatch, tmp_path: Path
) -> None:
    (tmp_path / "one.py").write_text("old")
    (tmp_path / "two.py").write_text("old")
    first = valid_proposal("one.py")["changes"][0]
    second = valid_proposal("two.py")["changes"][0]
    second["patch"] = "--- a/two.py\n+++ b/two.py\n@@ -1,9 +1,9 @@\n-old\n+new"
    payload = valid_proposal()
    payload["changes"] = [first, second]
    raw = json.dumps(payload)
    model_calls: list[list[dict[str, str]]] = []
    snapshot_calls: list[str] = []
    original_capture = _LegacyPatchCoderAgent._capture_expected_state

    def capture_once_per_final_change(resolved_path, operation, index):
        snapshot_calls.append(resolved_path.name)
        return original_capture(resolved_path, operation, index)

    monkeypatch.setattr(
        _LegacyPatchCoderAgent,
        "_capture_expected_state",
        staticmethod(capture_once_per_final_change),
    )
    proposal = run_agent(
        monkeypatch,
        tmp_path,
        payload,
        responses=[raw, raw],
        call_log=model_calls,
    )

    assert len(model_calls) == 2
    assert snapshot_calls == ["one.py", "two.py"]
    assert proposal.changes[0].patch == first["patch"]
    assert proposal.changes[0].hunk_counts_canonicalized is False
    assert proposal.changes[1].patch == second["patch"].replace(
        "@@ -1,9 +1,9 @@",
        "@@ -1,1 +1,1 @@",
    )
    assert proposal.changes[1].hunk_counts_canonicalized is True
    assert (tmp_path / "one.py").read_text() == "old"
    assert (tmp_path / "two.py").read_text() == "old"


def test_later_non_count_defect_rejects_entire_canonicalized_proposal(
    monkeypatch, tmp_path: Path
) -> None:
    (tmp_path / "one.py").write_text("old")
    (tmp_path / "two.py").write_text("old")
    count_mismatch = valid_proposal("one.py")["changes"][0]
    count_mismatch["patch"] = (
        "--- a/one.py\n+++ b/one.py\n@@ -1,9 +1,9 @@\n-old\n+new"
    )
    wrong_header = valid_proposal("two.py")["changes"][0]
    wrong_header["patch"] = (
        "--- a/other.py\n+++ b/other.py\n@@ -1 +1 @@\n-old\n+new"
    )
    payload = valid_proposal()
    payload["changes"] = [count_mismatch, wrong_header]
    raw = json.dumps(payload)
    calls: list[list[dict[str, str]]] = []

    with pytest.raises(RuntimeError) as caught:
        run_agent(
            monkeypatch,
            tmp_path,
            payload,
            responses=[raw, raw],
            call_log=calls,
        )

    error = str(caught.value)
    assert len(calls) == 2
    assert "Original structural patch error:" in error
    assert "Repaired-response validation error:" in error
    assert "Canonicalization or final-revalidation error:" in error
    assert "headers do not exactly match" in error
    assert "--- a/one.py" not in error
    assert (tmp_path / "one.py").read_text() == "old"
    assert (tmp_path / "two.py").read_text() == "old"


def test_schema_duplicate_empty_state_and_transport_failures_do_not_retry(
    monkeypatch, tmp_path: Path
) -> None:
    schema_payload = valid_proposal()
    schema_payload["changes"] = []
    schema_calls: list[list[dict[str, str]]] = []
    with pytest.raises(RuntimeError, match="at least one change"):
        run_agent(
            monkeypatch,
            tmp_path,
            schema_payload,
            responses=[json.dumps(schema_payload)],
            call_log=schema_calls,
        )
    assert len(schema_calls) == 1

    (tmp_path / "app.py").write_text("old")
    duplicate_payload = valid_proposal()
    duplicate_payload["changes"].append(valid_proposal()["changes"][0])
    duplicate_calls: list[list[dict[str, str]]] = []
    with pytest.raises(RuntimeError, match="duplicate target"):
        run_agent(
            monkeypatch,
            tmp_path,
            duplicate_payload,
            responses=[json.dumps(duplicate_payload)],
            call_log=duplicate_calls,
        )
    assert len(duplicate_calls) == 1

    empty_calls: list[list[dict[str, str]]] = []
    with pytest.raises(RuntimeError, match="empty response"):
        run_agent(
            monkeypatch,
            tmp_path,
            {},
            responses=[""],
            call_log=empty_calls,
        )
    assert len(empty_calls) == 1

    missing_payload = valid_proposal("missing.py")
    missing_calls: list[list[dict[str, str]]] = []
    with pytest.raises(RuntimeError, match="does not exist"):
        run_agent(
            monkeypatch,
            tmp_path,
            missing_payload,
            responses=[json.dumps(missing_payload)],
            call_log=missing_calls,
        )
    assert len(missing_calls) == 1

    stale_calls: list[list[dict[str, str]]] = []

    def stale_state(resolved_path, operation, index):
        raise RuntimeError("Coder change 1 target changed during validation.")

    monkeypatch.setattr(
        _LegacyPatchCoderAgent,
        "_capture_expected_state",
        staticmethod(stale_state),
    )
    with pytest.raises(RuntimeError, match="target changed during validation"):
        run_agent(
            monkeypatch,
            tmp_path,
            valid_proposal(),
            responses=[json.dumps(valid_proposal())],
            call_log=stale_calls,
        )
    assert len(stale_calls) == 1

    transport_calls = 0

    def failed_transport(*, messages, model):
        nonlocal transport_calls
        transport_calls += 1
        raise RuntimeError("transport unavailable")

    monkeypatch.setattr(coder_module.llm, "chat_stream", failed_transport)
    with pytest.raises(RuntimeError, match="transport unavailable"):
        CoderAgent().propose(
            "Change app",
            project_context="<PROJECT>{}</PROJECT>",
            source_context="<SOURCE>{}</SOURCE>",
            retriever=SourceRetriever(tmp_path),
        )
    assert transport_calls == 1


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
    calls: list[list[dict[str, str]]] = []
    with pytest.raises(
        RuntimeError,
        match="Original structural patch error:.*headers do not exactly match",
    ):
        run_agent(
            monkeypatch,
            tmp_path,
            payload,
            responses=[json.dumps(payload), json.dumps(payload)],
            call_log=calls,
        )
    assert len(calls) == 2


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


@pytest.mark.parametrize("operation", ["create", "replace", "delete"])
def test_desired_content_contract_generates_valid_internal_proposals(
    monkeypatch,
    tmp_path: Path,
    operation: str,
) -> None:
    path = "new.py" if operation == "create" else "app.py"
    sources: tuple[RetrievedSource, ...] = ()
    content = "new\n" if operation != "delete" else None
    if operation != "create":
        (tmp_path / path).write_bytes(b"old\n")
    if operation == "replace":
        sources = (retrieved_source(path, "old\n"),)

    proposal = run_content_agent(
        monkeypatch,
        tmp_path,
        desired_content_proposal(path, operation, content),
        sources=sources,
    )

    internal_operation = "modify" if operation == "replace" else operation
    assert proposal.changes[0].operation == internal_operation
    assert proposal.changes[0].expected_state is not None
    assert "content" not in proposal.changes[0].__dataclass_fields__
    assert proposal.changes[0].patch.startswith("--- ")
    assert proposal.validation_version == 1
    if operation == "create":
        assert not (tmp_path / path).exists()
    else:
        assert (tmp_path / path).read_bytes() == b"old\n"


def test_default_prompt_forbids_model_patch_metadata(
    monkeypatch,
    tmp_path: Path,
) -> None:
    (tmp_path / "app.py").write_bytes(b"old\n")
    payload = desired_content_proposal(content="new\n")
    calls: list[list[dict[str, str]]] = []
    proposal = run_content_agent(
        monkeypatch,
        tmp_path,
        payload,
        sources=(retrieved_source("app.py", "old\n"),),
        calls=calls,
    )

    assert len(calls) == 1
    system_prompt = calls[0][0]["content"]
    assert "return patches, diffs, file headers" in system_prompt
    assert "Create and replace must include complete content" in system_prompt
    assert "Delete should omit content" in system_prompt
    assert "null or an empty string" in system_prompt
    assert "patch" not in payload["changes"][0]
    assert proposal.changes[0].patch.startswith("--- a/app.py\n+++ b/app.py\n")


@pytest.mark.parametrize(
    ("extra_field", "value"),
    [
        ("patch", "--- a/app.py"),
        ("diff", "untrusted"),
        ("header", "untrusted"),
        ("hunk", "untrusted"),
        ("coordinates", [1, 1]),
        ("count", 1),
    ],
)
def test_model_supplied_patch_metadata_is_rejected(
    monkeypatch,
    tmp_path: Path,
    extra_field: str,
    value,
) -> None:
    (tmp_path / "app.py").write_bytes(b"old\n")
    payload = desired_content_proposal(content="new\n")
    payload["changes"][0][extra_field] = value
    with pytest.raises(RuntimeError, match=f"unknown fields: {extra_field}"):
        run_content_agent(
            monkeypatch,
            tmp_path,
            payload,
            sources=(retrieved_source("app.py", "old\n"),),
        )


@pytest.mark.parametrize("operation", ["create", "replace"])
def test_create_and_replace_require_content(
    monkeypatch,
    tmp_path: Path,
    operation: str,
) -> None:
    path = "new.py" if operation == "create" else "app.py"
    if operation == "replace":
        (tmp_path / path).write_bytes(b"old\n")
    missing = desired_content_proposal(path, operation, None)
    with pytest.raises(RuntimeError, match="missing required fields: content"):
        run_content_agent(monkeypatch, tmp_path, missing)


def test_unknown_top_level_fields_remain_rejected(
    monkeypatch,
    tmp_path: Path,
) -> None:
    unknown = desired_content_proposal("new.py", "create", "new\n")
    unknown["override_policy"] = True
    with pytest.raises(RuntimeError, match="unknown fields: override_policy"):
        run_content_agent(monkeypatch, tmp_path, unknown)


@pytest.mark.parametrize(
    ("include_content", "content"),
    [(False, None), (True, None), (True, "")],
)
def test_delete_compatible_content_forms_normalize_to_no_content(
    monkeypatch,
    tmp_path: Path,
    include_content: bool,
    content: str | None,
) -> None:
    (tmp_path / "old.py").write_bytes(b"old\n")
    payload = desired_content_proposal("old.py", "delete", None)
    if include_content:
        payload["changes"][0]["content"] = content

    proposal = run_content_agent(monkeypatch, tmp_path, payload)

    change = proposal.changes[0]
    assert change.operation == "delete"
    assert change.patch == (
        "--- a/old.py\n+++ /dev/null\n@@ -1,1 +0,0 @@\n-old\n"
    )
    assert "content" not in change.__dataclass_fields__
    assert (tmp_path / "old.py").read_bytes() == b"old\n"


@pytest.mark.parametrize("content", ["replacement", " ", "\t\n"])
def test_delete_nonempty_or_whitespace_content_is_rejected(
    monkeypatch,
    tmp_path: Path,
    content: str,
) -> None:
    (tmp_path / "old.py").write_bytes(b"old\n")
    payload = desired_content_proposal("old.py", "delete", None)
    payload["changes"][0]["content"] = content
    with pytest.raises(RuntimeError, match="must be omitted, null, or an empty"):
        run_content_agent(monkeypatch, tmp_path, payload)
    assert (tmp_path / "old.py").read_bytes() == b"old\n"


def test_delete_still_rejects_unrelated_unknown_fields(
    monkeypatch,
    tmp_path: Path,
) -> None:
    (tmp_path / "old.py").write_bytes(b"old\n")
    payload = desired_content_proposal("old.py", "delete", None)
    payload["changes"][0]["content"] = None
    payload["changes"][0]["patch"] = "untrusted"
    with pytest.raises(RuntimeError, match="unknown fields: patch"):
        run_content_agent(monkeypatch, tmp_path, payload)


@pytest.mark.parametrize("truncated", [True, False])
def test_replace_requires_matching_complete_retrieved_source(
    monkeypatch,
    tmp_path: Path,
    truncated: bool,
) -> None:
    (tmp_path / "app.py").write_bytes(b"current\n")
    source_content = "current\n" if truncated else "stale\n"
    message = "not retrieved completely" if truncated else "changed after source"
    with pytest.raises(RuntimeError, match=message):
        run_content_agent(
            monkeypatch,
            tmp_path,
            desired_content_proposal(content="desired\n"),
            sources=(
                retrieved_source(
                    "app.py",
                    source_content,
                    truncated=truncated,
                ),
            ),
        )


def test_replace_rejects_source_missing_from_retrieval(
    monkeypatch,
    tmp_path: Path,
) -> None:
    (tmp_path / "app.py").write_bytes(b"old\n")
    with pytest.raises(RuntimeError, match="not retrieved completely"):
        run_content_agent(
            monkeypatch,
            tmp_path,
            desired_content_proposal(content="new\n"),
        )


@pytest.mark.parametrize(
    ("path", "operation", "message"),
    [
        ("../outside.py", "create", "remain inside"),
        (".env", "create", "excluded file"),
        ("build/output.py", "create", "excluded directory"),
    ],
)
def test_desired_contract_rejects_unsafe_or_excluded_targets(
    monkeypatch,
    tmp_path: Path,
    path: str,
    operation: str,
    message: str,
) -> None:
    with pytest.raises(RuntimeError, match=message):
        run_content_agent(
            monkeypatch,
            tmp_path,
            desired_content_proposal(path, operation, "new\n"),
        )


def test_desired_contract_rejects_symlink_and_duplicate_targets(
    monkeypatch,
    tmp_path: Path,
) -> None:
    outside = tmp_path.parent / "outside-coder.py"
    outside.write_bytes(b"outside\n")
    (tmp_path / "link.py").symlink_to(outside)
    with pytest.raises(RuntimeError, match="Symlink traversal"):
        run_content_agent(
            monkeypatch,
            tmp_path,
            desired_content_proposal("link.py", "replace", "new\n"),
        )

    duplicate = desired_content_proposal("one.py", "create", "one\n")
    duplicate["changes"].append(dict(duplicate["changes"][0]))
    with pytest.raises(RuntimeError, match="duplicate target"):
        run_content_agent(monkeypatch, tmp_path, duplicate)


def test_desired_content_and_generated_patch_limits_are_exact(
    monkeypatch,
    tmp_path: Path,
) -> None:
    content = "α\n"
    payload = desired_content_proposal("new.py", "create", content)
    content_size = len(content.encode("utf-8"))
    proposal = run_content_agent(
        monkeypatch,
        tmp_path,
        payload,
        limits=CoderLimits(max_content_bytes=content_size),
    )
    patch_size = len(proposal.changes[0].patch.encode("utf-8"))

    with pytest.raises(RuntimeError, match="encoded content limit"):
        run_content_agent(
            monkeypatch,
            tmp_path,
            payload,
            limits=CoderLimits(max_content_bytes=content_size - 1),
        )
    with pytest.raises(RuntimeError, match="generated patch exceeds"):
        run_content_agent(
            monkeypatch,
            tmp_path,
            payload,
            limits=CoderLimits(max_patch_bytes=patch_size - 1),
        )


def test_desired_contract_response_limit_uses_exact_utf8_bytes(
    monkeypatch,
    tmp_path: Path,
) -> None:
    payload = desired_content_proposal("new.py", "create", "α\n")
    raw = json.dumps(payload, ensure_ascii=False)
    exact_size = len(raw.encode("utf-8"))
    run_content_agent(
        monkeypatch,
        tmp_path,
        payload,
        raw=raw,
        limits=CoderLimits(max_response_bytes=exact_size),
    )
    with pytest.raises(RuntimeError, match="encoded response limit"):
        run_content_agent(
            monkeypatch,
            tmp_path,
            payload,
            raw=raw,
            limits=CoderLimits(max_response_bytes=exact_size - 1),
        )


def test_total_content_and_patch_limits_are_enforced_atomically(
    monkeypatch,
    tmp_path: Path,
) -> None:
    payload = desired_content_proposal("one.py", "create", "one\n")
    payload["changes"].append(
        {
            "path": "two.py",
            "operation": "create",
            "reason": "Create the second file.",
            "content": "two\n",
        }
    )
    total_content = len("one\ntwo\n".encode())
    with pytest.raises(RuntimeError, match="total encoded content limit"):
        run_content_agent(
            monkeypatch,
            tmp_path,
            payload,
            limits=CoderLimits(max_total_content_bytes=total_content - 1),
        )

    accepted = run_content_agent(monkeypatch, tmp_path, payload)
    total_patch = sum(len(change.patch.encode()) for change in accepted.changes)
    with pytest.raises(RuntimeError, match="total encoded patch limit"):
        run_content_agent(
            monkeypatch,
            tmp_path,
            payload,
            limits=CoderLimits(max_total_patch_bytes=total_patch - 1),
        )
    assert not (tmp_path / "one.py").exists()
    assert not (tmp_path / "two.py").exists()


def test_all_changes_validate_before_snapshots_and_no_mutation_occurs(
    monkeypatch,
    tmp_path: Path,
) -> None:
    app = tmp_path / "app.py"
    app.write_bytes(b"old\n")
    git_head = tmp_path / ".git" / "HEAD"
    git_head.parent.mkdir()
    git_head.write_bytes(b"ref: refs/heads/main\n")
    chat_database = tmp_path / "aegis.db"
    chat_database.write_bytes(b"chat")
    project_database = tmp_path / "data" / "project_index.db"
    project_database.parent.mkdir()
    project_database.write_bytes(b"index")
    marker = tmp_path / "command-ran"
    payload = desired_content_proposal(content="new\n")
    payload["validation_commands"] = [f"touch {marker}"]
    payload["changes"].append(
        {
            "path": "empty.py",
            "operation": "create",
            "reason": "Exercise atomic rejection.",
            "content": "",
        }
    )
    snapshot_calls: list[str] = []
    original_capture = CoderAgent._capture_expected_state

    def tracked_capture(resolved_path, operation, index):
        snapshot_calls.append(resolved_path.name)
        return original_capture(resolved_path, operation, index)

    monkeypatch.setattr(
        CoderAgent,
        "_capture_expected_state",
        staticmethod(tracked_capture),
    )
    with pytest.raises(RuntimeError, match="Empty-file creation"):
        run_content_agent(
            monkeypatch,
            tmp_path,
            payload,
            sources=(retrieved_source("app.py", "old\n"),),
        )

    assert snapshot_calls == []
    assert app.read_bytes() == b"old\n"
    assert git_head.read_bytes() == b"ref: refs/heads/main\n"
    assert chat_database.read_bytes() == b"chat"
    assert project_database.read_bytes() == b"index"
    assert not marker.exists()
    assert not (tmp_path / "empty.py").exists()


def test_complete_compatible_flow_is_deterministic_and_read_only(
    monkeypatch,
    tmp_path: Path,
) -> None:
    app = tmp_path / "app.py"
    app.write_bytes(b"old\n")
    obsolete = tmp_path / "obsolete.py"
    obsolete.write_bytes(b"obsolete\n")
    git_head = tmp_path / ".git" / "HEAD"
    git_head.parent.mkdir()
    git_head.write_bytes(b"ref: refs/heads/main\n")
    chat_database = tmp_path / "aegis.db"
    chat_database.write_bytes(b"chat")
    project_database = tmp_path / "data" / "project_index.db"
    project_database.parent.mkdir()
    project_database.write_bytes(b"index")
    marker = tmp_path / "command-ran"
    payload = desired_content_proposal("new.py", "create", "created\n")
    payload["changes"].extend(
        [
            {
                "path": "app.py",
                "operation": "replace",
                "reason": "Replace the existing file.",
                "content": "new\n",
            },
            {
                "path": "obsolete.py",
                "operation": "delete",
                "reason": "Remove the obsolete file.",
                "content": None,
            },
        ]
    )
    payload["validation_commands"] = [f"touch {marker}"]

    def forbidden_popen(*args, **kwargs):
        raise AssertionError("Coder proposal generation executed a command.")

    monkeypatch.setattr("subprocess.Popen", forbidden_popen)
    proposal = run_content_agent(
        monkeypatch,
        tmp_path,
        payload,
        sources=(retrieved_source("app.py", "old\n"),),
    )

    assert tuple(change.operation for change in proposal.changes) == (
        "create",
        "modify",
        "delete",
    )
    assert not (tmp_path / "new.py").exists()
    assert app.read_bytes() == b"old\n"
    assert obsolete.read_bytes() == b"obsolete\n"
    assert git_head.read_bytes() == b"ref: refs/heads/main\n"
    assert chat_database.read_bytes() == b"chat"
    assert project_database.read_bytes() == b"index"
    assert not marker.exists()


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
