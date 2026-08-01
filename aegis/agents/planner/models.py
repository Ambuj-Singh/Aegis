from dataclasses import dataclass, field


@dataclass(frozen=True)
class PlanStep:
    number: int
    title: str
    description: str
    agent: str
    tools: list[str] = field(default_factory=list)
    validation: str = ""


@dataclass(frozen=True)
class ExecutionPlan:
    goal: str
    summary: str
    complexity: str
    steps: list[PlanStep]
    risks: list[str] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    raw_response: str = ""

    def as_text(self) -> str:
        lines: list[str] = [
            f"Goal: {self.goal}",
            f"Complexity: {self.complexity}",
            "",
            self.summary,
            "",
            "Steps:",
        ]

        for step in self.steps:
            lines.append("")
            lines.append(
                f"{step.number}. {step.title} [{step.agent}]"
            )
            lines.append(f"   {step.description}")

            if step.tools:
                lines.append(
                    f"   Tools: {', '.join(step.tools)}"
                )

            if step.validation:
                lines.append(
                    f"   Validation: {step.validation}"
                )

        if self.assumptions:
            lines.extend(["", "Assumptions:"])

            for assumption in self.assumptions:
                lines.append(f"- {assumption}")

        if self.risks:
            lines.extend(["", "Risks:"])

            for risk in self.risks:
                lines.append(f"- {risk}")

        return "\n".join(lines)
