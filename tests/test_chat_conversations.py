import asyncio
import itertools

import pytest
from openai.types.chat import ChatCompletion

from trame.app import get_server
from trame.ui.html import DivLayout
from trame.widgets import llm
from trame_llm.core import LLMClient
from trame_llm.widgets.llm import group_steps

_servers = itertools.count()


class EchoCompletions:
    async def create(self, model, messages, **_):
        prompt = messages[-1]["content"]
        await asyncio.sleep(0.1 if prompt == "first" else 0.0)
        return ChatCompletion(
            id="x",
            object="chat.completion",
            created=0,
            model=model,
            choices=[
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": f"echo {prompt}"},
                }
            ],
        )


def _chat(client_type, directory):
    client = LLMClient()
    client.openai_client = type(
        "Fake", (), {"chat": type("Chat", (), {"completions": EchoCompletions()})()}
    )()
    client.config.model = "test"
    client.is_initialized = True
    client._initializing = asyncio.Future()
    client._initializing.set_result(None)
    server = get_server(f"chat-{next(_servers)}", client_type=client_type)
    with DivLayout(server):
        return llm.Chat(llm_client=client, conversations_dir=directory)


def _texts(conversation):
    return [e["text"] for e in conversation.entries]


@pytest.mark.parametrize("client_type", ["vue3", "react"])
def test_reply_lands_in_its_own_conversation(client_type, tmp_path):
    async def run():
        chat = _chat(client_type, tmp_path)
        first = chat.current
        chat.process_prompt("first")
        await asyncio.sleep(0.02)

        second = chat.new_conversation()
        chat.process_prompt("second")
        await asyncio.sleep(0.3)
        return chat, first, second

    chat, first, second = asyncio.run(run())

    assert "echo first" in _texts(first)
    assert "echo second" not in _texts(first)
    assert "echo second" in _texts(second)
    assert first.unseen is True
    assert chat.current is second
    assert chat.state[chat.history_name] == group_steps(second.entries)
    assert [m["content"] for m in first.messages[1:]] == ["first", "echo first"]

    reloaded = asyncio.run(_reload(client_type, tmp_path))
    assert sorted(c.title for c in reloaded.conversations) == ["first", "second"]


async def _reload(client_type, directory):
    return _chat(client_type, directory)


def test_rename_pin_and_delete(tmp_path):
    async def run():
        chat = _chat("vue3", tmp_path)
        chat.process_prompt("hello")
        await asyncio.sleep(0.05)
        return chat

    chat = asyncio.run(run())
    conversation = chat.current

    chat.rename_conversation(conversation.id, "  Greeting  ")
    chat.pin_conversation(conversation.id, True)
    assert chat.state[chat.conversations_name][0]["title"] == "Greeting"
    assert chat.state[chat.conversations_name][0]["pinned"] is True

    chat.delete_conversation(conversation.id)
    assert list(tmp_path.iterdir()) == []
    assert chat.current is not None
    assert chat.current.entries == []


def test_empty_conversation_is_reused_and_not_saved(tmp_path):
    chat = asyncio.run(_reload("vue3", tmp_path))
    first = chat.current

    assert chat.new_conversation() is first
    assert list(tmp_path.iterdir()) == []
