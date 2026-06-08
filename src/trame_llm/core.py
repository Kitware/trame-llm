import json
import os
from dataclasses import dataclass, field
from enum import Enum

from dotenv import load_dotenv
from fastmcp import Client, FastMCP
from openai import AsyncOpenAI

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
    def __init__(self, max_iteractions=5):
        """Initialize the LLM client with MCP integration"""
        self.openai_client = None
        self._available_tools = []
        self._mcps = []
        self._tool_name_2_mcp = {}
        self.config = LLMConfig()
        self._progress_handler = None
        self.is_initialized = False
        self._max_iteractions = max_iteractions

    @property
    def max_iteractions(self):
        return self._max_iteractions

    @max_iteractions.setter
    def max_iteractions(self, value):
        self._max_iteractions = value

    def register_mcp(self, controller):
        config = controller.mcp
        resources = config.pop("resources", {})
        mcp = FastMCP(**config)
        if resources:
            for k, v in resources.items():
                mcp.resource(k)(v)
        self._mcps.append(mcp)

    @property
    def tools(self):
        return self._available_tools

    def set_progress_handler(self, value):
        self._progress_handler = value

    def _progress(self, msg_type: ProgressType, msg: str):
        if self._progress_handler is not None:
            self._progress_handler(msg_type, msg)

    async def initialize(self, **_):
        """Initialize LLM client based on configuration"""
        if self.is_initialized:
            return

        self.is_initialized = True
        self.config.load()
        provider = self.config.active_provider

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
        """Discover available MCP tools using on-demand server"""
        available_tools = []
        try:
            for mcp in self._mcps:
                async with Client(mcp) as client:
                    tools_result = await client.list_tools()
                    available_tools.extend(tools_result)
                    for tool in tools_result:
                        self._tool_name_2_mcp[tool.name] = mcp

        except Exception as e:
            print(e)
            available_tools = []

        print("-" * 60)
        print(f"{len(available_tools)} tools discovered")
        print("-" * 60)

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

        # print(json.dumps(self.tools, indent=2))

    async def call_mcp_tool(self, tool_name, arguments):
        """Call an MCP tool using on-demand server"""
        try:
            mcp = self._tool_name_2_mcp.get(tool_name)
            if mcp:
                async with Client(mcp) as client:
                    return await client.call_tool(tool_name, arguments=arguments)

            return f"No MCP found for tool {tool_name}"
        except Exception as e:
            return f"Error calling tool {tool_name}: {e!s}"

    def log_response(self, response):
        choice = response.choices[0]
        finish_reason = choice.finish_reason
        message = choice.message

        if finish_reason == "length":
            self._progress(ProgressType.INCOMPLETE, "Max tokens reached")
            return

        if finish_reason == "content_filter":
            self._progress(ProgressType.LLM_REFUSAL, "Content filtered")
            return

        if message.content:
            self._progress(ProgressType.LLM_RESPONSE, message.content)

        for tc in message.tool_calls or []:
            self._progress(ProgressType.MCP_SELECTION, f"Calling: {tc.function.name}")

    async def process_prompt(self, user_message):
        """Process a command and return structured results for Trame integration"""
        try:
            # Step 1: User prompt received
            self._progress(ProgressType.USER, "User prompt received")

            # Step 2: Check if client is initialized
            if self.openai_client is None:
                msg = "LLM client not initialized"
                raise ValueError(msg)

            # Step 3: LLM processing prompt
            self._progress(ProgressType.LLM, "LLM processing prompt")

            tools = self.tools or None
            messages = [
                {
                    "role": "system",
                    "content": "You are a helpful assistant with several tools to help perform the query.",
                },
                {"role": "user", "content": user_message},
            ]
            response = await self.openai_client.chat.completions.create(
                model=self.config.model,
                messages=messages,
                tools=tools,
            )

            iteration = 0
            while iteration < self._max_iteractions:
                iteration += 1

                self.log_response(response)

                tool_calls = response.choices[0].message.tool_calls

                # If no tool calls, we are done
                if not tool_calls:
                    return

                # Append assistant turn then all tool results
                messages.append(response.choices[0].message)
                for tc in tool_calls:
                    tool_name = tc.function.name
                    arguments = json.loads(tc.function.arguments)
                    mcp_result = await self.call_mcp_tool(tool_name, arguments)
                    output = json.dumps(mcp_result.structured_content)
                    if mcp_result.is_error:
                        self._progress(ProgressType.MCP_ERROR, str(mcp_result))
                    else:
                        for msg in mcp_result.content:
                            self._progress(ProgressType.MCP, msg.text)

                    messages.append(
                        {"role": "tool", "tool_call_id": tc.id, "content": output}
                    )

                # Keep iterating
                response = await self.openai_client.chat.completions.create(
                    model=self.config.model,
                    messages=messages,
                    tools=tools,
                )

            # We reach the max iterations
            self._progress(
                ProgressType.MAX_ITERATION,
                f"We reached the limit of iterations ({self._max_iteractions}).",
            )
            self.log_response(response)

        except Exception as e:
            self._progress(ProgressType.ERROR, str(e))
