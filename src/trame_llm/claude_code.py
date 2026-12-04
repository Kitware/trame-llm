"""Run a turn through Claude Code, with the Claude login on the machine.

Claude Code answers the prompt and calls the app's MCP tools: servers
registered in the app's process are wrapped as SDK tools that call back into
the client, and servers reached by URL are handed to Claude Code directly.
Claude Code's own tools (shell, files, web) are switched off, and the user's
Claude Code settings are not loaded.

Sign in on the machine that runs the app with the Claude Code bundled in the
SDK:

    python -m trame_llm.claude_code login | status | logout | setup-token
"""

import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from .core import ProgressType

SESSION_ROLE = "claude-code"  # not in core.CHAT_ROLES
MODELS = ["sonnet", "opus", "haiku"]
NOT_SIGNED_IN = (
    "Claude Code is not signed in on the machine running the app. "
    "Sign in there once with: python -m trame_llm.claude_code login"
)
COMMANDS = {
    "login": ["auth", "login"],
    "status": ["auth", "status"],
    "logout": ["auth", "logout"],
    "setup-token": ["setup-token"],
}


def available() -> bool:
    try:
        import claude_agent_sdk  # noqa: F401
    except ImportError:
        return False
    return True


def _key(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]+", "_", name).strip("_").lower() or "app"


def _text(content) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(
        part.get("text", "") for part in content or [] if isinstance(part, dict)
    )


def _sdk_tool(client, mcp_tool):
    from claude_agent_sdk import tool

    @tool(mcp_tool.name, mcp_tool.description or "", mcp_tool.inputSchema)
    async def handler(args):
        result = await client.call_mcp_tool(mcp_tool.name, args)
        if isinstance(result, str):
            return {"content": [{"type": "text", "text": result}], "is_error": True}
        return {
            "content": [
                {"type": "text", "text": block.text}
                for block in result.content
                if hasattr(block, "text")
            ],
            "is_error": bool(result.is_error),
        }

    return handler


def mcp_config(client):
    """The client's MCP servers in Claude Code's format, and a map from
    Claude Code's tool names (mcp__<server>__<tool>) to the tool names."""
    from claude_agent_sdk import create_sdk_mcp_server

    servers, names = {}, {}
    for server in client.mcp_servers:
        if server.error:
            continue
        key = _key(server.name)
        if server.url:
            kind = "sse" if server.url.rstrip("/").endswith("/sse") else "http"
            servers[key] = {"type": kind, "url": server.url}
        else:
            servers[key] = create_sdk_mcp_server(
                key, tools=[_sdk_tool(client, t) for t in server.tools]
            )
        for t in server.tools:
            names[f"mcp__{key}__{t.name}"] = t.name
    return servers, names


def _session(messages):
    return next(
        (m["session_id"] for m in reversed(messages) if m.get("role") == SESSION_ROLE),
        None,
    )


async def run_turn(client, user_message, messages, report):
    """Answer one prompt with Claude Code. ``messages`` gets the prompt and
    the reply as plain text, so the conversation can carry on with another
    provider, plus the Claude Code session to resume next turn."""
    from claude_agent_sdk import (
        AssistantMessage,
        ClaudeAgentOptions,
        ResultError,
        ResultMessage,
        TextBlock,
        ToolResultBlock,
        ToolUseBlock,
        UserMessage,
        query,
    )

    servers, names = mcp_config(client)
    allowed = [q for q, name in names.items() if name not in client.disabled_tools]
    options = ClaudeAgentOptions(
        system_prompt=client.system_message(),
        model=client.config.model or None,
        mcp_servers=servers,
        tools=[],
        allowed_tools=allowed,
        disallowed_tools=[q for q in names if q not in allowed],
        permission_mode="dontAsk",
        setting_sources=[],
        max_turns=client.max_iteractions,
        resume=_session(messages),
    )

    report(ProgressType.LLM, "Claude Code processing prompt")
    reply, failed, started = [], False, time.perf_counter()
    try:
        async for message in query(prompt=user_message, options=options):
            if isinstance(message, AssistantMessage):
                if message.error:
                    if message.error == "authentication_failed":
                        report(ProgressType.ERROR, NOT_SIGNED_IN)
                        failed = True
                    continue
                calls = [b for b in message.content if isinstance(b, ToolUseBlock)]
                for block in message.content:
                    if isinstance(block, ToolUseBlock):
                        client.usage.record_tool_call()
                        report(
                            ProgressType.MCP_SELECTION,
                            f"Calling: {names.get(block.name, block.name)}",
                        )
                    elif isinstance(block, TextBlock) and block.text.strip():
                        if calls:
                            report(ProgressType.LLM, block.text)
                        else:
                            reply.append(block.text)
                            report(ProgressType.LLM_RESPONSE, block.text)
            elif isinstance(message, UserMessage) and not isinstance(
                message.content, str
            ):
                for block in message.content:
                    if isinstance(block, ToolResultBlock):
                        kind = (
                            ProgressType.MCP_ERROR
                            if block.is_error
                            else ProgressType.MCP
                        )
                        report(kind, _text(block.content))
            elif isinstance(message, ResultMessage):
                client.usage.record_claude_code(message, time.perf_counter() - started)
                if message.is_error:
                    if not failed:
                        report(
                            ProgressType.ERROR,
                            message.result
                            or "; ".join(message.errors or [message.subtype]),
                        )
                    failed = True
                    continue
                messages.append({"role": "user", "content": user_message})
                messages.append({"role": "assistant", "content": "\n\n".join(reply)})
                messages.append(
                    {"role": SESSION_ROLE, "session_id": message.session_id}
                )
                report(ProgressType.COMPLETE, "Done")
    except ResultError as e:
        if not failed:
            report(ProgressType.ERROR, str(e))


def cli_path() -> str | None:
    """The Claude Code bundled with the SDK, else one on the PATH."""
    try:
        import claude_agent_sdk
    except ImportError:
        return shutil.which("claude")
    bundled = Path(claude_agent_sdk.__file__).parent / "_bundled" / "claude"
    return str(bundled) if bundled.exists() else shutil.which("claude")


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv) or ["status"]
    if args[0] not in COMMANDS:
        print(f"usage: python -m trame_llm.claude_code [{' | '.join(COMMANDS)}]")
        return 2
    path = cli_path()
    if path is None:
        print("Claude Code not found: pip install 'trame-llm[claude]'")
        return 1
    return subprocess.call([path, *COMMANDS[args[0]], *args[1:]])


if __name__ == "__main__":
    sys.exit(main())
