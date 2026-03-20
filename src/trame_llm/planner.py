"""
Planner-based LLM client for deterministic execution.

Instead of an iterative tool loop, this client:
1. Detects direct commands (bypass LLM entirely)
2. Plans: LLM generates a command list (single call)
3. Executes: Run commands deterministically (no LLM)
4. Interprets: LLM explains results (single call)

This reduces LLM calls from N (per tool) to 2 (plan + interpret),
and enables instant execution for known commands like pause/resume.
"""

import json
import re
from dataclasses import dataclass, field
from typing import Callable, Any

from .core import LLMConfig, ProgressType, ProviderConfig


@dataclass
class DirectCommand:
    """A command that bypasses LLM for instant execution."""
    triggers: list[str]  # e.g., ["pause", "stop", "pause simulation"]
    tool_name: str
    args: dict = field(default_factory=dict)
    response_template: str = "Done: {status}"


@dataclass 
class PlanStep:
    """A single step in an execution plan."""
    tool_name: str
    arguments: dict
    
    def to_dict(self) -> dict:
        return {"tool": self.tool_name, "args": self.arguments}
    
    @classmethod
    def from_dict(cls, d: dict) -> "PlanStep":
        return cls(tool_name=d["tool"], arguments=d.get("args", {}))


@dataclass
class ExecutionResult:
    """Result of executing a plan step."""
    step: PlanStep
    success: bool
    result: dict
    error: str | None = None


