"""Keep the chat history from growing without bound.

Every request resends the whole conversation, so tool results from earlier
turns are paid for again on every call. compact_tool_results keeps the most
recent turns as they are and shrinks older tool results to their small values:
names, statuses, numbers, short strings and short lists, one level deep.
"""

import json

_MAX_STRING = 300
_MAX_LIST = 10


def _small(value, depth: int = 0):
    """Return value if it is small, a reduced version if it can be, or None."""
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, str):
        return value if len(value) <= _MAX_STRING else value[:_MAX_STRING] + "..."
    if isinstance(value, list):
        if len(value) <= _MAX_LIST and all(
            v is None or isinstance(v, bool | int | float | str) for v in value
        ):
            return [_small(v, depth + 1) for v in value]
        return None
    if isinstance(value, dict) and depth == 0:
        kept = {
            k: s for k, v in value.items() if (s := _small(v, depth + 1)) is not None
        }
        return kept or None
    return None


def compact_tool_result(content: str, limit: int) -> str:
    """Shrink one tool result to at most about limit characters."""
    if len(content) <= limit:
        return content
    try:
        data = json.loads(content)
    except (json.JSONDecodeError, TypeError):
        return content[:limit] + " ...[truncated]"
    if not isinstance(data, dict):
        return content[:limit] + " ...[truncated]"
    kept = {k: s for k, v in data.items() if (s := _small(v)) is not None}
    omitted = sorted(k for k in data if k not in kept)
    if omitted:
        kept["_omitted"] = omitted
    text = json.dumps(kept)
    return text if len(text) <= limit else text[:limit] + " ...[truncated]"


def compact_tool_results(messages: list[dict], keep_turns: int, limit: int) -> None:
    """Compact tool messages older than the last keep_turns user turns, in place."""
    user_turns = [i for i, m in enumerate(messages) if m.get("role") == "user"]
    if len(user_turns) <= keep_turns:
        return
    cutoff = user_turns[-keep_turns] if keep_turns > 0 else len(messages)
    for m in messages[:cutoff]:
        if m.get("role") == "tool" and isinstance(m.get("content"), str):
            m["content"] = compact_tool_result(m["content"], limit)
