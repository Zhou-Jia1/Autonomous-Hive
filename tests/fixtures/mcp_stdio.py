"""An actual stateful MCP service used only by protocol integration tests."""

from mcp.server.fastmcp import FastMCP

service = FastMCP("stateful-test")
state = {"value": "empty"}


@service.tool()
def remember(value: str) -> dict[str, str]:
    state["value"] = value
    return dict(state)


@service.tool()
def recall() -> dict[str, str]:
    return dict(state)


if __name__ == "__main__":
    service.run(transport="stdio")
