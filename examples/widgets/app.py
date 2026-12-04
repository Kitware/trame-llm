"""The trame-llm chat panel with a sample conversation, in Vue or React.

    python app.py            # Vue (vuetify3)
    python app.py --react    # React

The sample shows each message style, and the conversation list holds
three sample conversations. The app bar holds the model picker and the MCP servers panel; the app
registers two demo tools, and mcp_server.py serves more by URL. New prompts go to the provider set with
LLM_PROVIDER, LLM_MODEL, LLM_API_KEY and LLM_BASEURL.
"""

import sys

from trame.app import TrameApp
from trame.ui import mui, vuetify3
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

SAMPLE_CONVERSATIONS = {
    "What does vtkContourFilter do?": [
        (ProgressType.REQUEST, "What does vtkContourFilter do?"),
        (
            ProgressType.LLM_RESPONSE,
            "It extracts **isosurfaces** (or isolines in 2D) from point scalars.",
        ),
    ],
    "Make the cone smoother": [
        (ProgressType.REQUEST, "Make the cone smoother"),
        (ProgressType.MCP, "Calling update_resolution(resolution=64)"),
        (ProgressType.LLM_RESPONSE, "The cone now has 64 sides."),
    ],
}


LAYOUTS = {
    "vue3": vuetify3.SinglePageLayout,
    "react": mui.SinglePageLayout,
}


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

        self._add_samples()
        self.state[self.chat.collapse_name] = False

    def _add_samples(self):
        """Sample conversations, added while none are saved."""
        if any(c.entries for c in self.chat.conversations):
            return
        samples = {**SAMPLE_CONVERSATIONS, "Message styles": SAMPLE}
        for title, messages in samples.items():
            conversation = self.chat.new_conversation(title=title)
            for msg_type, text in messages:
                self.chat.add_message(msg_type, text, conversation)

    def _build_ui(self):
        layout = LAYOUTS[self.server.client_type]
        with layout(self.server) as self.ui:
            self.ui.title.set_text("trame-llm widgets")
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
