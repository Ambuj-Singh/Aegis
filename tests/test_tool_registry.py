from aegis.tools.registry import ToolRegistry


def test_terminal_tool_is_disabled() -> None:
    registry = ToolRegistry()
    assert "terminal" not in registry.names()
    result = registry.execute("terminal", command="pwd")
    assert not result.success
    assert "unavailable" in (result.error or "")