class PlannerClient:
    """
    LLM client that separates planning from execution.
    
    Usage:
        planner = PlannerClient(max_iterations=1)  # Usually 1 is enough
        planner.register_mcp(workflow_mcp)
        await planner.initialize()
        
        # Register instant commands
        planner.register_direct_command(
            ["pause", "stop"], 
            "pause_simulation"
        )
        
        # Process user request
        response = await planner.process("show vortices colored by pressure")
    """
    
    def __init__(
        self,
        max_iterations: int = 1,
        summarizer: Callable[[list[dict]], dict] | None = None,
        history_length: int = 5,
    ):
        self.config = LLMConfig()
        self.openai_client = None
        self.is_initialized = False
        
        self._max_iterations = max_iterations
        self._summarizer = summarizer or self._default_summarizer
        self._history_length = history_length
        
        # MCP integration
        self._mcps = []
        self._available_tools = []
        self._tool_name_2_mcp = {}
        
        # Direct commands (bypass LLM)
        self._direct_commands: dict[str, DirectCommand] = {}
        
        # Progress callback
        self._progress_handler = None
        
        # Step completion callback (for rendering after each tool)
        self._on_step_complete = None
        
        # Token tracking
        self._input_tokens = 0
        self._output_tokens = 0
        self._llm_calls = 0
        self._tool_calls = 0
        
        # Conversation history
        self._history: list[dict] = []  # [{user, actions, created, response}]
        self._last_response_id = None  # For OpenAI Responses API continuity
    
    def set_progress_handler(self, handler: Callable[[ProgressType, str], None]):
        """Set callback for progress updates."""
        self._progress_handler = handler
    
    def set_on_step_complete(self, handler: Callable[[], None]):
        """Set callback to invoke after each tool execution (e.g., for rendering)."""
        self._on_step_complete = handler
    
    def _progress(self, msg_type: ProgressType, msg: str):
        """Report progress to handler and console."""
        print(f"[{msg_type.value}] {msg[:200]}")  # Always print to console
        if self._progress_handler:
            self._progress_handler(msg_type, msg)
    
    # =========================================================================
    # Conversation History
    # =========================================================================
    
    def _add_to_history(self, user_message: str, actions: list[str], created: list[str], response: str):
        """Add an exchange to history."""
        self._history.append({
            "user": user_message,
            "actions": actions,
            "created": created,
            "response": response[:200]  # Truncate long responses
        })
        # Keep only recent history
        if len(self._history) > self._history_length:
            self._history = self._history[-self._history_length:]
    
    def _format_history(self) -> str:
        """Format history for inclusion in prompt."""
        if not self._history:
            return "No previous actions in this session."
        
        lines = []
        for i, h in enumerate(self._history, 1):
            actions_str = ", ".join(h["actions"]) if h["actions"] else "direct command"
            created_str = f" → created {h['created']}" if h["created"] else ""
            lines.append(f"{i}. User: \"{h['user']}\" → {actions_str}{created_str}")
        
        return "\n".join(lines)
    
    def get_history(self) -> list[dict]:
        """Get conversation history (can be exposed as MCP tool)."""
        return self._history.copy()
    
    def clear_history(self):
        """Clear conversation history."""
        self._history = []
        self._last_response_id = None
    
    # =========================================================================
    # Direct Commands (Instant, No LLM)
    # =========================================================================
    
    def register_direct_command(
        self,
        triggers: list[str],
        tool_name: str,
        args: dict | None = None,
        response_template: str = "Done: {status}"
    ):
        """
        Register a command for instant execution without LLM.
        
        Args:
            triggers: List of phrases that trigger this command
            tool_name: MCP tool to call
            args: Fixed arguments (optional)
            response_template: Response format string
        """
        cmd = DirectCommand(
            triggers=[t.lower().strip() for t in triggers],
            tool_name=tool_name,
            args=args or {},
            response_template=response_template
        )
        for trigger in cmd.triggers:
            self._direct_commands[trigger] = cmd
    
    def _match_direct_command(self, message: str) -> DirectCommand | None:
        """Check if message matches a direct command."""
        normalized = message.lower().strip()
        
        # Exact match
        if normalized in self._direct_commands:
            return self._direct_commands[normalized]
        
        # Check if message starts with trigger
        for trigger, cmd in self._direct_commands.items():
            if normalized == trigger or normalized.startswith(trigger + " "):
                return cmd
        
        return None
    
    async def _execute_direct(self, cmd: DirectCommand, message: str) -> str:
        """Execute a direct command and return response."""
        self._progress(ProgressType.TOOL, f"Direct: {cmd.tool_name}")
        
        result = await self.call_mcp_tool(cmd.tool_name, cmd.args)
        self._tool_calls += 1
        
        if isinstance(result, str):
            # Error
            self._progress(ProgressType.MCP_ERROR, result)
            return f"Error: {result}"
        
        # Format response
        result_dict = result.structured_content if hasattr(result, 'structured_content') else result
        
        try:
            response = cmd.response_template.format(**result_dict)
        except KeyError:
            response = f"Done: {result_dict}"
        
        self._progress(ProgressType.COMPLETE, response)
        return response
    
    # =========================================================================
    # MCP Integration (reused from core.py)
    # =========================================================================
    
    def register_mcp(self, controller):
        """Register an MCP controller (same interface as LLMClient)."""
        from fastmcp import FastMCP
        
        config = controller.mcp if hasattr(controller, 'mcp') else controller.get_mcp()
        config = dict(config)  # Copy to avoid mutation
        resources = config.pop("resources", {})
        
        mcp = FastMCP(**config)
        if resources:
            for k, v in resources.items():
                mcp.resource(k)(v)
        
        self._mcps.append(mcp)
    
    async def initialize(self, **kwargs):
        """Initialize LLM client and discover MCP tools."""
        if self.is_initialized:
            return
        
        self.is_initialized = True
        self.config.load()
        
        provider = self.config.active_provider
        if provider is None or not provider.api_key:
            raise ValueError(f"LLM provider not configured: {self.config.provider}")
        
        from openai import AsyncOpenAI
        self.openai_client = AsyncOpenAI(
            api_key=provider.api_key,
            base_url=provider.base_url
        )
        
        # Discover tools from MCPs
        await self._discover_tools()
        
        print(f"[Planner] Initialized with {len(self._available_tools)} tools")
        print(f"[Planner] Direct commands: {list(self._direct_commands.keys())}")
    
    async def _discover_tools(self):
        """Discover available tools from registered MCPs."""
        from fastmcp import Client
        
        available_tools = []
        
        for mcp in self._mcps:
            try:
                async with Client(mcp) as client:
                    tools_result = await client.list_tools()
                    for tool in tools_result:
                        available_tools.append(tool)
                        self._tool_name_2_mcp[tool.name] = mcp
            except Exception as e:
                print(f"[Planner] Error discovering tools: {e}")
        
        self._available_tools = [
            {
                "type": "function",
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.inputSchema,
            }
            for tool in available_tools
        ]
    
    async def call_mcp_tool(self, tool_name: str, arguments: dict) -> Any:
        """Call an MCP tool."""
        from fastmcp import Client
        
        mcp = self._tool_name_2_mcp.get(tool_name)
        if not mcp:
            return f"Unknown tool: {tool_name}"
        
        try:
            async with Client(mcp) as client:
                return await client.call_tool(tool_name, arguments=arguments)
        except Exception as e:
            return f"Error calling {tool_name}: {e}"
    
    # =========================================================================
    # Planning
    # =========================================================================
    
    async def _get_data_context(self) -> str:
        """Get current data context for informed planning."""
        context_parts = []
        
        # Try to get list_data info
        if "list_data" in self._tool_name_2_mcp:
            try:
                result = await self.call_mcp_tool("list_data", {})
                if hasattr(result, 'structured_content'):
                    data = result.structured_content
                    if data.get("readers"):
                        context_parts.append(f"Data sources: {data['readers']}")
                    if data.get("filters"):
                        context_parts.append(f"Existing filters (already created): {data['filters']}")
                        context_parts.append("NOTE: Do not recreate filters that already exist. Modify them if needed.")
            except:
                pass
        
        # Try to get available fields
        if "get_fields" in self._tool_name_2_mcp:
            try:
                result = await self.call_mcp_tool("get_fields", {})
                if hasattr(result, 'structured_content'):
                    data = result.structured_content
                    if data.get("point_data"):
                        fields = list(data["point_data"].keys())[:10]
                        context_parts.append(f"Available fields: {fields}")
            except:
                pass
        
        if context_parts:
            return "\n".join(context_parts)
        return "No data loaded or fields not available."
    
    def _build_planner_prompt(self, data_context: str = "", include_history: bool = False) -> str:
        """Build the system prompt for planning."""
        tool_list = []
        for tool in self._available_tools:
            params = tool.get("parameters", {}).get("properties", {})
            required = tool.get("parameters", {}).get("required", [])
            # Only show required params; omit optional ones to save tokens
            param_str = ", ".join(k for k in params if k in required) or ", ".join(params.keys())
            desc = tool.get("description", "")
            # First sentence only
            desc = desc.split(".")[0][:80]
            tool_list.append(f"- {tool['name']}({param_str}): {desc}")
        
        data_section = ""
        if data_context:
            data_section = f"""
Current data state:
{data_context}

"""
        
        # Only include history when live data context is unavailable.
        # When data context is present it carries authoritative pipeline state,
        # making history redundant and wasteful.
        history_section = ""
        if include_history and self._history:
            history_section = f"""
Conversation history (what user asked and what was done):
{self._format_history()}

IMPORTANT: Do not recreate visualizations that already exist. If user asks to modify something, use update tools on existing filters.

"""
        
        return f"""You are a CFD analysis planner. Given a user request, output a JSON execution plan.

{history_section}{data_section}Available tools:
{chr(10).join(tool_list)}

Output format (JSON only, no explanation):
{{
  "steps": [
    {{"tool": "tool_name", "args": {{"param": "value"}}}},
    ...
  ]
}}

Rules:
- Output ONLY valid JSON, no markdown, no explanation
- Include all steps needed to fulfill the request
- Use correct parameter names from the tool list
- Only use visualization tools if the required fields exist in the data
- If the data doesn't have velocity/vorticity fields, don't plan vortex visualizations
- Do NOT recreate filters that already exist - modify them instead
- If request cannot be fulfilled with available data, output {{"steps": [], "error": "reason"}}
- If request is unclear, output {{"steps": [], "clarification": "question"}}
"""
    
    async def plan(self, user_message: str) -> list[PlanStep]:
        """
        Generate execution plan from user message.
        
        Returns list of PlanStep objects.
        """
        self._progress(ProgressType.LLM, "Planning...")
        
        # Get live data context (filters, fields already in pipeline).
        # When available this is authoritative — no need to resend history.
        data_context = await self._get_data_context()
        has_data_context = bool(data_context and data_context != "No data loaded or fields not available.")
        
        system_prompt = self._build_planner_prompt(
            data_context,
            include_history=not has_data_context,
        )
        
        response = await self.openai_client.chat.completions.create(
            model=self.config.model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message},
            ],
        )
        
        self._llm_calls += 1
        if response.usage:
            self._input_tokens += response.usage.prompt_tokens
            self._output_tokens += response.usage.completion_tokens
        
        content = response.choices[0].message.content.strip()
        
        # Handle markdown code blocks
        if content.startswith("```"):
            content = re.sub(r"```(?:json)?\n?", "", content)
            content = content.strip()
        
        try:
            plan_data = json.loads(content)
        except json.JSONDecodeError as e:
            self._progress(ProgressType.ERROR, f"Invalid plan JSON: {e}")
            return []
        
        # Check for clarification or error
        if "clarification" in plan_data:
            self._progress(ProgressType.LLM_RESPONSE, plan_data["clarification"])
            return []
        
        if "error" in plan_data:
            self._progress(ProgressType.ERROR, plan_data["error"])
            return []
        
        steps = [PlanStep.from_dict(s) for s in plan_data.get("steps", [])]
        
        self._progress(ProgressType.MCP_SELECTION, f"Plan: {len(steps)} steps")
        for step in steps:
            self._progress(ProgressType.TOOL, f"  → {step.tool_name}({step.arguments})")
        
        return steps
    
    # =========================================================================
    # Execution
    # =========================================================================
    
    async def execute(self, steps: list[PlanStep]) -> list[ExecutionResult]:
        """
        Execute plan steps sequentially (no LLM involved).
        """
        results = []
        
        for step in steps:
            self._progress(ProgressType.MCP, f"Executing: {step.tool_name}")
            
            result = await self.call_mcp_tool(step.tool_name, step.arguments)
            self._tool_calls += 1
            
            if isinstance(result, str):
                # Error
                exec_result = ExecutionResult(
                    step=step,
                    success=False,
                    result={},
                    error=result
                )
                self._progress(ProgressType.MCP_ERROR, result)
            else:
                result_dict = result.structured_content if hasattr(result, 'structured_content') else result
                exec_result = ExecutionResult(
                    step=step,
                    success=True,
                    result=result_dict
                )
                # Show brief result
                if isinstance(result_dict, dict):
                    brief = {k: v for k, v in result_dict.items() 
                             if k in ["status", "proxy_name", "name", "type", "tip", "error"] or isinstance(v, (int, float))}
                    self._progress(ProgressType.RESULT, json.dumps(brief))
            
            results.append(exec_result)
            
            # Notify step complete (for rendering/UI updates)
            if self._on_step_complete:
                try:
                    self._on_step_complete()
                except Exception:
                    pass  # Don't let render errors break execution
        
        return results
    
    # =========================================================================
    # Summarization
    # =========================================================================
    
    def _default_summarizer(self, results: list[dict]) -> dict:
        """Default result summarizer."""
        summary = {
            "completed": 0,
            "failed": 0,
            "visualizations": [],
            "metrics": {},
            "errors": []
        }
        
        for r in results:
            if isinstance(r, ExecutionResult):
                if r.success:
                    summary["completed"] += 1
                    if "proxy_name" in r.result:
                        summary["visualizations"].append(r.result["proxy_name"])
                    # Extract numeric metrics
                    for k, v in r.result.items():
                        if isinstance(v, (int, float)):
                            summary["metrics"][k] = v
                else:
                    summary["failed"] += 1
                    summary["errors"].append(r.error)
        
        return summary
    
    # =========================================================================
    # Interpretation
    # =========================================================================
    
    def _build_interpreter_prompt(self) -> str:
        """Build the system prompt for interpretation."""
        return """You are a CFD expert interpreting analysis results.

Given the user's original request and the execution results, provide:
1. Direct answer to their question
2. Physical interpretation of what the results show
3. Any relevant engineering insights

Be concise. Focus on insight, not recounting what was done.
Do not list the steps that were executed.
"""
    
    async def interpret(
        self, 
        user_message: str, 
        results: list[ExecutionResult],
        summary: dict | None = None
    ) -> str:
        """
        Generate natural language interpretation of results.
        """
        self._progress(ProgressType.LLM, "Interpreting results...")
        
        if summary is None:
            summary = self._summarizer(results)
        
        # Build context for interpreter
        context = f"""User request: {user_message}

Execution summary:
{json.dumps(summary, indent=2)}

Raw results:
"""
        for r in results:
            if r.success:
                context += f"\n{r.step.tool_name}: {json.dumps(r.result)}"
            else:
                context += f"\n{r.step.tool_name}: ERROR - {r.error}"
        
        # Use chat.completions - no history chaining needed for interpreter
        response = await self.openai_client.chat.completions.create(
            model=self.config.model,
            messages=[
                {"role": "system", "content": self._build_interpreter_prompt()},
                {"role": "user", "content": context}
            ],
        )
        
        self._llm_calls += 1
        if response.usage:
            self._input_tokens += response.usage.prompt_tokens
            self._output_tokens += response.usage.completion_tokens
        
        interpretation = response.choices[0].message.content.strip()
        
        self._progress(ProgressType.LLM_RESPONSE, interpretation)
        
        return interpretation
    
    # =========================================================================
    # Main Entry Point
    # =========================================================================
    
    async def process(self, user_message: str) -> str:
        """
        Process user message with plan-execute-interpret flow.
        
        1. Check for direct commands (instant, no LLM)
        2. Plan: LLM generates command list
        3. Execute: Run commands deterministically
        4. Interpret: LLM explains results
        """
        self._progress(ProgressType.USER, user_message)
        
        # Check for direct command first (instant)
        direct_cmd = self._match_direct_command(user_message)
        if direct_cmd:
            result = await self._execute_direct(direct_cmd, user_message)
            # Add to history
            self._add_to_history(user_message, [direct_cmd.tool_name], [], result)
            return result
        
        # Plan
        steps = await self.plan(user_message)
        if not steps:
            return "I need more information to help with that request."
        
        # Execute
        results = await self.execute(steps)
        
        # Summarize
        summary = self._summarizer(results)
        
        # Interpret
        interpretation = await self.interpret(user_message, results, summary)
        
        # Add to history
        actions = [s.tool_name for s in steps]
        created = summary.get("visualizations", [])
        self._add_to_history(user_message, actions, created, interpretation)
        
        self._progress(ProgressType.COMPLETE, "Done")
        
        return interpretation
    
    # Alias for compatibility with trame widgets
    async def process_prompt(self, user_message: str) -> str:
        """Alias for process() - compatibility with trame LLM widgets."""
        return await self.process(user_message)
    
    # =========================================================================
    # Cost Tracking
    # =========================================================================
    
    # Electricity cost model for local inference.
    # Assumes ~350W total system draw (200W GPU avg + 150W system) at $0.15/kWh.
    # Prefill (input tokens) runs at ~400 tok/s; generation (output) at ~8 tok/s.
    # Cost = watts / 1000 * $/kWh / 3600s * 1/tok/s
    _ELEC_COST_INPUT_PER_TOKEN  = (350 / 1000) * 0.15 / 3600 / 400   # ~$0.036/1M
    _ELEC_COST_OUTPUT_PER_TOKEN = (350 / 1000) * 0.15 / 3600 / 8     # ~$1.82/1M

    def get_cost(self) -> dict:
        """Get token usage and estimated electricity cost for local inference."""
        elec_cost = (
            self._input_tokens  * self._ELEC_COST_INPUT_PER_TOKEN +
            self._output_tokens * self._ELEC_COST_OUTPUT_PER_TOKEN
        )
        return {
            "input_tokens": self._input_tokens,
            "output_tokens": self._output_tokens,
            "total_tokens": self._input_tokens + self._output_tokens,
            "llm_calls": self._llm_calls,
            "tool_calls": self._tool_calls,
            "estimated_cost": f"${elec_cost:.6f}",
            "cost_model": "electricity@$0.15/kWh, 350W system",
        }
    
    def reset_cost(self):
        """Reset token counters."""
        self._input_tokens = 0
        self._output_tokens = 0
        self._llm_calls = 0
        self._tool_calls = 0
