import asyncio
import json
import logging
import os
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum

from dotenv import load_dotenv
from fastmcp import Client, FastMCP
from openai import AsyncOpenAI
from openai.types.chat.chat_completion_message_tool_call import (
    ChatCompletionMessageToolCall,
    Function,
)

from .history import compact_tool_results
from .text_tool_calls import tool_calls_from_text
from .usage import UsageTracker

logger = logging.getLogger(__name__)

# Roles chat.completions accepts; other entries (such as a Claude Code
# session) stay in the history without being sent.
CHAT_ROLES = {"system", "user", "assistant", "tool"}

DEFAULT_STYLE = {"icon": "mdi-dots-horizontal", "tone": "info", "side": "end"}

# tone names the meaning of a message; each client maps it to a color through
# the --trame-llm-<tone> CSS variables in serve/tones.css.
MSG_STYLES = {
    "request": {"tone": "user", "side": "start", "can_replay": True},
    "user": {"icon": "mdi-account", "tone": "user", "side": "end", "step": True},
    "llm": {"icon": "mdi-brain", "tone": "assistant", "side": "end", "step": True},
    "llm-response": {"icon": "mdi-brain", "tone": "assistant", "side": "end"},
    "mcp-selection": {
        "icon": "mdi-source-branch",
        "tone": "info",
        "side": "end",
        "step": True,
    },
    "mcp": {"icon": "mdi-cog", "tone": "info", "side": "end", "step": True},
    "mcp-error": {"icon": "mdi-cog", "tone": "error", "side": "end", "step": True},
    "tool": {"icon": "mdi-hammer", "tone": "tool", "side": "end", "step": True},
    "result": {"icon": "mdi-check", "tone": "success", "side": "end", "step": True},
    "complete": {
        "icon": "mdi-flag-checkered",
        "tone": "success",
        "side": "end",
        "step": True,
    },
    "incomplete": {
        "icon": "mdi-chat-processing-outline",
        "tone": "warning",
        "side": "end",
    },
    "error": {"icon": "mdi-alert", "tone": "error", "side": "end"},
    "refusal": {"icon": "mdi-account-remove", "tone": "error", "side": "end"},
    "max-iteration": {"icon": "mdi-refresh-auto", "tone": "warning", "side": "end"},
}


class ProgressType(Enum):
    REQUEST = "request"
    USER = "user"
    LLM = "llm"
    LLM_RESPONSE = "llm-response"
    MCP_SELECTION = "mcp-selection"
    MCP = "mcp"
    MCP_ERROR = "mcp-error"
    TOOL = "tool"
    RESULT = "result"
    COMPLETE = "complete"
    ERROR = "error"
    INCOMPLETE = "incomplete"
    LLM_REFUSAL = "refusal"
    MAX_ITERATION = "max-iteration"

    @property
    def style(self):
        return MSG_STYLES.get(self.value, DEFAULT_STYLE)


@dataclass
class ProviderConfig:
    name: str
    base_url: str | None
    default_model: str
    key_env: str | None = None
    local: bool = False
    model: str | None = None
    kind: str = "openai"
    api_key: str | None = field(default=None, repr=False)

    def info(self, provider_id: str) -> dict:
        """What a UI may show: everything but the key."""
        return {
            "id": provider_id,
            "name": self.name,
            "base_url": self.base_url,
            "default_model": self.default_model,
            "model": self.model,
            "local": self.local,
            "kind": self.kind,
            "has_key": bool(self.api_key),
        }


def default_providers() -> dict[str, ProviderConfig]:
    return {
        "openai": ProviderConfig(
            name="OpenAI",
            base_url="https://api.openai.com/v1",
            default_model="gpt-4o",
            key_env="OPENAI_API_KEY",
        ),
        "anthropic": ProviderConfig(
            name="Anthropic",
            base_url="https://api.anthropic.com/v1/",
            default_model="claude-opus-4-5",
            key_env="ANTHROPIC_API_KEY",
        ),
        "gemini": ProviderConfig(
            name="Gemini",
            base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
            default_model="gemini-2.0-flash",
            key_env="GEMINI_API_KEY",
        ),
        "nim": ProviderConfig(
            name="NVIDIA NIM",
            base_url="https://integrate.api.nvidia.com/v1",
            default_model="meta/llama-3.3-70b-instruct",
            key_env="NVIDIA_API_KEY",
        ),
        "llama": ProviderConfig(
            name="Local (Ollama, LM Studio)",
            base_url="http://localhost:11434/v1",
            default_model="llama3",
            local=True,
        ),
        "claude-code": ProviderConfig(
            name="Claude Code (your Claude login)",
            base_url=None,
            default_model="sonnet",
            kind="claude-code",
        ),
    }


