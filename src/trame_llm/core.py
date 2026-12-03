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

DEFAULT_STYLE = {
    "icon": "mdi-dots-horizontal",
    "color": "green-lighten-3",
    "class": "mb-1",
}

MSG_STYLES = {
    "request": {
        "color": "blue-lighten-3",
        "class": "mb-1 mr-2",
        "border": "start",
        "can_replay": True,
    },
    "user": {
        "icon": "mdi-account",
        "color": "blue-lighten-3",
        "class": "mb-1 ml-2",
        "border": "end",
    },
    "llm": {
        "icon": "mdi-brain",
        "color": "purple-lighten-3",
        "class": "mb-1 ml-2",
        "border": "end",
    },
    "llm-response": {
        "icon": "mdi-brain",
        "color": "purple-lighten-3",
        "class": "mb-1 ml-2",
        "border": "end",
    },
    "mcp-selection": {
        "icon": "mdi-source-branch",
        "color": "blue-lighten-4",
        "class": "mb-1 ml-2",
        "border": "end",
    },
    "mcp": {
        "icon": "mdi-cog",
        "color": "blue-lighten-5",
        "class": "mb-1 ml-2",
        "border": "end",
    },
    "mcp-error": {
        "icon": "mdi-cog",
        "color": "red-lighten-3",
        "class": "mb-1 ml-2",
        "border": "end",
    },
    "tool": {
        "icon": "mdi-hammer",
        "color": "yellow-lighten-3",
        "class": "mb-1 ml-2",
        "border": "end",
    },
    "result": {
        "icon": "mdi-check",
        "color": "green-lighten-3",
        "class": "mb-1 ml-2",
        "border": "end",
    },
    "complete": {
        "icon": "mdi-flag-checkered",
        "color": "teal-lighten-3",
        "class": "mb-1 ml-2",
        "border": "end",
    },
    "incomplete": {
        "icon": "mdi-chat-processing-outline",
        "color": "orange-lighten-3",
        "class": "mb-1 ml-2",
        "border": "end",
    },
    "error": {
        "icon": "mdi-alert",
        "color": "red-lighten-3",
        "class": "mb-1 ml-2",
        "border": "end",
    },
    "refusal": {
        "icon": "mdi-account-remove",
        "color": "red-lighten-3",
        "class": "mb-1 ml-2",
        "border": "end",
    },
    "max-iteration": {
        "icon": "mdi-refresh-auto",
        "color": "red-lighten-3",
        "class": "mb-1 ml-2",
        "border": "end",
    },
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
    api_key: str | None
    base_url: str | None
    default_model: str = "gpt-4"


@dataclass
class LLMConfig:
    provider: str | None = None
    model: str | None = None
    providers: dict[str, ProviderConfig] = field(default_factory=dict)

    def load(self):
        load_dotenv()
        self.provider = os.getenv("LLM_PROVIDER", "openai")
        api_key = os.getenv("LLM_API_KEY", "")
        self.providers["openai"] = ProviderConfig(
            name="OpenAI",
            api_key=api_key,
            base_url=os.getenv("LLM_BASEURL", "https://api.openai.com/v1"),
            default_model="gpt-4o",
        )
        self.providers["llama"] = ProviderConfig(
            name="Llama",
            api_key=api_key,
            base_url=os.getenv("LLM_BASEURL", "http://localhost:8000/v1"),
            default_model="llama3",
        )
        self.providers["anthropic"] = ProviderConfig(
            name="Anthropic",
            api_key=api_key,
            base_url="https://api.anthropic.com/v1/",
            default_model="claude-opus-4-5",
        )
        self.providers["gemini"] = ProviderConfig(
            name="Gemini",
            api_key=api_key,
            base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
            default_model="gemini-2.0-flash",
        )
        self.model = os.getenv("LLM_MODEL") or self.active_provider.default_model

    @property
    def active_provider(self):
        return self.providers.get(self.provider)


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
        self._available_tools = []
        self._available_resources = []
        self._mcps = []
        self._tool_name_2_mcp = {}
        self._resource_uri_2_mcp = {}
        self.config = LLMConfig()
        self._progress_handler = None
        self.is_initialized = False
        self._max_iteractions = max_iteractions
        self._messages = []  # conversation history for chat.completions
        self.usage = UsageTracker(cost_model)
        self.system_prompt = system_prompt or self.DEFAULT_SYSTEM_PROMPT
        self._mcp_instructions = []
        self.history_full_turns = history_full_turns
        self.history_tool_result_chars = history_tool_result_chars

    def system_message(self) -> str:
        """The system prompt followed by the instructions of each registered MCP."""
        return "\n\n".join([self.system_prompt, *self._mcp_instructions])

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
        if instructions := (config.get("instructions") or "").strip():
            self._mcp_instructions.append(instructions)
        mcp = FastMCP(**config)
        if resources:
            for k, v in resources.items():
                mcp.resource(k)(v)
        self._mcps.append(mcp)

    @property
    def tools(self):
        return self._available_tools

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
        if self.is_initialized:
            return
        self.is_initialized = True
        self.config.load()
        provider = self.config.active_provider

        logger.info(
            "Provider %s, model %s, base URL %s",
            self.config.provider,
            self.config.model,
            provider.base_url if provider else None,
        )

        if provider is None:
            msg = f"Unsupported LLM provider: {self.config.provider}"
            raise ValueError(msg)
        if not provider.api_key:
            msg = f"{provider.name} API key is not set"
            raise ValueError(msg)
        if not provider.base_url:
            msg = f"{provider.name} base URL is not set"
            raise ValueError(msg)

        self.openai_client = AsyncOpenAI(
            api_key=provider.api_key,
            base_url=provider.base_url,
        )
        await self._discover_mcp_tools()

    async def _discover_mcp_tools(self):
        available_tools = []
        available_resources = []
        try:
            for mcp in self._mcps:
                async with Client(mcp) as client:
                    tools_result = await client.list_tools()
                    available_tools.extend(tools_result)
                    for tool in tools_result:
                        self._tool_name_2_mcp[tool.name] = mcp
                    resources_result = await client.list_resources()
                    for resource in resources_result:
                        available_resources.append(resource)
                        self._resource_uri_2_mcp[str(resource.uri)] = mcp
        except Exception:
            logger.exception("MCP tool discovery failed")
            available_tools = []

        logger.info(
            "%d tools and %d resources discovered",
            len(available_tools),
            len(available_resources),
        )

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
            for tool in available_tools
        ]
        self._available_resources = [
            {
                "uri": str(resource.uri),
                "name": resource.name,
                "description": resource.description,
            }
            for resource in available_resources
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

    def log_response(self, response, elapsed: float = 0.0):
        """Record usage and report progress for a chat.completions response."""
        self.usage.record_response(response, elapsed)

        if not response.choices:
            return
        choice = response.choices[0]
        msg = choice.message
        if choice.finish_reason == "length":
            self._progress(ProgressType.INCOMPLETE, "Max tokens reached")
            return
        if choice.finish_reason == "content_filter":
            self._progress(ProgressType.LLM_REFUSAL, "Content filtered")
            return
        if msg.refusal:
            self._progress(ProgressType.LLM_REFUSAL, msg.refusal)
            return
        if msg.tool_calls:
            for tc in msg.tool_calls:
                self._progress(
                    ProgressType.MCP_SELECTION, f"Calling: {tc.function.name}"
                )
        elif msg.content:
            self._progress(ProgressType.LLM_RESPONSE, msg.content)
        else:
            logger.info(
                "Reply with no content or tool calls (finish_reason=%s)",
                choice.finish_reason,
            )

    async def _create_with_retry(self, attempts: int = 3):
        """One chat completion. Ollama answers a malformed tool call with a 500 "error parsing
        tool call": retry at a slightly higher temperature, since temperature 0 repeats it, and
        as a last resort ask for a text answer from the results so far, with no tools."""
        from openai import InternalServerError

        for attempt in range(attempts):
            try:
                return await self.openai_client.chat.completions.create(
                    model=self.config.model,
                    messages=self._messages,
                    tools=self.tools or None,
                    temperature=0.0 if attempt == 0 else 0.3,
                )
            except InternalServerError as e:
                if "error parsing tool call" not in str(e):
                    raise
                self._progress(ProgressType.LLM, "Retrying after a malformed tool call")
        note = {
            "role": "system",
            "content": "Your last tool call could not be parsed. Answer the user "
            "now in plain text from the tool results so far.",
        }
        return await self.openai_client.chat.completions.create(
            model=self.config.model, messages=[*self._messages, note], temperature=0.0
        )

    async def process_prompt(self, user_message):
        """Process a prompt using chat.completions — works with Ollama, LM Studio, OpenAI."""
        try:
            self._progress(ProgressType.USER, "User prompt received")

            if self.openai_client is None:
                msg = "LLM client not initialized"
                raise ValueError(msg)

            self._progress(ProgressType.LLM, "LLM processing prompt")

            # Build or extend message history for conversation continuity
            if not self._messages:
                self._messages.append(
                    {"role": "system", "content": self.system_message()}
                )
            self._messages.append({"role": "user", "content": user_message})
            if self.history_full_turns is not None:
                compact_tool_results(
                    self._messages,
                    self.history_full_turns,
                    self.history_tool_result_chars,
                )

            iteration = 0
            while iteration < self._max_iteractions:
                iteration += 1

                t0 = time.perf_counter()
                response = await self._create_with_retry()
                elapsed = time.perf_counter() - t0

                self.log_response(response, elapsed)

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
                self._messages.append(assistant_msg)

                # No tool calls → done
                if not msg.tool_calls:
                    self._progress(ProgressType.COMPLETE, "Done")
                    return

                # Execute all tool calls and collect results
                for tc in msg.tool_calls:
                    tool_name = tc.function.name
                    arguments = json.loads(tc.function.arguments)
                    mcp_result = await self.call_mcp_tool(tool_name, arguments)
                    self.usage.record_tool_call()

                    if isinstance(mcp_result, str):
                        content = json.dumps({"error": mcp_result})
                        self._progress(ProgressType.MCP_ERROR, mcp_result)
                    else:
                        content = json.dumps(mcp_result.structured_content)
                        if mcp_result.is_error:
                            self._progress(ProgressType.MCP_ERROR, str(mcp_result))
                        else:
                            for m in mcp_result.content:
                                self._progress(ProgressType.MCP, m.text)

                    self._messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "content": content,
                        }
                    )

            self._progress(
                ProgressType.MAX_ITERATION,
                f"We reached the limit of iterations ({self._max_iteractions}).",
            )

        except Exception as e:
            logger.exception("Prompt failed")
            self._progress(ProgressType.ERROR, str(e))
