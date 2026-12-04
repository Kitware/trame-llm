import asyncio
import socket
from contextlib import suppress

from fastmcp import FastMCP

from trame_llm.core import LLMClient


class Controller:
    @property
    def mcp(self):
        return {
            "name": "Demo",
            "instructions": "Demo tools.",
            "tools": [self.add, self.shout],
        }

    def add(self, a: int, b: int) -> int:
        """Add two numbers."""
        return a + b

    def shout(self, text: str) -> str:
        """Upper-case a text."""
        return text.upper()


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


async def _serve(mcp, check):
    port = _free_port()
    task = asyncio.create_task(
        mcp.run_http_async(host="127.0.0.1", port=port, show_banner=False)
    )
    for _ in range(50):
        await asyncio.sleep(0.1)
        with suppress(OSError):
            socket.create_connection(("127.0.0.1", port), 0.2).close()
            break
    try:
        return await check(f"http://127.0.0.1:{port}/mcp")
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


def _tool_names(client):
    return sorted(t["function"]["name"] for t in client.tools)


def test_in_process_server_and_tool_toggle():
    client = LLMClient()
    client.register_mcp(Controller())
    asyncio.run(client._discover_mcp_tools())

    assert _tool_names(client) == ["add", "shout"]
    assert "Demo tools." in client.system_message()

    client.set_tool_enabled("shout", False)
    assert _tool_names(client) == ["add"]
    info = client.mcp_info()
    assert info[0]["name"] == "Demo"
    assert {t["name"]: t["enabled"] for t in info[0]["tools"]} == {
        "add": True,
        "shout": False,
    }


def test_server_by_url():
    remote = FastMCP("Remote", instructions="Remote dice.")

    @remote.tool
    def roll(sides: int) -> int:
        """Roll a die."""
        return sides

    async def check(url):
        client = LLMClient()
        client.register_mcp(Controller())
        await client._discover_mcp_tools()
        server = await client.add_mcp_server(url)
        result = await client.call_mcp_tool("roll", {"sides": 6})
        return client, server, result

    client, server, result = asyncio.run(_serve(remote, check))

    assert server.name == "Remote"
    assert server.error is None
    assert _tool_names(client) == ["add", "roll", "shout"]
    assert "Remote dice." in client.system_message()
    assert result.structured_content == {"result": 6}

    client.remove_mcp_server("Remote")
    assert _tool_names(client) == ["add", "shout"]


def test_unreachable_url_reports_an_error():
    client = LLMClient()
    url = f"http://127.0.0.1:{_free_port()}/mcp"

    server = asyncio.run(client.add_mcp_server(url))

    assert server.error
    assert server.tools == []
    assert client.mcp_info()[0]["error"] == server.error


def test_concurrent_initialize_waits_for_discovery():
    client = LLMClient()
    client.register_mcp(Controller())

    async def run():
        first = asyncio.create_task(client.initialize())
        await asyncio.sleep(0)
        await client.initialize()
        names = _tool_names(client)
        await first
        return names

    assert asyncio.run(run()) == ["add", "shout"]