@dataclass
class LLMConfig:
    provider: str | None = None
    model: str | None = None
    providers: dict[str, ProviderConfig] = field(default_factory=default_providers)

    def load(self):
        """Starting choice from the environment: LLM_PROVIDER, LLM_MODEL,
        LLM_API_KEY and LLM_BASEURL apply to the chosen provider, and each
        provider also reads its own key variable (OPENAI_API_KEY, ...)."""
        load_dotenv()
        for provider in self.providers.values():
            if provider.key_env:
                provider.api_key = os.getenv(provider.key_env) or provider.api_key
        self.provider = os.getenv("LLM_PROVIDER", self.provider or "openai")
        if (active := self.active_provider) is not None:
            active.api_key = os.getenv("LLM_API_KEY") or active.api_key
            active.base_url = os.getenv("LLM_BASEURL") or active.base_url
            self.model = os.getenv("LLM_MODEL") or active.default_model

    @property
    def active_provider(self):
        return self.providers.get(self.provider)

    def info(self) -> dict:
        return {
            "provider": self.provider,
            "model": self.model,
            "providers": [p.info(k) for k, p in self.providers.items()],
        }


@dataclass
class McpServer:
    """An MCP server the client talks to: one registered in the app's own
    process, or a running server reached by URL."""

    name: str
    target: object
    url: str | None = None
    instructions: str = ""
    tools: list = field(default_factory=list)
    resources: list = field(default_factory=list)
    error: str | None = None


