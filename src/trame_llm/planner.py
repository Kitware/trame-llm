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
    ):
        self.config = LLMConfig()
        self.openai_client = None
        self.is_initialized = False
        
        self._max_iterations = max_iterations
        self._summarizer = summarizer or self._default_summarizer
        
        # MCP integration
        self._mcps = []
        self._available_tools = []
        self._tool_name_2_mcp = {}
        
        # Direct commands (bypass LLM)
        self._direct_commands: dict[str, DirectCommand] = {}
        
        # Progress callback
        self._progress_handler = None
        
        # Token tracking
        self._input_tokens = 0
        self._output_tokens = 0
        self._llm_calls = 0
        self._tool_calls = 0
        
        # Conversation state (for multi-turn)
        self._last_response_id = None
    
    def set_progress_handler(self, handler: Callable[[ProgressType, str], None]):
        """Set callback for progress updates."""
        self._progress_handler = handler
    
    def _progress(self, msg_type: ProgressType, msg: str):
        """Report progress to handler."""
        if self._progress_handler:
            self._progress_handler(msg_type, msg)
    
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
    
    async def initialize(self):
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
    
    def _build_planner_prompt(self) -> str:
        """Build the system prompt for planning."""
        tool_list = []
        for tool in self._available_tools:
            params = tool.get("parameters", {}).get("properties", {})
            param_str = ", ".join(
                f"{k}: {v.get('type', 'any')}" 
                for k, v in params.items()
            )
            tool_list.append(f"- {tool['name']}({param_str}): {tool.get('description', '')[:100]}")
        
        return f"""You are a CFD analysis planner. Given a user request, output a JSON execution plan.

Available tools:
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
- If request is unclear, output {{"steps": [], "clarification": "question"}}
"""
    
    async def plan(self, user_message: str) -> list[PlanStep]:
        """
        Generate execution plan from user message.
        
        Returns list of PlanStep objects.
        """
        self._progress(ProgressType.LLM, "Planning...")
        
        response = await self.openai_client.chat.completions.create(
            model=self.config.model,
            messages=[
                {"role": "system", "content": self._build_planner_prompt()},
                {"role": "user", "content": user_message}
            ],
            temperature=0,  # Deterministic
        )
        
        self._llm_calls += 1
        if response.usage:
            self._input_tokens += response.usage.prompt_tokens
            self._output_tokens += response.usage.completion_tokens
        
        # Parse plan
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
        
        # Check for clarification
        if "clarification" in plan_data:
            self._progress(ProgressType.LLM_RESPONSE, plan_data["clarification"])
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
                             if k in ["status", "proxy_name", "tip"] or isinstance(v, (int, float))}
                    self._progress(ProgressType.RESULT, json.dumps(brief))
            
            results.append(exec_result)
        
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
            return await self._execute_direct(direct_cmd, user_message)
        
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
        
        self._progress(ProgressType.COMPLETE, "Done")
        
        return interpretation
    
    # =========================================================================
    # Cost Tracking
    # =========================================================================
    
    def get_cost(self) -> dict:
        """Get token usage and estimated cost."""
        # Estimate based on GPT-4 pricing
        cost = (self._input_tokens * 0.03 + self._output_tokens * 0.06) / 1000
        
        return {
            "input_tokens": self._input_tokens,
            "output_tokens": self._output_tokens,
            "total_tokens": self._input_tokens + self._output_tokens,
            "llm_calls": self._llm_calls,
            "tool_calls": self._tool_calls,
            "estimated_cost": f"${cost:.4f}"
        }
    
    def reset_cost(self):
        """Reset token counters."""
        self._input_tokens = 0
        self._output_tokens = 0
        self._llm_calls = 0
        self._tool_calls = 0
