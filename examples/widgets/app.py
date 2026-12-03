"""The trame-llm chat panel with a sample conversation, in Vue or React.

    python app.py            # Vue (vuetify3)
    python app.py --react    # React

The sample shows each message style, and the history menu lists two saved
chats. New prompts go to the provider set with
LLM_PROVIDER, LLM_MODEL, LLM_API_KEY and LLM_BASEURL.
"""

import sys

from trame.app import TrameApp
from trame.ui.html import DivLayout
from trame.ui.vuetify3 import SinglePageLayout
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


class WidgetsApp(TrameApp):
    def __init__(self, client_type):
        super().__init__(client_type=client_type)
        self.llm_client = LLMClient(system_prompt="You are a concise assistant.")
        if client_type == "react":
            self._build_react_ui()
        else:
            self._build_vue_ui()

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

    def _chat(self):
        self.chat = llm.Chat(
            app_name="widgets-example",
            llm_client=self.llm_client,
        )

    def _build_vue_ui(self):
        with SinglePageLayout(self.server, full_height=True) as self.ui:
            self.ui.title.set_text("trame-llm widgets (Vue)")
            with self.ui.content:
                with html.Div(style="position: relative; height: 100%;"):
                    self._chat()

    def _build_react_ui(self):
        with DivLayout(self.server) as self.ui:
            self.ui.root.style = {"height": "100vh", "position": "relative"}
            client.Style("body { margin: 0; }")
            html.H3(
                "trame-llm widgets (React)",
                style={"padding": "1rem", "fontFamily": "sans-serif"},
            )
            self._chat()


def main():
    react = "--react" in sys.argv
    if react:
        sys.argv.remove("--react")
    WidgetsApp("react" if react else "vue3").server.start()


if __name__ == "__main__":
    main()