class LLMClient:
    """LLM client using chat.completions — compatible with Ollama, LM Studio, and OpenAI."""

    DEFAULT_SYSTEM_PROMPT = (
        "You are a helpful assistant with several tools to help perform the query."
    )

    def __init__(
        self,
        max_iteractions=5,
        cost_model=None,
        system_prompt: str | None = None,
        history_full_turns: int | None = 2,
        history_tool_result_chars: int = 800,
    ):
        """
        Args:
            history_full_turns: user turns whose tool results are kept in full;
                older tool results are compacted. None keeps everything.
            history_tool_result_chars: size limit for a compacted tool result.
        """
        self.openai_client = None
        self.connection_error = None
        self._available_tools = []
        self._available_resources = []
        self._servers = []
        self.disabled_tools = set()
        self._tool_name_2_mcp = {}
        self._resource_uri_2_mcp = {}
        self.config = LLMConfig()
        self._progress_handler = None
        self.is_initialized = False
        self._initializing = None
        self._max_iteractions = max_iteractions
        self._messages = []  # conversation history for chat.completions
        self.usage = UsageTracker(cost_model)
        self.system_prompt = system_prompt or self.DEFAULT_SYSTEM_PROMPT
        self.history_full_turns = history_full_turns
        self.history_tool_result_chars = history_tool_result_chars

    def system_message(self) -> str:
        """The system prompt followed by the instructions of each registered MCP."""
        instructions = [s.instructions for s in self._servers if s.instructions]
        return "\n\n".join([self.system_prompt, *instructions])

    @property
    def max_iteractions(self):
        return self._max_iteractions

    @max_iteractions.setter
    def max_iteractions(self, value):
        self._max_iteractions = value

    def clear_conversation(self):
        """Clear conversation history to start fresh."""
        self._messages = []

    def get_cost(self) -> dict:
        """Session usage: calls, tokens, model time, and cost if a cost model is set."""
        return self.usage.summary(self.config.model if self.config else None)

    def reset_cost(self):
        """Reset the session usage counters."""
        self.usage.reset()

    def register_mcp(self, controller):
        config = dict(controller.mcp)
        resources = config.pop("resources", {})
        mcp = FastMCP(**config)
        if resources:
            for k, v in resources.items():
                mcp.resource(k)(v)
        self._servers.append(
            McpServer(
                name=self._unique_name(mcp.name),
                target=mcp,
                instructions=(config.get("instructions") or "").strip(),
            )
        )

    async def add_mcp_server(self, url: str, name: str | None = None) -> McpServer:
        """Connect to a running MCP server by URL (streamable HTTP, or SSE for
        URLs ending in /sse) and make its tools available."""
        url = url.strip()
        server = next((s for s in self._servers if s.url == url), None)
        if server is None:
            server = McpServer(name=self._unique_name(name or url), target=url, url=url)
            self._servers.append(server)
        await self._discover_server(server, rename=name is None)
        self._index_tools()
        return server

    def remove_mcp_server(self, name: str):
        self._servers = [s for s in self._servers if s.name != name]
        self._index_tools()

    def set_tool_enabled(self, tool_name: str, enabled: bool):
        if enabled:
            self.disabled_tools.discard(tool_name)
        else:
            self.disabled_tools.add(tool_name)

    @property
    def mcp_servers(self):
        return list(self._servers)

    def mcp_info(self) -> list[dict]:
        """The servers and their tools, for a UI."""
        return [
            {
                "name": s.name,
                "url": s.url,
                "error": s.error,
                "tools": [
                    {
                        "name": t.name,
                        "description": (t.description or "").strip().split("\n")[0],
                        "enabled": t.name not in self.disabled_tools,
                    }
                    for t in s.tools
                ],
            }
            for s in self._servers
        ]

    def _unique_name(self, name):
        taken = {s.name for s in self._servers}
        candidate, i = name, 2
        while candidate in taken:
            candidate, i = f"{name} ({i})", i + 1
        return candidate

    @property
    def tools(self):
        return [
            t
            for t in self._available_tools
            if t["function"]["name"] not in self.disabled_tools
        ]

    @property
    def resources(self):
        return self._available_resources

    def set_progress_handler(self, value):
        self._progress_handler = value

    def _progress(self, msg_type: ProgressType, msg: str):
        if self._progress_handler is not None:
            self._progress_handler(msg_type, msg)

    async def read_resource(self, uri: str) -> str:
        try:
            mcp = self._resource_uri_2_mcp.get(uri)
            if mcp:
                async with Client(mcp) as client:
                    result = await client.read_resource(uri)
                    if result and len(result) > 0:
                        content = result[0]
                        if hasattr(content, "text"):
                            return content.text
                        if hasattr(content, "blob"):
                            return f"[Binary content: {len(content.blob)} bytes]"
                    return str(result)
            return f"No MCP found for resource {uri}"
        except Exception as e:
            return f"Error reading resource {uri}: {e!s}"

    async def initialize(self, **_):
        """Load the configuration and discover MCP tools once; concurrent
        callers all wait for the same run."""
        if self._initializing is None:
            self._initializing = asyncio.ensure_future(self._initialize())
        await self._initializing

    async def _initialize(self):
        self.config.load()
        self._connect()
        await self._discover_mcp_tools()
        self.is_initialized = True

    def _connect(self):
        """Create the API client for the current provider. A provider that is
        missing its key or URL leaves the client unset, with the reason in
        connection_error, so the app can still start and offer a model picker."""
        self.openai_client = None
        self.connection_error = None
        provider = self.config.active_provider
        if provider is None:
            self.connection_error = f"Unknown provider: {self.config.provider}"
        elif provider.kind == "claude-code":
            from . import claude_code

            if not claude_code.available():
                self.connection_error = "Claude Code needs the claude extra: pip install 'trame-llm[claude]'"
        elif not provider.base_url:
            self.connection_error = f"{provider.name}: no base URL"
        elif not provider.api_key and not provider.local:
            self.connection_error = f"{provider.name}: no API key"
        else:
            self.openai_client = AsyncOpenAI(
                api_key=provider.api_key or "none", base_url=provider.base_url
            )

        logger.info(
            "Provider %s, model %s, base URL %s%s",
            self.config.provider,
            self.config.model,
            provider.base_url if provider else None,
            f" ({self.connection_error})" if self.connection_error else "",
        )

    def select(self, provider=None, model=None, api_key=None, base_url=None):
        """Switch provider, model, key or base URL while the app runs.
        The conversation history is kept."""
        if provider is not None:
            if provider not in self.config.providers:
                msg = f"Unknown provider: {provider}"
                raise ValueError(msg)
            if provider != self.config.provider:
                self.config.active_provider.model = self.config.model
                self.config.provider = provider
                target = self.config.active_provider
                model = model or target.model or target.default_model
        target = self.config.active_provider
        if api_key:
            target.api_key = api_key
        if base_url:
            target.base_url = base_url
        if model:
            self.config.model = model
            target.model = model
        self._connect()

    async def list_models(self, provider=None) -> list[str]:
        """Models the provider reports, or its default model if it can't be asked."""
        config = self.config.providers[provider or self.config.provider]
        if config.kind == "claude-code":
            from . import claude_code

            return list(claude_code.MODELS)
        models = []
        if config.base_url and (config.api_key or config.local):
            try:
                client = AsyncOpenAI(
                    api_key=config.api_key or "none",
                    base_url=config.base_url,
                    timeout=10,
                )
                models = sorted(
                    m.id
                    for m in (await client.models.list()).data
                    if "embed" not in m.id
                )
            except Exception as e:
                logger.info("Could not list %s models: %s", config.name, e)
        return models or [config.default_model]

    async def _discover_mcp_tools(self):
        for server in self._servers:
            await self._discover_server(server)
        self._index_tools()

    async def _discover_server(self, server: McpServer, rename: bool = False):
        server.error = None
        try:
            async with Client(server.target) as client:
                server.tools = await client.list_tools()
                try:
                    server.resources = await client.list_resources()
                except Exception:
                    server.resources = []
                if server.url:
                    init = client.initialize_result
                    server.instructions = (init.instructions or "").strip()
                    if rename and init.serverInfo and init.serverInfo.name:
                        server.name = self._unique_name(init.serverInfo.name)
        except Exception as e:
            logger.warning("MCP server %s: %s", server.name, e)
            server.tools, server.resources = [], []
            server.error = str(e) or type(e).__name__

    def _index_tools(self):
        self._tool_name_2_mcp = {}
        self._resource_uri_2_mcp = {}
        tools, resources = [], []
        for server in self._servers:
            for tool in server.tools:
                self._tool_name_2_mcp[tool.name] = server.target
                tools.append(tool)
            for resource in server.resources:
                self._resource_uri_2_mcp[str(resource.uri)] = server.target
                resources.append(resource)

        logger.info("%d tools and %d resources discovered", len(tools), len(resources))

        # chat.completions tool format: nested under "function" key
        self._available_tools = [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.inputSchema,
                },
            }
            for tool in tools
        ]
        self._available_resources = [
            {
                "uri": str(resource.uri),
                "name": resource.name,
                "description": resource.description,
            }
            for resource in resources
        ]

    async def call_mcp_tool(self, tool_name, arguments):
        try:
            mcp = self._tool_name_2_mcp.get(tool_name)
            if mcp:
                async with Client(mcp) as client:
                    return await client.call_tool(tool_name, arguments=arguments)
            return f"No MCP found for tool {tool_name}"
        except Exception as e:
            return f"Error calling tool {tool_name}: {e!s}"

    async def read_mcp_resource(self, uri):
        mcp = self._resource_uri_2_mcp.get(uri)
        async with Client(mcp) as client:
            return await client.read_resource(uri)

    def log_response(self, response, elapsed: float = 0.0, progress=None):
        """Record usage and report progress for a chat.completions response."""
        report = progress or self._progress
        self.usage.record_response(response, elapsed)

        if not response.choices:
            return
        choice = response.choices[0]
        msg = choice.message
        if choice.finish_reason == "length":
            report(ProgressType.INCOMPLETE, "Max tokens reached")
            return
        if choice.finish_reason == "content_filter":
            report(ProgressType.LLM_REFUSAL, "Content filtered")
            return
        if msg.refusal:
            report(ProgressType.LLM_REFUSAL, msg.refusal)
            return
        if msg.tool_calls:
            for tc in msg.tool_calls:
                report(ProgressType.MCP_SELECTION, f"Calling: {tc.function.name}")
        elif msg.content:
            report(ProgressType.LLM_RESPONSE, msg.content)
        else:
            logger.info(
                "Reply with no content or tool calls (finish_reason=%s)",
                choice.finish_reason,
            )

    async def _create_with_retry(self, messages, report, attempts: int = 3):
        """One chat completion. Ollama answers a malformed tool call with a 500 "error parsing
        tool call": retry at a slightly higher temperature, since temperature 0 repeats it, and
        as a last resort ask for a text answer from the results so far, with no tools."""
        from openai import InternalServerError

        for attempt in range(attempts):
            try:
                return await self.openai_client.chat.completions.create(
                    model=self.config.model,
                    messages=[m for m in messages if m["role"] in CHAT_ROLES],
                    tools=self.tools or None,
                    temperature=0.0 if attempt == 0 else 0.3,
                )
            except InternalServerError as e:
                if "error parsing tool call" not in str(e):
                    raise
                report(ProgressType.LLM, "Retrying after a malformed tool call")
        note = {
            "role": "system",
            "content": "Your last tool call could not be parsed. Answer the user "
            "now in plain text from the tool results so far.",
        }
        return await self.openai_client.chat.completions.create(
            model=self.config.model,
            messages=[*(m for m in messages if m["role"] in CHAT_ROLES), note],
            temperature=0.0,
        )

    async def process_prompt(self, user_message, messages=None, progress=None):
        """Answer a prompt, calling tools as needed.

        ``messages`` is the conversation's history, extended in place; it
        defaults to the client's own list. ``progress(msg_type, text)``
        receives this call's progress in place of the client's handler, so
        several conversations can run at once and each hears only its own.
        """
        messages = self._messages if messages is None else messages
        report = progress or self._progress
        try:
            report(ProgressType.USER, "User prompt received")

            provider = self.config.active_provider
            if (
                provider
                and provider.kind == "claude-code"
                and not self.connection_error
            ):
                from . import claude_code

                if not messages:
                    messages.append({"role": "system", "content": ""})
                await claude_code.run_turn(self, user_message, messages, report)
                return

            if self.openai_client is None:
                msg = self.connection_error or "No model is connected"
                raise ValueError(msg)

            report(ProgressType.LLM, "LLM processing prompt")

            # Build or extend message history for conversation continuity
            if not messages:
                messages.append({"role": "system", "content": ""})
            if messages[0]["role"] == "system":
                messages[0]["content"] = self.system_message()
            messages.append({"role": "user", "content": user_message})
            if self.history_full_turns is not None:
                compact_tool_results(
                    messages,
                    self.history_full_turns,
                    self.history_tool_result_chars,
                )

            iteration = 0
            while iteration < self._max_iteractions:
                iteration += 1

                t0 = time.perf_counter()
                response = await self._create_with_retry(messages, report)
                elapsed = time.perf_counter() - t0

                self.log_response(response, elapsed, report)

                msg = response.choices[0].message

                if not msg.tool_calls and msg.content:
                    calls = tool_calls_from_text(msg.content, self.tools)
                    if calls:
                        msg.tool_calls = [
                            ChatCompletionMessageToolCall(
                                id=f"call_{uuid.uuid4().hex[:8]}",
                                type="function",
                                function=Function(
                                    name=name, arguments=json.dumps(args)
                                ),
                            )
                            for name, args in calls
                        ]
                        msg.content = None
                        logger.info(
                            "Read %d tool call(s) from the reply text: %s",
                            len(calls),
                            [name for name, _ in calls],
                        )

                # Ollama rejects assistant messages without content, so always send it
                assistant_msg = {"role": "assistant", "content": msg.content or ""}
                if msg.tool_calls:
                    assistant_msg["tool_calls"] = [
                        tc.model_dump() for tc in msg.tool_calls
                    ]
                messages.append(assistant_msg)

                # No tool calls → done
                if not msg.tool_calls:
                    report(ProgressType.COMPLETE, "Done")
                    return

                # Execute all tool calls and collect results
                for tc in msg.tool_calls:
                    tool_name = tc.function.name
                    arguments = json.loads(tc.function.arguments)
                    mcp_result = await self.call_mcp_tool(tool_name, arguments)
                    self.usage.record_tool_call()

                    if isinstance(mcp_result, str):
                        content = json.dumps({"error": mcp_result})
                        report(ProgressType.MCP_ERROR, mcp_result)
                    else:
                        content = json.dumps(mcp_result.structured_content)
                        if mcp_result.is_error:
                            report(ProgressType.MCP_ERROR, str(mcp_result))
                        else:
                            for m in mcp_result.content:
                                report(ProgressType.MCP, m.text)

                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "content": content,
                        }
                    )

            report(
                ProgressType.MAX_ITERATION,
                f"We reached the limit of iterations ({self._max_iteractions}).",
            )

        except Exception as e:
            logger.exception("Prompt failed")
            report(ProgressType.ERROR, str(e))
