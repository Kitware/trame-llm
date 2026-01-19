import re

import vtk

from trame.app import TrameApp
from trame.decorators import change
from trame.ui.vuetify3 import SinglePageLayout
from trame.widgets import llm
from trame.widgets import vtk as vtkw
from trame.widgets import vuetify3 as v3
from trame_llm.core import LLMClient, ProgressType

v3.enable_lab()


class ConeVisualization:
    def __init__(self):
        self.renderer = vtk.vtkRenderer()
        self.render_window = vtk.vtkRenderWindow()
        self.render_window.AddRenderer(self.renderer)
        self.render_window.OffScreenRenderingOn()

        self.interactor = vtk.vtkRenderWindowInteractor(
            render_window=self.render_window
        )
        self.interactor.GetInteractorStyle().SetCurrentStyleToTrackballCamera()

        self.cone = vtk.vtkConeSource()
        self.mapper = vtk.vtkPolyDataMapper()
        self.actor = vtk.vtkActor(mapper=self.mapper)

        self.cone >> self.mapper

        self.renderer.AddActor(self.actor)
        self.renderer.ResetCamera()


class MCPController:
    def __init__(self, app):
        self.app = app

    @property
    def mcp(self):
        return {
            "name": "VTK-Cone-Controller",
            "instructions": """
                This server provides control into the cone application
                so you can control the cone color and resolution.
            """,
            "tools": [
                self.update_resolution,
                self.set_color,
            ],
        }

    def update_resolution(self, resolution: int) -> str:
        """
        Update the resolution/sides/faces/detail of the VTK cone.
        This controls how smooth or angular the cone appears.
        Higher values = more sides = smoother cone.
        Users may say 'sides', 'resolution', 'faces', 'detail', 'smoothness', or 'quality'.
        """
        if not (3 <= resolution <= 60):
            return f"Error: Resolution must be between 3 and 60, got {resolution}"

        # Update app
        with self.app.state as s:
            s.resolution = resolution

        return f"Successfully updated cone resolution to {resolution}"

    def set_color(self, color: str) -> str:
        """Set the color of the VTK cone. Requires hex format color (e.g., '#FF0000').
        Users may say 'color', 'hue', 'shade', 'tint', or specific color hex format or name.
        IMPORTANT: Color must be in 6-digit hex format with # prefix.
        Examples: '#FF0000' for red, '#00FF00' for green, '#0000FF' for blue.
        If a color name is non-standard or ambiguous, choose the most common interpretation
        and convert it to a reasonable 6-digit hex value (e.g., 'navy' → '#000080',
        'sky blue' → '#87CEEB'). Never pass names directly; always convert to hex before
        calling this tool.
        The LLM should convert color names like 'red', 'green', 'blue' to hex format before calling this tool."""

        # Check if color is in hex format
        hex_pattern = r"^#[0-9A-Fa-f]{6}$"
        if re.match(hex_pattern, color):
            # Convert hex to RGB tuple (0-1 range for VTK)
            hex_color = color.lstrip("#")
            rgb_tuple = tuple(int(hex_color[i : i + 2], 16) / 255.0 for i in (0, 2, 4))

            # Update app
            with self.app.state as s:
                s.color = color

            return f"Successfully set cone color to {color} (RGB: {rgb_tuple})"

        return f"Error: Color must be in hex format (e.g., '#FF0000' for red, '#00FF00' for green, '#0000FF' for blue), got '{color}'"


class ConeAI(TrameApp):
    def __init__(self, server=None):
        super().__init__(server)

        if self.server.hot_reload:
            self.ctrl.on_server_reload.add(self._build_ui)

        self.viz = ConeVisualization()

        # Setup LLM
        self.llm_client = LLMClient(max_iteractions=5)
        self.llm_client.register_mcp(MCPController(self))

        self._build_ui()

    @change("resolution")
    def _on_resolution_change(self, resolution, **_):
        self.viz.cone.resolution = resolution
        self.ctx.view.update()

    @change("color")
    def _on_color_change(self, color, **_):
        hex_color = color.lstrip("#")
        vtk_color = tuple(int(hex_color[i : i + 2], 16) / 255.0 for i in (0, 2, 4))
        self.viz.actor.property.color = vtk_color
        self.ctx.view.update()

    def _build_ui(self, **_):
        with SinglePageLayout(self.server, full_height=True) as self.ui:
            if not self.server.hot_reload:
                self.ui.footer.hide()

            with self.ui.content:
                with vtkw.VtkRemoteView(
                    self.viz.render_window,
                    interactive_ratio=1,
                    ctx_name="view",
                ):
                    llm.Chat(
                        app_name="cone_demo",
                        enabled_message_types=[
                            ProgressType.REQUEST,
                            # ProgressType.USER,
                            ProgressType.LLM,
                            ProgressType.LLM_RESPONSE,
                            ProgressType.MCP_SELECTION,
                            ProgressType.MCP,
                            ProgressType.MCP_ERROR,
                            ProgressType.TOOL,
                            ProgressType.RESULT,
                            ProgressType.COMPLETE,
                            ProgressType.ERROR,
                            ProgressType.INCOMPLETE,
                            ProgressType.LLM_REFUSAL,
                            ProgressType.MAX_ITERATION,
                        ],
                        llm_client=self.llm_client,
                    )

            with self.ui.toolbar.clear() as tb:
                tb.title = "Cone MCP"
                v3.VSpacer()
                v3.VLabel("{{ resolution }}")
                v3.VSlider(
                    v_model=("resolution", 6),
                    min=3,
                    max=60,
                    step=1,
                    hide_details=True,
                    density="compact",
                    style="max-width: 250px",
                    classes="mx-2",
                )
                v3.VColorInput(
                    hide_pip=True,
                    hide_actions=True,
                    v_model=("color", "#ffffff"),
                    variant="outlined",
                    flat=True,
                    density="compact",
                    hide_details=True,
                    style="max-width: 150px",
                    classes="mx-2",
                )
                v3.VBtn(icon="mdi-crop-free", click=self.ctx.view.reset_camera)


def main():
    app = ConeAI()
    app.server.start()


if __name__ == "__main__":
    main()
