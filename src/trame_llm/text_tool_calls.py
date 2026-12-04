"""Tool calls that local models write as text.

Some OpenAI-compatible backends (Ollama with quantized models in particular) put a tool
call in the message content instead of ``tool_calls``. These helpers recover such calls,
accepting only names of known tools so an ordinary answer is never read as a call.
"""

import json
import re

_TEMPLATE_TOKENS = re.compile(r"<\|im_\w+\|>")
_TOOL_CALL_BLOCK = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.DOTALL)


def _json_objects(text):
    objects, depth, start = [], 0, -1
    for i, ch in enumerate(text):
        if ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}" and depth:
            depth -= 1
            if depth == 0:
                objects.append(text[start : i + 1])
    return objects


def _loads(text, default=None):
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default


def _declared_types(schema):
    types = set()
    for s in [schema, *schema.get("anyOf", []), *schema.get("oneOf", [])]:
        t = s.get("type")
        types.update(t if isinstance(t, list) else [t] if t else [])
    return types - {"null"}


def _expand_lists(name, args, parameters):
    """A list given for a scalar parameter becomes one call per value."""
    for key, value in args.items():
        types = _declared_types(parameters.get(key, {}))
        if isinstance(value, list) and types and "array" not in types:
            return [(name, {**args, key: v}) for v in value]
    return [(name, args)]


def tool_calls_from_text(content, tools):
    """The (name, arguments) calls written in ``content``, or [] when there are none.

    ``tools`` is the chat.completions tool list. Accepts ``<tool_call>{...}</tool_call>``
    blocks, JSON objects with ``name`` and ``arguments``, ``tool_name {...}`` and a bare
    tool name on its own line, in that order of preference.
    """
    if not content or not tools:
        return []
    parameters = {
        t["function"]["name"]: (t["function"].get("parameters") or {}).get(
            "properties", {}
        )
        for t in tools
    }
    known = set(parameters)
    text = _TEMPLATE_TOKENS.sub("", content).strip()
    text = re.sub(r"\{name\":", '{"name":', text)

    found = []
    for raw in _TOOL_CALL_BLOCK.findall(text) or _json_objects(text):
        obj = _loads(raw)
        if isinstance(obj, dict) and obj.get("name") in known:
            args = obj.get("arguments", {})
            if isinstance(args, str):
                args = _loads(args, {})
            if isinstance(args, dict):
                found.append((obj["name"], args))

    if not found:
        pattern = r"\b(" + "|".join(re.escape(n) for n in known) + r")\s+(\{[^{}]*\})"
        for m in re.finditer(pattern, text):
            found.append((m.group(1), _loads(m.group(2), {})))

    if not found:
        found = [
            (line.strip(), {}) for line in text.splitlines() if line.strip() in known
        ]

    calls, seen = [], set()
    for name, args in found:
        key = (name, json.dumps(args, sort_keys=True))
        if key not in seen:
            seen.add(key)
            calls.extend(_expand_lists(name, args, parameters[name]))
    return calls
