import asyncio

import pytest

sdk = pytest.importorskip("claude_agent_sdk")

from trame_llm import claude_code  # noqa: E402
from trame_llm.core import LLMClient, ProgressType  # noqa: E402


class Demo:
    @property
    def mcp(self):
        return {"name": "Demo tools", "tools": [self.add, self.shout]}

    def add(self, a: int, b: int) -> int:
        """Add two numbers."""
        return a + b

    def shout(self, text: str) -> str:
        """Upper-case a text."""
        return text.upper()


def _client():
    client = LLMClient()
    client.register_mcp(Demo())
    asyncio.run(client._discover_mcp_tools())
    client.config.load()
    client.select(provider="claude-code")
    return client


def _fake_query(calls):
    async def query(prompt, options):
        calls.append((prompt, options))
        yield sdk.AssistantMessage(
            content=[
                sdk.TextBlock("Let me add those."),
                sdk.ToolUseBlock(
                    id="t1", name="mcp__demo_tools__add", input={"a": 2, "b": 3}
                ),
            ],
            model="sonnet",
        )
        yield sdk.UserMessage(
            content=[
                sdk.ToolResultBlock(
                    tool_use_id="t1", content=[{"type": "text", "text": "5"}]
                )
            ]
        )
        yield sdk.AssistantMessage(content=[sdk.TextBlock("It is 5.")], model="sonnet")
        yield sdk.ResultMessage(
            subtype="success",
            duration_ms=10,
            duration_api_ms=8,
            is_error=False,
            num_turns=2,
            session_id=f"session-{len(calls)}",
            usage={"input_tokens": 100, "output_tokens": 20},
        )

    return query


def test_provider_is_listed_and_needs_no_key():
    client = _client()

    assert client.connection_error is None
    assert client.config.model == "sonnet"
    assert asyncio.run(client.list_models()) == claude_code.MODELS
    info = next(
        p for p in client.config.info()["providers"] if p["id"] == "claude-code"
    )
    assert info["kind"] == "claude-code"


def test_turn_runs_through_claude_code(monkeypatch):
    client = _client()
    client.set_tool_enabled("shout", False)
    calls, heard, messages = [], [], []
    monkeypatch.setattr(sdk, "query", _fake_query(calls))

    asyncio.run(
        client.process_prompt(
            "add 2 and 3", messages=messages, progress=lambda t, m: heard.append((t, m))
        )
    )
    asyncio.run(
        client.process_prompt(
            "again", messages=messages, progress=lambda t, m: heard.append((t, m))
        )
    )

    first, second = calls[0][1], calls[1][1]
    assert first.tools == []
    assert first.setting_sources == []
    assert first.permission_mode == "dontAsk"
    assert first.allowed_tools == ["mcp__demo_tools__add"]
    assert first.disallowed_tools == ["mcp__demo_tools__shout"]
    assert "demo_tools" in first.mcp_servers
    assert first.resume is None
    assert second.resume == "session-1"

    assert (ProgressType.MCP_SELECTION, "Calling: add") in heard
    assert (ProgressType.MCP, "5") in heard
    assert (ProgressType.LLM, "Let me add those.") in heard
    assert (ProgressType.LLM_RESPONSE, "It is 5.") in heard
    assert (ProgressType.COMPLETE, "Done") in heard
    assert [m["content"] for m in messages if m["role"] in ("user", "assistant")] == [
        "add 2 and 3",
        "It is 5.",
        "again",
        "It is 5.",
    ]
    assert client.usage.input_tokens == 200


def test_app_tools_call_back_into_the_client():
    client = _client()
    (add,) = [t for s in client.mcp_servers for t in s.tools if t.name == "add"]

    result = asyncio.run(claude_code._sdk_tool(client, add).handler({"a": 2, "b": 3}))

    assert result == {"content": [{"type": "text", "text": "5"}], "is_error": False}


def test_url_servers_are_handed_over():
    client = _client()
    url_server = client.mcp_servers[0].__class__(
        name="Clock",
        target="http://localhost:8765/mcp",
        url="http://localhost:8765/mcp",
    )
    client._servers.append(url_server)

    servers, _ = claude_code.mcp_config(client)

    assert servers["clock"] == {"type": "http", "url": "http://localhost:8765/mcp"}


def test_session_entries_are_not_sent_to_chat_completions():
    messages = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "q"},
        {"role": "claude-code", "session_id": "x"},
    ]
    from trame_llm.core import CHAT_ROLES

    assert [m["role"] for m in messages if m["role"] in CHAT_ROLES] == [
        "system",
        "user",
    ]


def test_not_signed_in_gives_one_clear_error(monkeypatch):
    client = _client()
    heard, messages = [], []

    async def query(prompt, options):  # noqa: ARG001
        yield sdk.AssistantMessage(
            content=[sdk.TextBlock("Not logged in · Please run /login")],
            model="<synthetic>",
            error="authentication_failed",
        )
        yield sdk.ResultMessage(
            subtype="success",
            duration_ms=1,
            duration_api_ms=0,
            is_error=True,
            num_turns=1,
            session_id="s",
            result="Not logged in · Please run /login",
        )
        msg = "Claude Code returned an error result"
        raise sdk.ResultError(msg)

    monkeypatch.setattr(sdk, "query", query)
    asyncio.run(
        client.process_prompt(
            "hi", messages=messages, progress=lambda t, m: heard.append((t, m))
        )
    )

    errors = [m for t, m in heard if t == ProgressType.ERROR]
    assert errors == [claude_code.NOT_SIGNED_IN]
    assert not any(t == ProgressType.LLM_RESPONSE for t, _ in heard)
    assert [m for m in messages if m["role"] != "system"] == []


def test_login_command_runs_the_bundled_cli(monkeypatch):
    calls = []
    monkeypatch.setattr(
        claude_code.subprocess, "call", lambda cmd: calls.append(cmd) or 0
    )

    assert claude_code.main(["login"]) == 0
    assert claude_code.main(["status"]) == 0
    assert claude_code.main(["nope"]) == 2

    assert calls[0][0].endswith("claude")
    assert calls[0][1:] == ["auth", "login"]
    assert calls[1][1:] == ["auth", "status"]
