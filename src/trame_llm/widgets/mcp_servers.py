from trame_client.widgets.core import AbstractElement
from trame_common.exec import asynchronous

from trame.widgets import html, react
from trame.widgets import vuetify3 as v3

from .. import module
from .llm import _client_type

__all__ = [
    "McpServers",
    "ReactMcpServers",
    "VueMcpServers",
]

FIELDS = ("servers", "open", "url", "busy")


class McpServersLogic:
    """State and LLMClient handling shared by the Vue and React MCP panels."""

    _instance_count = 0

    def _setup_names(self, llm_client):
        McpServersLogic._instance_count += 1
        prefix = f"trame_llm_mcp_{McpServersLogic._instance_count}"
        self._names = {k: f"{prefix}_{k}" for k in FIELDS}
        self._llm_client = llm_client

    @property
    def llm_client(self):
        return self._llm_client

    def name(self, field):
        return self._names[field]

    def _setup_panel(self):
        self.state.setdefault(self.name("servers"), [])
        self.state.setdefault(self.name("open"), False)
        self.state.setdefault(self.name("url"), "")
        self.state.setdefault(self.name("busy"), False)
        if self.server.running:
            asynchronous.create_task(self._ready())
        else:
            self.ctrl.on_server_ready.add_task(self._ready)

    async def _ready(self, **_):
        await self.llm_client.initialize()
        self.refresh()

    def refresh(self):
        with self.state:
            self.state[self.name("servers")] = self.llm_client.mcp_info()

    async def add(self):
        url = (self.state[self.name("url")] or "").strip()
        if not url:
            return
        with self.state:
            self.state[self.name("busy")] = True
        try:
            server = await self.llm_client.add_mcp_server(url)
        finally:
            with self.state:
                self.state[self.name("busy")] = False
        if not server.error:
            with self.state:
                self.state[self.name("url")] = ""
        self.refresh()

    async def reconnect(self, name):
        server = next((s for s in self.llm_client.mcp_servers if s.name == name), None)
        if server and server.url:
            await self.llm_client.add_mcp_server(server.url)
        self.refresh()

    def remove(self, name):
        self.llm_client.remove_mcp_server(name)
        self.refresh()

    def toggle(self, tool_name, enabled):
        self.llm_client.set_tool_enabled(tool_name, bool(enabled))
        self.refresh()


class VueMcpServers(McpServersLogic, v3.VMenu):
    """MCP servers panel for ``client_type="vue3"``: a button that opens the list."""

    def __init__(self, llm_client=None, **kwargs):
        self._setup_names(llm_client)
        n = self.name
        kwargs.setdefault("location", "bottom end")
        super().__init__(
            v_model=(n("open"), False), close_on_content_click=False, **kwargs
        )
        if self.server:
            self.server.enable_module(module)
        self._setup_panel()

        with self:
            with v3.Template(v_slot_activator="{ props }"):
                v3.VBtn(
                    v_bind="props",
                    icon="mdi-tools",
                    variant="text",
                    v_tooltip="'MCP servers'",
                )
            with v3.VCard(width=440, title="MCP servers"):
                with v3.VCardText(classes="d-flex flex-column ga-3"):
                    html.Div(
                        "No servers yet",
                        v_if=f"!{n('servers')}.length",
                        classes="text-medium-emphasis",
                    )
                    with html.Div(v_for=f"server in {n('servers')}", key="server.name"):
                        with html.Div(classes="d-flex align-center"):
                            with html.Div(classes="flex-grow-1"):
                                html.Div(
                                    "{{ server.name }}", classes="font-weight-medium"
                                )
                                html.Div(
                                    "{{ server.url || 'In this app' }}",
                                    classes="text-caption text-medium-emphasis",
                                )
                            v3.VBtn(
                                v_if="server.url",
                                icon="mdi-refresh",
                                size="small",
                                variant="text",
                                v_tooltip="'Reconnect'",
                                click=(self.reconnect, "[server.name]"),
                            )
                            v3.VBtn(
                                v_if="server.url",
                                icon="mdi-delete-outline",
                                size="small",
                                variant="text",
                                v_tooltip="'Remove'",
                                click=(self.remove, "[server.name]"),
                            )
                        v3.VAlert(
                            v_if="server.error",
                            text=("server.error",),
                            type="error",
                            density="compact",
                            classes="mt-1",
                        )
                        v3.VCheckbox(
                            v_for="tool in server.tools",
                            key="tool.name",
                            label=("tool.name",),
                            model_value=("tool.enabled",),
                            update_modelValue=(self.toggle, "[tool.name, $event]"),
                            v_tooltip="tool.description",
                            density="compact",
                            hide_details=True,
                        )
                    with html.Div(classes="d-flex align-center ga-2"):
                        v3.VTextField(
                            label="Server URL",
                            placeholder="e.g. http://localhost:8765/mcp",
                            persistent_placeholder=True,
                            v_model=(n("url"),),
                            density="compact",
                            hide_details=True,
                            v_on_keypress_enter=self.add,
                        )
                        v3.VBtn(
                            "Add",
                            color="primary",
                            loading=(n("busy"),),
                            disabled=(f"!{n('url')}",),
                            click=self.add,
                        )


class ReactMcpServers(McpServersLogic, AbstractElement):
    """MCP servers panel for ``client_type="react"`` (``trame-llm-mcp-servers``)."""

    def __init__(self, llm_client=None, **kwargs):
        self._setup_names(llm_client)
        super().__init__("trame-llm-mcp-servers", **kwargs)
        if self.server:
            self.server.enable_module(module)
        self._setup_panel()

        n = self.name
        self.props += list(FIELDS)
        self.events += [
            ("on_open_change", "onOpenChange"),
            ("on_url_change", "onUrlChange"),
            ("on_add", "onAdd"),
            ("on_reconnect", "onReconnect"),
            ("on_remove", "onRemove"),
            ("on_toggle_tool", "onToggleTool"),
        ]
        for field in FIELDS:
            setattr(self, field, react.Bind(n(field)))

        self.on_open_change = react.Callback(f"{n('open')} = $event")
        self.on_url_change = react.Callback(f"{n('url')} = $event")
        self.on_add = react.Callback(self.add)
        self.on_reconnect = react.Callback(self.reconnect, "[$event]")
        self.on_remove = react.Callback(self.remove, "[$event]")
        self.on_toggle_tool = react.Callback(
            self.toggle, "[$event.name, $event.enabled]"
        )


class McpServers:
    """MCP servers and their tools for an LLMClient: connect by URL, remove,
    and turn tools on or off. Renders with Vuetify or React depending on the
    server's ``client_type``."""

    def __new__(cls, *args, **kwargs):
        impl = ReactMcpServers if _client_type(kwargs) == "react" else VueMcpServers
        return impl(*args, **kwargs)
