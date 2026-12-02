"""Minimal client_type="react" app with the LLM chat panel.

Configure the provider like the other examples (LLM_PROVIDER, LLM_MODEL,
LLM_API_KEY, LLM_BASEURL), then run: python react_chat.py
"""

from trame.app import TrameApp
from trame.ui.html import DivLayout
from trame.widgets import client, html, llm

from trame_llm.core import LLMClient


class ReactChat(TrameApp):
    def __init__(self, server=None):
        super().__init__(server, client_type="react")
        self.llm_client = LLMClient(system_prompt="You are a concise assistant.")

        with DivLayout(self.server) as self.ui:
            self.ui.root.style = {"height": "100vh", "position": "relative"}
            client.Style("body { margin: 0; }")
            html.Div(
                "Ask the assistant anything with the chat panel.",
                style={"padding": "2rem", "fontFamily": "sans-serif"},
            )
            llm.Chat(app_name="react-example", llm_client=self.llm_client)


if __name__ == "__main__":
    ReactChat().server.start()
