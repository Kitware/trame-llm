import asyncio
import json

from openai.types.chat import ChatCompletion

from trame_llm.conversations import Conversation, ConversationStore
from trame_llm.core import LLMClient, ProgressType


class EchoCompletions:
    """Answers with the last user message, the first prompt more slowly."""

    async def create(self, model, messages, **_):
        prompt = messages[-1]["content"]
        await asyncio.sleep(0.05 if prompt == "first" else 0.0)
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


def _client():
    client = LLMClient()
    client.openai_client = type(
        "Fake", (), {"chat": type("Chat", (), {"completions": EchoCompletions()})()}
    )()
    client.config.model = "test"
    return client


def test_conversations_run_at_once_and_keep_their_own_history():
    client = _client()
    first, second = Conversation(), Conversation()
    heard = {"first": [], "second": []}

    async def run():
        await asyncio.gather(
            client.process_prompt(
                "first",
                messages=first.messages,
                progress=lambda t, m: heard["first"].append((t, m)),
            ),
            client.process_prompt(
                "second",
                messages=second.messages,
                progress=lambda t, m: heard["second"].append((t, m)),
            ),
        )

    asyncio.run(run())

    assert [m["content"] for m in first.messages[1:]] == ["first", "echo first"]
    assert [m["content"] for m in second.messages[1:]] == ["second", "echo second"]
    assert (ProgressType.LLM_RESPONSE, "echo first") in heard["first"]
    assert (ProgressType.LLM_RESPONSE, "echo second") in heard["second"]
    assert not any("second" in m for _, m in heard["first"])
    assert client._messages == []


def test_store_round_trip(tmp_path):
    store = ConversationStore(tmp_path / "conversations")
    conversation = Conversation(pinned=True)
    conversation.title_from("  How do I   make a cone?  ")
    conversation.messages.append({"role": "user", "content": "hi"})
    conversation.entries.append({"text": "hi"})
    conversation.busy = True

    store.save(conversation)
    (loaded,) = store.load()

    assert loaded.id == conversation.id
    assert loaded.title == "How do I make a cone?"
    assert loaded.pinned is True
    assert loaded.messages == conversation.messages
    assert loaded.entries == conversation.entries
    assert loaded.busy is False

    store.delete(conversation.id)
    assert store.load() == []


def test_store_skips_broken_files(tmp_path):
    store = ConversationStore(tmp_path)
    store.save(Conversation(title="ok"))
    (tmp_path / "broken.json").write_text("{not json")
    (tmp_path / "other.json").write_text(json.dumps({"unexpected": 1}))

    assert [c.title for c in store.load()] == ["ok"]


def test_memory_store_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    store = ConversationStore()
    store.save(Conversation())

    assert store.load() == []
    assert list(tmp_path.iterdir()) == []


def test_title_is_set_once_and_shortened():
    conversation = Conversation()
    conversation.title_from("x" * 100)
    conversation.title_from("later prompt")

    assert conversation.title == "x" * 60 + "..."
