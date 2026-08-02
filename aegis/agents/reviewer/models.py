from __future__ import annotations

from dataclasses import dataclass


VALID_REVIEW_VERDICTS = frozenset(
    {
        "approve",
        "approve_with_warnings",
        "request_changes",
        "unable_to_review",
    }
)
VALID_REVIEW_SEVERITIES = frozenset(
    {"info", "low", "medium", "high", "critical"}
)
VALID_REVIEW_CATEGORIES = frozenset(
    {
        "correctness",
        "security",
        "maintainability",
        "performance",
        "testing",
        "scope",
        "compatibility",
    }
)
VALID_VALIDATION_ASSESSMENTS = frozenset(
    {"not_run", "passed", "failed", "timed_out", "rejected"}
)

DEFAULT_MAX_REVIEW_RESPONSE_BYTES = 100_000
DEFAULT_MAX_REVIEW_EVIDENCE_BYTES = 400_000
DEFAULT_MAX_REVIEW_VALIDATION_OUTPUT_BYTES = 100_000
DEFAULT_MAX_REVIEW_FINDINGS = 20
DEFAULT_MAX_REVIEW_SUMMARY_BYTES = 2_000
DEFAULT_MAX_REVIEW_TITLE_BYTES = 200
DEFAULT_MAX_REVIEW_DETAILS_BYTES = 4_000
DEFAULT_MAX_REVIEW_RECOMMENDATION_BYTES = 2_000
DEFAULT_MAX_REVIEW_MISSING_TESTS = 20
DEFAULT_MAX_REVIEW_RESIDUAL_RISKS = 20
DEFAULT_MAX_REVIEW_LIST_ITEM_BYTES = 2_000
DEFAULT_MAX_REVIEW_STATIC_DIAGNOSTICS = 100
DEFAULT_MAX_REVIEW_STATIC_PATH_BYTES = 512
DEFAULT_MAX_REVIEW_STATIC_CODE_BYTES = 64
DEFAULT_MAX_REVIEW_STATIC_MESSAGE_BYTES = 500
DEFAULT_MAX_REVIEW_STATIC_EVIDENCE_BYTES = 50_000


@dataclass(frozen=True, slots=True)
class ReviewerLimits:
    max_response_bytes: int = DEFAULT_MAX_REVIEW_RESPONSE_BYTES
    max_evidence_bytes: int = DEFAULT_MAX_REVIEW_EVIDENCE_BYTES
    max_validation_output_bytes: int = (
        DEFAULT_MAX_REVIEW_VALIDATION_OUTPUT_BYTES
    )
    max_findings: int = DEFAULT_MAX_REVIEW_FINDINGS
    max_summary_bytes: int = DEFAULT_MAX_REVIEW_SUMMARY_BYTES
    max_title_bytes: int = DEFAULT_MAX_REVIEW_TITLE_BYTES
    max_details_bytes: int = DEFAULT_MAX_REVIEW_DETAILS_BYTES
    max_recommendation_bytes: int = DEFAULT_MAX_REVIEW_RECOMMENDATION_BYTES
    max_missing_tests: int = DEFAULT_MAX_REVIEW_MISSING_TESTS
    max_residual_risks: int = DEFAULT_MAX_REVIEW_RESIDUAL_RISKS
    max_list_item_bytes: int = DEFAULT_MAX_REVIEW_LIST_ITEM_BYTES
    max_static_diagnostics: int = DEFAULT_MAX_REVIEW_STATIC_DIAGNOSTICS
    max_static_path_bytes: int = DEFAULT_MAX_REVIEW_STATIC_PATH_BYTES
    max_static_code_bytes: int = DEFAULT_MAX_REVIEW_STATIC_CODE_BYTES
    max_static_message_bytes: int = DEFAULT_MAX_REVIEW_STATIC_MESSAGE_BYTES
    max_static_evidence_bytes: int = DEFAULT_MAX_REVIEW_STATIC_EVIDENCE_BYTES

    def __post_init__(self) -> None:
        for name in self.__dataclass_fields__:
            if getattr(self, name) < 1:
                raise ValueError(f"{name} must be a positive integer.")


@dataclass(frozen=True, slots=True)
class ReviewFinding:
    severity: str
    category: str
    path: str | None
    title: str
    details: str
    recommendation: str


@dataclass(frozen=True, slots=True)
class ReviewResult:
    verdict: str
    summary: str
    findings: tuple[ReviewFinding, ...]
    missing_tests: tuple[str, ...] = ()
    residual_risks: tuple[str, ...] = ()
    validation_assessment: str = "not_run"
