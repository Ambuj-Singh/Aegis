import pytest

from aegis.agents.planner.agent import PlannerAgent


def valid_payload() -> dict:
    return {
        "goal": "Stabilize",
        "summary": "A safe plan",
        "complexity": "low",
        "assumptions": [],
        "risks": [],
        "steps": [{
            "number": 1,
            "title": "Inspect",
            "description": "Inspect the repository.",
            "agent": "reviewer",
            "tools": ["read_file"],
            "validation": "Review completed.",
        }],
    }


def test_parse_fenced_json() -> None:
    parsed = PlannerAgent._parse_json('```json\n{"steps": []}\n```')
    assert parsed == {"steps": []}


def test_build_valid_plan() -> None:
    plan = PlannerAgent._build_plan(valid_payload(), "Original", "raw")
    assert plan.complexity == "low"
    assert plan.steps[0].agent == "reviewer"


@pytest.mark.parametrize(
    ("field", "value"),
    [("complexity", "huge"), ("agent", "unknown"), ("tools", ["shell"])],
)
def test_rejects_values_outside_contract(field: str, value: object) -> None:
    payload = valid_payload()
    if field == "complexity":
        payload[field] = value
    else:
        payload["steps"][0][field] = value
    with pytest.raises(RuntimeError):
        PlannerAgent._build_plan(payload, "Original", "raw")
