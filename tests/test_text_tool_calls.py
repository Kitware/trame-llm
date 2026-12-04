from trame_llm.text_tool_calls import tool_calls_from_text

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "slice",
            "parameters": {
                "properties": {"x": {"type": "number"}, "normal": {"type": "array"}}
            },
        },
    },
    {
        "type": "function",
        "function": {"name": "reset_view", "parameters": {"properties": {}}},
    },
]


def test_tool_call_block():
    text = '<tool_call>{"name": "slice", "arguments": {"x": 0.5}}</tool_call>'
    assert tool_calls_from_text(text, TOOLS) == [("slice", {"x": 0.5})]


def test_json_object_with_string_arguments():
    text = 'Calling {"name": "slice", "arguments": "{\\"x\\": 1}"} now'
    assert tool_calls_from_text(text, TOOLS) == [("slice", {"x": 1})]


def test_name_then_arguments():
    assert tool_calls_from_text('slice {"x": 2}', TOOLS) == [("slice", {"x": 2})]


def test_bare_name_on_a_line():
    assert tool_calls_from_text("Sure.\nreset_view\n", TOOLS) == [("reset_view", {})]


def test_template_tokens_and_missing_quote():
    text = '<|im_start|>{name": "reset_view", "arguments": {}}<|im_end|>'
    assert tool_calls_from_text(text, TOOLS) == [("reset_view", {})]


def test_list_for_scalar_parameter_becomes_one_call_per_value():
    text = '{"name": "slice", "arguments": {"x": [0.2, 0.4], "normal": [1, 0, 0]}}'
    assert tool_calls_from_text(text, TOOLS) == [
        ("slice", {"x": 0.2, "normal": [1, 0, 0]}),
        ("slice", {"x": 0.4, "normal": [1, 0, 0]}),
    ]


def test_ordinary_answers_are_not_calls():
    assert (
        tool_calls_from_text(
            'The result is {"name": "unknown", "arguments": {}}', TOOLS
        )
        == []
    )
    assert tool_calls_from_text("I sliced the data at x = 0.5.", TOOLS) == []
    assert tool_calls_from_text("", TOOLS) == []


def test_repeated_call_is_kept_once():
    text = '{"name": "reset_view", "arguments": {}} {"name": "reset_view", "arguments": {}}'
    assert tool_calls_from_text(text, TOOLS) == [("reset_view", {})]
