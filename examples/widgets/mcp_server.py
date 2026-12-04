"""A small MCP server to connect to by URL from the widgets example.

    python mcp_server.py      # serves http://localhost:8765/mcp

Then add that URL in the app's MCP servers panel.
"""

from datetime import datetime, timezone

from fastmcp import FastMCP

mcp = FastMCP("Clock", instructions="Tools that read the server clock.")


@mcp.tool
def utc_time() -> str:
    """The current date and time in UTC, ISO 8601."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@mcp.tool
def day_of_week(date: str) -> str:
    """The day of the week of an ISO date such as 2026-12-03."""
    return datetime.fromisoformat(date).strftime("%A")


if __name__ == "__main__":
    mcp.run(transport="http", host="0.0.0.0", port=8765)
