"""Token usage and timing for LLM clients, with optional cost estimation.

UsageTracker records only measured values: calls, tokens and the wall time
spent waiting on the model. A dollar estimate is added when a cost model is
configured, either passed in or read from the environment:

    LLM_PRICE_INPUT_PER_M, LLM_PRICE_OUTPUT_PER_M   hosted API, USD per 1M tokens
    LLM_ENERGY_WATTS, LLM_ENERGY_USD_PER_KWH        local inference, electricity

Without a cost model, no cost is reported.
"""

import logging
import os
from dataclasses import dataclass

log = logging.getLogger("trame_llm.usage")


@dataclass(frozen=True)
class TokenPricing:
    """Hosted API pricing in USD per million tokens."""

    input_per_million: float
    output_per_million: float

    def estimate(self, usage: "UsageTracker") -> float:
        return (
            usage.input_tokens * self.input_per_million
            + usage.output_tokens * self.output_per_million
        ) / 1e6

    def describe(self) -> str:
        return (
            f"tokens at ${self.input_per_million}/M input, "
            f"${self.output_per_million}/M output"
        )


@dataclass(frozen=True)
class EnergyCost:
    """Local inference: electricity drawn during the measured model time."""

    watts: float
    usd_per_kwh: float

    def estimate(self, usage: "UsageTracker") -> float:
        return self.watts * usage.llm_seconds / 3.6e6 * self.usd_per_kwh

    def describe(self) -> str:
        return (
            f"electricity at {self.watts:g} W, ${self.usd_per_kwh}/kWh over model time"
        )


def cost_model_from_env():
    """TokenPricing or EnergyCost from the environment, or None if neither is set."""

    def pair(a, b):
        va, vb = os.getenv(a), os.getenv(b)
        if va is None or vb is None:
            return None
        try:
            return float(va), float(vb)
        except ValueError:
            log.warning("Ignoring %s/%s: not numbers", a, b)
            return None

    if prices := pair("LLM_PRICE_INPUT_PER_M", "LLM_PRICE_OUTPUT_PER_M"):
        return TokenPricing(*prices)
    if energy := pair("LLM_ENERGY_WATTS", "LLM_ENERGY_USD_PER_KWH"):
        return EnergyCost(*energy)
    return None


class UsageTracker:
    """Accumulates usage across calls for one client."""

    def __init__(self, cost_model=None):
        self.cost_model = (
            cost_model if cost_model is not None else cost_model_from_env()
        )
        self.reset()

    def reset(self):
        self.llm_calls = 0
        self.tool_calls = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.cached_input_tokens = 0
        self.llm_seconds = 0.0

    def record_response(self, response, elapsed: float, label: str = "") -> None:
        """Add one chat.completions response and the time it took."""
        self.llm_calls += 1
        self.llm_seconds += elapsed
        prefix = f"[LLM] {label}: " if label else "[LLM] "
        usage = getattr(response, "usage", None)
        if usage is None:
            log.info("%sno usage data | %.1fs", prefix, elapsed)
            return
        in_tok = usage.prompt_tokens or 0
        out_tok = usage.completion_tokens or 0
        details = getattr(usage, "prompt_tokens_details", None)
        self.input_tokens += in_tok
        self.output_tokens += out_tok
        self.cached_input_tokens += getattr(details, "cached_tokens", 0) or 0
        rate = out_tok / elapsed if elapsed > 0 else 0.0
        cost = f" (${self.cost_model.estimate(self):.4f})" if self.cost_model else ""
        log.info(
            "%s+%d in, +%d out | %.1fs | %.1f tok/s | total %s/%s%s",
            prefix,
            in_tok,
            out_tok,
            elapsed,
            rate,
            f"{self.input_tokens:,}",
            f"{self.output_tokens:,}",
            cost,
        )

    def record_claude_code(self, result, elapsed: float) -> None:
        """Add one Claude Code turn, from its ResultMessage."""
        usage = result.usage or {}
        self.llm_calls += result.num_turns or 1
        self.llm_seconds += elapsed
        self.input_tokens += usage.get("input_tokens", 0) or 0
        self.output_tokens += usage.get("output_tokens", 0) or 0
        self.cached_input_tokens += usage.get("cache_read_input_tokens", 0) or 0
        log.info(
            "[Claude Code] %d turns | %.1fs | reported cost $%.4f",
            result.num_turns or 0,
            elapsed,
            result.total_cost_usd or 0.0,
        )

    def record_tool_call(self) -> None:
        self.tool_calls += 1

    def summary(self, model: str | None = None) -> dict:
        result = {
            "model": model or "unknown",
            "llm_calls": self.llm_calls,
            "tool_calls": self.tool_calls,
            "input_tokens": self.input_tokens,
            "cached_input_tokens": self.cached_input_tokens,
            "output_tokens": self.output_tokens,
            "total_tokens": self.input_tokens + self.output_tokens,
            "llm_seconds": round(self.llm_seconds, 2),
        }
        if self.cost_model:
            result["cost_usd"] = round(self.cost_model.estimate(self), 6)
            result["cost_model"] = self.cost_model.describe()
        return result
