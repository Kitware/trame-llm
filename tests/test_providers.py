import asyncio

import pytest

from trame_llm import core
from trame_llm.core import LLMClient, LLMConfig

ENV = [
    "LLM_PROVIDER",
    "LLM_MODEL",
    "LLM_API_KEY",
    "LLM_BASEURL",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "NVIDIA_API_KEY",
]


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.setattr(core, "load_dotenv", lambda: None)
    for name in ENV:
        monkeypatch.delenv(name, raising=False)


def test_env_sets_the_starting_choice(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "llama")
    monkeypatch.setenv("LLM_MODEL", "qwen3")
    monkeypatch.setenv("LLM_BASEURL", "http://spark:11435/v1")
    monkeypatch.setenv("LLM_API_KEY", "local-key")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai")

    config = LLMConfig()
    config.load()

    assert config.provider == "llama"
    assert config.model == "qwen3"
    assert config.active_provider.base_url == "http://spark:11435/v1"
    assert config.active_provider.api_key == "local-key"
    assert config.providers["openai"].api_key == "sk-openai"
    assert config.providers["anthropic"].api_key is None


def test_info_never_contains_keys(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
    config = LLMConfig()
    config.load()

    info = config.info()

    assert "sk-secret" not in repr(info)
    openai = next(p for p in info["providers"] if p["id"] == "openai")
    assert openai["has_key"] is True


def test_select_switches_provider_and_keeps_history():
    client = LLMClient()
    client.config.load()
    client._messages = [{"role": "user", "content": "hi"}]

    client.select(provider="anthropic")
    assert client.config.model == client.config.providers["anthropic"].default_model
    assert client.openai_client is None
    assert "no API key" in client.connection_error

    client.select(api_key="sk-ant", model="claude-x")
    assert client.openai_client is not None
    assert client.connection_error is None
    assert client.config.model == "claude-x"
    assert client._messages == [{"role": "user", "content": "hi"}]


def test_local_provider_needs_no_key():
    client = LLMClient()
    client.config.load()

    client.select(provider="llama", base_url="http://localhost:11435/v1")

    assert client.openai_client is not None
    assert str(client.openai_client.base_url).startswith("http://localhost:11435")


def test_unknown_provider_is_rejected():
    client = LLMClient()
    client.config.load()

    with pytest.raises(ValueError, match="Unknown provider"):
        client.select(provider="nope")


def test_list_models_falls_back_to_default():
    client = LLMClient()
    client.config.load()

    models = asyncio.run(client.list_models("gemini"))

    assert models == [client.config.providers["gemini"].default_model]


def test_select_remembers_each_providers_model():
    client = LLMClient()
    client.config.load()
    client.select(provider="llama", model="qwen3")

    client.select(provider="openai", api_key="sk-x", model="gpt-x")
    client.select(provider="llama")

    assert client.config.model == "qwen3"
    client.select(provider="openai")
    assert client.config.model == "gpt-x"
