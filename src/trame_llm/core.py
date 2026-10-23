import json
import os
import time
from dataclasses import dataclass, field
from enum import Enum

from dotenv import load_dotenv
from fastmcp import Client, FastMCP
from openai import AsyncOpenAI

from .history import compact_tool_results
from .usage import UsageTracker

DEFAULT_STYLE = {
    "icon": "mdi-dots-horizontal",
    "color": "green-lighten-3",
    "class": "mb-1",
}

MSG_STYLES = {
    "request": {"color": "blue-lighten-3", "class": "mb-1 mr-2", "border": "start", "can_replay": True},
    "user": {"icon": "mdi-account", "color": "blue-lighten-3", "class": "mb-1 ml-2", "border": "end"},
    "llm": {"icon": "mdi-brain", "color": "purple-lighten-3", "class": "mb-1 ml-2", "border": "end"},
    "llm-response": {"icon": "mdi-brain", "color": "purple-lighten-3", "class": "mb-1 ml-2", "border": "end"},
    "mcp-selection": {"icon": "mdi-source-branch", "color": "blue-lighten-4", "class": "mb-1 ml-2", "border": "end"},
    "mcp": {"icon": "mdi-cog", "color": "blue-lighten-5", "class": "mb-1 ml-2", "border": "end"},
    "mcp-error": {"icon": "mdi-cog", "color": "red-lighten-3", "class": "mb-1 ml-2", "border": "end"},
    "tool": {"icon": "mdi-hammer", "color": "yellow-lighten-3", "class": "mb-1 ml-2", "border": "end"},
    "result": {"icon": "mdi-check", "color": "green-lighten-3", "class": "mb-1 ml-2", "border": "end"},
    "complete": {"icon": "mdi-flag-checkered", "color": "teal-lighten-3", "class": "mb-1 ml-2", "border": "end"},
    "incomplete": {"icon": "mdi-chat-processing-outline", "color": "orange-lighten-3", "class": "mb-1 ml-2", "border": "end"},
    "error": {"icon": "mdi-alert", "color": "red-lighten-3", "class": "mb-1 ml-2", "border": "end"},
    "refusal": {"icon": "mdi-account-remove", "color": "red-lighten-3", "class": "mb-1 ml-2", "border": "end"},
    "max-iteration": {"icon": "mdi-refresh-auto", "color": "red-lighten-3", "class": "mb-1 ml-2", "border": "end"},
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


@dataclass
class LLMConfig:
    provider: str | None = None
    model: str | None = None
    providers: dict[str, ProviderConfig] = field(default_factory=dict)

    def load(self):
        load_dotenv()
        self.provider = os.getenv("LLM_PROVIDER", "openai")
        self.model = os.getenv("LLM_MODEL", "gpt-4")
        self.providers["openai"] = ProviderConfig(
            name="OpenAI",
            api_key=os.getenv("OPENAI_API_KEY", ""),
            base_url=os.getenv("OPENAI_BASEURL", "https://api.openai.com/v1"),
        )
        self.providers["llama"] = ProviderConfig(
            name="Llama",
            api_key=os.getenv("LLAMA_API_KEY", ""),
            base_url=os.getenv("LLAMA_BASEURL", "http://localhost:8000/v1"),
        )

    @property
    def active_provider(self):
        return self.providers.get(self.provider)


class LLMClient:
    """LLM client using chat.completions — compatible with Ollama, LM Studio, and OpenAI."""

    DEFAULT_SYSTEM_PROMPT = "You are a helpful assistant with several tools to help perform the query."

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
        self._messages = []   # conversation history for chat.completions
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
                        if hasattr(content, 'text'):
                            return content.text
                        elif hasattr(content, 'blob'):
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

        print(f"[LLM INIT] Provider: {self.config.provider}")
        print(f"[LLM INIT] Model: {self.config.model}")
        print(f"[LLM INIT] Base URL: {provider.base_url if provider else 'None'}")
        print(f"[LLM INIT] API Key set: {bool(provider.api_key) if provider else 'None'}")

        if provider is None:
            raise ValueError(f"Unsupported LLM provider: {self.config.provider}")
        if not provider.api_key:
            raise ValueError(f"{provider.name} API key is not set")
        if not provider.base_url:
            raise ValueError(f"{provider.name} base URL is not set")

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
        except Exception as e:
            print(e)
            available_tools = []

        print("-" * 60)
        print(f"{len(available_tools)} tools discovered")
        print(f"{len(available_resources)} resources discovered")
        print("-" * 60)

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

        msg = response.choices[0].message if response.choices else None
        if msg is None:
            return
        if msg.refusal:
            self._progress(ProgressType.LLM_REFUSAL, msg.refusal)
            return
        if msg.tool_calls:
            for tc in msg.tool_calls:
                self._progress(ProgressType.MCP_SELECTION, f"Calling: {tc.function.name}")
        elif msg.content:
            self._progress(ProgressType.LLM_RESPONSE, msg.content)
        else:
            print(f"[LLM] finish_reason={response.choices[0].finish_reason}, no content or tool_calls")

    async def process_prompt(self, user_message):
        """Process a prompt using chat.completions — works with Ollama, LM Studio, OpenAI."""
        try:
            self._progress(ProgressType.USER, "User prompt received")

            if self.openai_client is None:
                raise ValueError("LLM client not initialized")

            self._progress(ProgressType.LLM, "LLM processing prompt")

            # Build or extend message history for conversation continuity
            if not self._messages:
                self._messages.append({"role": "system", "content": self.system_message()})
            self._messages.append({"role": "user", "content": user_message})
            if self.history_full_turns is not None:
                compact_tool_results(self._messages, self.history_full_turns,
                                     self.history_tool_result_chars)

            iteration = 0
            while iteration < self._max_iteractions:
                iteration += 1

                t0 = time.perf_counter()
                response = await self.openai_client.chat.completions.create(
                    model=self.config.model,
                    messages=self._messages,
                    tools=self.tools or None,
                    temperature=0.0,
                )
                elapsed = time.perf_counter() - t0

                self.log_response(response, elapsed)

                msg = response.choices[0].message

                # Ollama embeds tool calls in content in various formats.
                # Collect ALL matches across all patterns.
                if not msg.tool_calls and msg.content:
                    import re as _re, uuid
                    from openai.types.chat.chat_completion_message_tool_call import (
                        ChatCompletionMessageToolCall, Function
                    )
                    # Strip leaked chat-template tokens (Ollama artifact)
                    content_str = _re.sub(r'<\|im_\w+\|>', '', msg.content).strip()
                    # Also fix common JSON corruption: missing opening quote on "name"
                    content_str = _re.sub(r'\{name":', '{"name":', content_str)
                    known_tools = {t["function"]["name"] for t in self.tools}
                    tool_params = {
                        t["function"]["name"]: (t["function"].get("parameters") or {}).get("properties", {})
                        for t in self.tools
                    }

                    def _declared_types(schema):
                        types = set()
                        for s in [schema, *schema.get("anyOf", []), *schema.get("oneOf", [])]:
                            t = s.get("type")
                            types.update(t if isinstance(t, list) else [t] if t else [])
                        return types - {"null"}

                    def _scalar_param_given_list(tool_name, args):
                        params = tool_params.get(tool_name, {})
                        for key, value in args.items():
                            types = _declared_types(params.get(key, {}))
                            if isinstance(value, list) and types and "array" not in types:
                                return key
                        return None

                    fake_tcs = []
                    seen_names = set()

                    def _make_tc(name, args):
                        if name in seen_names:
                            return
                        seen_names.add(name)
                        fake_tcs.append(ChatCompletionMessageToolCall(
                            id=f"call_{uuid.uuid4().hex[:8]}",
                            type="function",
                            function=Function(
                                name=name,
                                arguments=json.dumps(args),
                            )
                        ))

                    # Find all JSON-like objects including nested {}.
                    # Use a simple brace-balanced extractor instead of regex.
                    def _extract_json_objects(s):
                        results = []
                        depth = 0
                        start = -1
                        for i, ch in enumerate(s):
                            if ch == '{':
                                if depth == 0:
                                    start = i
                                depth += 1
                            elif ch == '}':
                                depth -= 1
                                if depth == 0 and start != -1:
                                    results.append(s[start:i+1])
                                    start = -1
                        return results

                    # Pattern 1: JSON objects with nested braces
                    for candidate in _extract_json_objects(content_str):
                        try:
                            parsed = json.loads(candidate)
                            if isinstance(parsed, dict) and parsed.get("name") in known_tools:
                                _make_tc(parsed["name"], parsed.get("arguments", {}))
                        except json.JSONDecodeError:
                            pass

                    # Pattern 2: "tool_name {}" or "tool_name {"key": val}"
                    if not fake_tcs:
                        for m in _re.finditer(
                            r'\b(' + '|'.join(_re.escape(t) for t in known_tools) + r')\s+(\{[^{}]*\})',
                            content_str
                        ):
                            try:
                                args = json.loads(m.group(2))
                                _make_tc(m.group(1), args)
                            except json.JSONDecodeError:
                                _make_tc(m.group(1), {})

                    # Pattern 3: bare "tool_name" on a line with no args
                    if not fake_tcs:
                        for line in content_str.splitlines():
                            name = line.strip()
                            if name in known_tools:
                                _make_tc(name, {})

                    if fake_tcs:
                        # A list passed where the schema declares a scalar becomes one call
                        # per value (x_over_chord=[0.2, 0.4] -> 2 calls). Array parameters
                        # such as contour values or rgb are passed through unchanged.
                        expanded = []
                        for tc in fake_tcs:
                            try:
                                args = json.loads(tc.function.arguments)
                            except json.JSONDecodeError:
                                expanded.append(tc)
                                continue
                            list_key = _scalar_param_given_list(tc.function.name, args)
                            if list_key:
                                for val in args[list_key]:
                                    new_args = {**args, list_key: val}
                                    expanded.append(ChatCompletionMessageToolCall(
                                        id=f"call_{uuid.uuid4().hex[:8]}",
                                        type="function",
                                        function=Function(
                                            name=tc.function.name,
                                            arguments=json.dumps(new_args),
                                        )
                                    ))
                            else:
                                expanded.append(tc)
                        fake_tcs = expanded
                        names = [tc.function.name for tc in fake_tcs]
                        print(f"[LLM] Normalized {len(fake_tcs)} content tool call(s): {names}")
                        msg.tool_calls = fake_tcs
                        msg.content = None
                print(f"[LLM DEBUG] finish_reason={response.choices[0].finish_reason}")
                print(f"[LLM DEBUG] content={repr(msg.content)}")
                print(f"[LLM DEBUG] tool_calls={msg.tool_calls}")

                # Append assistant turn to history (only include non-None fields)
                assistant_msg = {"role": "assistant"}
                if msg.content:
                    assistant_msg["content"] = msg.content
                if msg.tool_calls:
                    assistant_msg["tool_calls"] = [tc.model_dump() for tc in msg.tool_calls]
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

                    self._messages.append({
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "content": content,
                    })

            self._progress(
                ProgressType.MAX_ITERATION,
                f"We reached the limit of iterations ({self._max_iteractions}).",
            )

        except Exception as e:
            import traceback
            traceback.print_exc()
            self._progress(ProgressType.ERROR, str(e))
