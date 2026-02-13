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
    # Pricing per 1M tokens (update as needed)
    MODEL_PRICING = {
        "gpt-4o": {"input": 2.50, "output": 10.00},
        "gpt-4o-mini": {"input": 0.15, "output": 0.60},
        "gpt-4-turbo": {"input": 10.00, "output": 30.00},
        "gpt-4": {"input": 30.00, "output": 60.00},
        "gpt-3.5-turbo": {"input": 0.50, "output": 1.50},
        "gpt-5-mini": {"input": 0.15, "output": 0.60},
        "default": {"input": 1.00, "output": 3.00},
    }

    def __init__(self, max_iteractions=5):
        """Initialize the LLM client with MCP integration"""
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
        self._last_response_id = None  # For conversation continuity
        # Cost tracking
        self._input_tokens = 0
        self._output_tokens = 0
        self._tool_calls = 0
        self._llm_calls = 0

    @property
    def max_iteractions(self):
        return self._max_iteractions

    @max_iteractions.setter
    def max_iteractions(self, value):
        self._max_iteractions = value

    def clear_conversation(self):
        """Clear conversation history to start fresh."""
        self._last_response_id = None

    def get_cost(self) -> dict:
        """Get current session cost statistics."""
        model = self.config.model if self.config else "unknown"
        
        # Find pricing
        model_key = model.lower() if model else "default"
        pricing = self.MODEL_PRICING.get("default")
        for key in self.MODEL_PRICING:
            if key in model_key:
                pricing = self.MODEL_PRICING[key]
                break
        
        input_cost = (self._input_tokens / 1_000_000) * pricing["input"]
        output_cost = (self._output_tokens / 1_000_000) * pricing["output"]
        total_cost = input_cost + output_cost
        
        return {
            "model": model,
            "llm_calls": self._llm_calls,
            "tool_calls": self._tool_calls,
            "input_tokens": self._input_tokens,
            "output_tokens": self._output_tokens,
            "total_tokens": self._input_tokens + self._output_tokens,
            "cost_usd": round(total_cost, 6),
        }

    def reset_cost(self):
        """Reset cost tracking counters."""
        self._input_tokens = 0
        self._output_tokens = 0
        self._tool_calls = 0
        self._llm_calls = 0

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

    @property
    def resources(self):
        return self._available_resources

    def set_progress_handler(self, value):
        self._progress_handler = value

    def _progress(self, msg_type: ProgressType, msg: str):
        if self._progress_handler is not None:
            self._progress_handler(msg_type, msg)

    async def read_resource(self, uri: str) -> str:
        """Read a resource by URI."""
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
    
    async def _read_all_resources(self) -> str:
        """Read all available resources and format as context string."""
        lines = []
        for resource in self._available_resources:
            uri = resource["uri"]
            name = resource.get("name", uri)
            try:
                content = await self.read_resource(uri)
                lines.append(f"[{name}]\n{content}")
            except Exception as e:
                lines.append(f"[{name}]\nError: {e}")
        return "\n\n".join(lines)
    
    async def _read_small_resources(self, max_per_resource: int = 2000, max_total: int = 10000) -> str:
        """Read resources that fit within size limits."""
        lines = []
        total_size = 0
        
        for resource in self._available_resources:
            uri = resource["uri"]
            name = resource.get("name", uri)
            try:
                content = await self.read_resource(uri)
                if len(content) <= max_per_resource and total_size + len(content) <= max_total:
                    lines.append(f"[{name}]\n{content}")
                    total_size += len(content)
            except Exception:
                pass  # Skip resources that fail to read
        
        return "\n\n".join(lines)

    async def initialize(self, **_):
        """Initialize LLM client based on configuration"""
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
        """Discover available MCP tools and resources using on-demand server"""
        available_tools = []
        available_resources = []
        try:
            for mcp in self._mcps:
                async with Client(mcp) as client:
                    # Discover tools
                    tools_result = await client.list_tools()
                    available_tools.extend(tools_result)
                    for tool in tools_result:
                        self._tool_name_2_mcp[tool.name] = mcp
                    
                    # Discover resources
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

        self._available_tools = [
            {
                "type": "function",
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.inputSchema,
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
        """Call an MCP tool using on-demand server"""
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

    def log_response(self, response):
        error = response.error
        incomplete = response.incomplete_details
        # completed, failed, in_progress, cancelled, queued, incomplete
        status = response.status
        
        # Track usage/cost
        if hasattr(response, 'usage') and response.usage:
            usage = response.usage
            input_tokens = getattr(usage, 'input_tokens', 0) or getattr(usage, 'prompt_tokens', 0) or 0
            output_tokens = getattr(usage, 'output_tokens', 0) or getattr(usage, 'completion_tokens', 0) or 0
            self._input_tokens += input_tokens
            self._output_tokens += output_tokens
            self._llm_calls += 1
            
            # Calculate running cost (gpt-5-mini: $0.25/$2 per 1M tokens)
            cost = (self._input_tokens * 0.25 + self._output_tokens * 2.0) / 1_000_000
            print(f"[COST] +{input_tokens} in, +{output_tokens} out → total: {self._input_tokens:,}/{self._output_tokens:,} tokens (${cost:.4f})")
        else:
            print(f"[COST] No usage data in response (status={status})")

        if error:
            self._progress(
                ProgressType.ERROR, f"[{status}::{error.code}]: {error.message}"
            )
            return

        if incomplete:
            self._progress(ProgressType.INCOMPLETE, f"[{status}]: {incomplete.reason}")
            return

        for resp_msg in response.output:
            msg_type = resp_msg.type

            if msg_type == "function_call":
                self._progress(ProgressType.MCP_SELECTION, f"Calling: {resp_msg.name}")
            elif msg_type == "message":
                for content in resp_msg.content:
                    self._progress(ProgressType.LLM_RESPONSE, content.text)
            else:
                print("~" * 60)
                print(f"{msg_type=}")
                print("~" * 60)
                print(resp_msg)
                print("~" * 60)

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

            # Instructions only - resources are lazy-loaded via MCP protocol
            instructions = "You are a helpful assistant with several tools to help perform the query."

            # Call LLM API (OpenAI-compatible) - use last response ID for continuity
            response = await self.openai_client.responses.create(
                input=user_message,
                model=self.config.model,
                previous_response_id=self._last_response_id,
                instructions=instructions,
                tools=self.tools,
            )

            iteration = 0
            while iteration < self._max_iteractions:
                iteration += 1

                self.log_response(response)

                function_calls = [
                    item
                    for item in response.output
                    if hasattr(item, "type") and item.type == "function_call"
                ]

                # If no function calls, we are done
                if not function_calls:
                    self._last_response_id = response.id  # Save for next prompt
                    return

                # Process ALL function calls from this iteration
                function_outputs = []
                for fc_item in function_calls:
                    tool_name = fc_item.name
                    arguments = json.loads(fc_item.arguments)
                    mcp_result = await self.call_mcp_tool(tool_name, arguments)
                    self._tool_calls += 1  # Track tool call
                    
                    # Handle string error returns from call_mcp_tool
                    if isinstance(mcp_result, str):
                        output = json.dumps({"error": mcp_result})
                        self._progress(ProgressType.MCP_ERROR, mcp_result)
                    else:
                        output = json.dumps(mcp_result.structured_content)
                        if mcp_result.is_error:
                            self._progress(ProgressType.MCP_ERROR, str(mcp_result))
                        else:
                            for msg in mcp_result.content:
                                self._progress(ProgressType.MCP, msg.text)

                    # Collect the function call output
                    function_outputs.append(
                        {
                            "type": "function_call_output",
                            "call_id": fc_item.call_id,
                            "output": output,
                        }
                    )

                # Keep iterating
                previous_response_id = response.id
                response = await self.openai_client.responses.create(
                    previous_response_id=previous_response_id,
                    input=function_outputs,
                    model=self.config.model,
                    tools=self.tools,
                )

            # We reach the max iterations
            self._last_response_id = response.id  # Save for next prompt
            self._progress(
                ProgressType.MAX_ITERATION,
                f"We reached the limit of iterations ({self._max_iteractions}).",
            )
            self.log_response(response)

        except Exception as e:
            self._progress(ProgressType.ERROR, str(e))
