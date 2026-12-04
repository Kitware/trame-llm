"""The trame-llm chat panel with a sample conversation, in Vue or React.

    python app.py            # Vue (Vuetify 4)
    python app.py --react    # React

The sample shows each message style, and the history menu lists two saved
chats. The app bar holds the model picker and the MCP servers panel; the app
registers two demo tools, and mcp_server.py serves more by URL. New prompts go to the provider set with
LLM_PROVIDER, LLM_MODEL, LLM_API_KEY and LLM_BASEURL.
"""

import sys

from trame.app import TrameApp
from trame.widgets import client, html, llm
from trame_llm.core import LLMClient, ProgressType

SAMPLE = [
    (ProgressType.REQUEST, "How do I make a cone in VTK and color it red?"),
    (ProgressType.MCP, "Calling create_cone(resolution=32)"),
    (ProgressType.TOOL, "create_cone"),
    (ProgressType.RESULT, '{"source": "Cone1", "resolution": 32}'),
    (ProgressType.MCP_ERROR, "set_color: unknown color 'crimsn'"),
    (
        ProgressType.LLM_RESPONSE,
        """Here is the pipeline:

1. Create a `vtkConeSource`
2. Connect it to a mapper and an actor
3. Set the actor color

```python
cone = vtkConeSource(resolution=32)
actor = vtkActor(mapper=vtkPolyDataMapper())
cone >> actor.mapper
actor.property.color = (1, 0, 0)
```

| Property | Value |
|---|---|
| resolution | 32 |
| color | red |
""",
    ),
    (ProgressType.COMPLETE, "Done in 2 steps"),
    (ProgressType.ERROR, "Example error message"),
]

SAVED_CHATS = {
    "Mon 30 Nov 2026, 10:12AM": [
        (ProgressType.REQUEST, "What does vtkContourFilter do?"),
        (
            ProgressType.LLM_RESPONSE,
            "It extracts **isosurfaces** (or isolines in 2D) from point scalars.",
        ),
    ],
    "Tue 01 Dec 2026, 03:45PM": [
        (ProgressType.REQUEST, "Make the cone smoother"),
        (ProgressType.MCP, "Calling update_resolution(resolution=64)"),
        (ProgressType.LLM_RESPONSE, "The cone now has 64 sides."),
    ],
}


def single_page_layout(server, title):
    """An app bar with the title over the main area: trame's MUI
    SinglePageLayout for React, and the same built on VAppLayout for Vue,
    since trame-vuetify has no Vuetify 4 SinglePageLayout yet."""
    if server.client_type == "react":
        from trame.ui.mui import SinglePageLayout

        layout = SinglePageLayout(server)
        layout.title.set_text(title)
        return layout

    from trame.ui.vuetify4 import VAppLayout
    from trame.widgets import vuetify4 as v4

    layout = VAppLayout(server)
    with layout:
        with v4.VAppBar(elevation=2) as layout.toolbar:
            v4.VAppBarTitle(title)
        layout.content = v4.VMain(style="height: 100vh")
    return layout


class DemoTools:
    """Tools registered in the app's own process."""

    @property
    def mcp(self):
        return {
            "name": "Demo tools",
            "instructions": "Use the demo tools for arithmetic.",
            "tools": [self.add, self.multiply],
        }

    def add(self, a: float, b: float) -> float:
        """Add two numbers."""
        return a + b

    def multiply(self, a: float, b: float) -> float:
        """Multiply two numbers."""
        return a * b


class WidgetsApp(TrameApp):
    def __init__(self, client_type):
        super().__init__(client_type=client_type)
        self.llm_client = LLMClient(system_prompt="You are a concise assistant.")
        self.llm_client.register_mcp(DemoTools())
        self._build_ui()

        self._add_saved_chats()
        for msg_type, text in SAMPLE:
            self.chat.add_message(msg_type, text)
        self.state[self.chat.collapse_name] = False

    def _add_saved_chats(self):
        saved = {}
        for name, messages in SAVED_CHATS.items():
            for msg_type, text in messages:
                self.chat.add_message(msg_type, text)
            saved[name] = self.chat.history
            self.state[self.chat.history_name] = []
        saved.update(self.state[self.chat.previous_chats_name])
        self.state[self.chat.previous_chats_name] = saved

    def _build_ui(self):
        with single_page_layout(self.server, "trame-llm widgets") as self.ui:
            client.Style(
                ".chat-area { position: relative; height: 100%; }.spacer { flex: 1; }"
            )
            with self.ui.toolbar:
                html.Div(classes="spacer")
                llm.ModelPicker(llm_client=self.llm_client)
                llm.McpServers(llm_client=self.llm_client)
            with self.ui.content, html.Div(classes="chat-area"):
                self.chat = llm.Chat(
                    app_name="widgets-example",
                    llm_client=self.llm_client,
                )


def main():
    react = "--react" in sys.argv
    if react:
        sys.argv.remove("--react")
    WidgetsApp("react" if react else "vue3").server.start()


if __name__ == "__main__":
    main()
