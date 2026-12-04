from trame_llm.core import ProgressType
from trame_llm.widgets.llm import group_steps


def _entry(msg_type, text):
    return {"text": text, **msg_type.style}


def test_each_turn_folds_its_steps_into_one_block():
    entries = [
        _entry(ProgressType.REQUEST, "What day is 2026-12-25?"),
        _entry(ProgressType.USER, "User prompt received"),
        _entry(ProgressType.MCP_SELECTION, "Calling: day_of_week"),
        _entry(ProgressType.MCP, "Friday"),
        _entry(ProgressType.MCP_SELECTION, "Calling: day_of_week"),
        _entry(ProgressType.LLM_RESPONSE, "It is a Friday."),
        _entry(ProgressType.COMPLETE, "Done"),
        _entry(ProgressType.REQUEST, "And 2027-01-01?"),
        _entry(ProgressType.MCP_ERROR, "day_of_week: server unreachable"),
        _entry(ProgressType.ERROR, "Prompt failed"),
    ]

    blocks = group_steps(entries)

    shape = [b["label"] if "steps" in b else b["text"] for b in blocks]
    assert shape == [
        "What day is 2026-12-25?",
        "5 steps: day_of_week",
        "It is a Friday.",
        "And 2027-01-01?",
        "1 step",
        "Prompt failed",
    ]
    assert blocks[1]["error"] is False
    assert blocks[4]["error"] is True
    assert "running" not in blocks[4]


def test_running_marks_the_last_turn_only():
    entries = [
        _entry(ProgressType.REQUEST, "first"),
        _entry(ProgressType.LLM, "LLM processing prompt"),
        _entry(ProgressType.LLM_RESPONSE, "answer"),
        _entry(ProgressType.REQUEST, "second"),
        _entry(ProgressType.LLM, "LLM processing prompt"),
    ]

    blocks = group_steps(entries, running=True)

    assert "running" not in blocks[1]
    assert blocks[4]["running"] is True


def test_entries_are_left_unchanged():
    entries = [
        _entry(ProgressType.REQUEST, "q"),
        _entry(ProgressType.MCP_SELECTION, "Calling: add"),
    ]
    before = [dict(e) for e in entries]

    group_steps(entries)

    assert entries == before
