import json
import re
from typing import Any


def parse_json_object(raw_response: str, subject: str) -> dict[str, Any]:
    """Parse a model response using the planner's established rules."""
    cleaned = raw_response.strip()

    fenced_match = re.search(
        r"```(?:json)?\s*(\{.*\})\s*```",
        cleaned,
        flags=re.DOTALL | re.IGNORECASE,
    )
    if fenced_match:
        cleaned = fenced_match.group(1)

    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        first_brace = cleaned.find("{")
        last_brace = cleaned.rfind("}")
        if first_brace == -1 or last_brace <= first_brace:
            raise RuntimeError(
                f"{subject} did not return a JSON object.\n\n"
                f"Raw response:\n{raw_response}"
            )

        candidate = cleaned[first_brace:last_brace + 1]
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError as exc:
            raise RuntimeError(
                f"{subject} returned invalid JSON.\n\n"
                f"Raw response:\n{raw_response}"
            ) from exc

    if not isinstance(parsed, dict):
        raise RuntimeError(f"{subject} response must be a JSON object.")
    return parsed
