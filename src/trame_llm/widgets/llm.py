import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from trame_client.widgets.core import HTML_CTX, AbstractElement
from trame_common.exec import asynchronous

from trame.widgets import client, html, react
from trame_llm.core import ProgressType
from trame_llm.render import markdown_to_html

from .. import module

try:
    from trame.widgets import vuetify4 as v4
except ImportError:

    class _NeedsVuetify:
        def __init__(self, *_args, **_kwargs):
            msg = "The Vue widgets need trame-vuetify: pip install 'trame-llm[vue]'"
            raise ImportError(msg)

    v4 = SimpleNamespace(VCard=_NeedsVuetify, VMenu=_NeedsVuetify)

__all__ = ["Chat", "McpServers", "ModelPicker"]

BOTTOM_RIGHT = "`z-index:1000;position:absolute;bottom:1rem;right:1rem;${{ {} ? '':'width: 33vw;height:calc(100% - 2rem);'}}`"


class ChatLogic:
    """State and LLM handling shared by the Vue and React chat widgets."""

    _instance_count = 0

    @property
    def collapse_name(self):
        return f"{self._prefix}_collapsed"

    @property
    def history_name(self):
        return f"{self._prefix}_history"

    @property
    def prompt_name(self):
        return f"{self._prefix}_prompt"

    @property
    def previous_chats_name(self):
        return f"{self._prefix}_previous_chats"

    @property
    def can_reexecute_name(self):
        return f"{self._prefix}_reexecute"

    @property
    def is_recording_name(self):
        return f"{self._prefix}_recording"

    @property
    def is_recording(self):
        return self.state[self.is_recording_name]

    @property
    def bottom_id(self):
        return f"{self._prefix}_bottom"

    @property
    def prompt(self):
        return self.state[self.prompt_name]

    @property
    def history(self):
        return self.state[self.history_name]

    def _set(self, key, value):
        with self.state:
            self.state[key] = value

    @property
    def llm_client(self):
        return self._llm_client

    @property
    def llm_history_file(self):
        parent_directory = Path("~/.trame-llm.history").expanduser()
        parent_directory.mkdir(parents=True, exist_ok=True)
        return parent_directory / self._app_name

    @llm_client.setter
    def llm_client(self, value):
        self._llm_client = value

    def _setup_chat(self, enabled_message_types, llm_client, app_name):
        ChatLogic._instance_count += 1
        self._app_name = app_name
        self._llm_client = llm_client
        self._prefix = f"trame_llm_chat_{ChatLogic._instance_count}"
        self._active_msg_types = (
            set(ProgressType)
            if enabled_message_types is None
            else set(enabled_message_types)
        )

        if self.llm_client:
            self.llm_client.set_progress_handler(self.add_message)

    def _setup_state(self):
        self.state.setdefault(self.history_name, [])
        self.state.setdefault(self.is_recording_name, False)
        self.state.setdefault(self.previous_chats_name, {})
        self.state.setdefault(self.can_reexecute_name, False)

        self.state.change(self.is_recording_name)(self._on_recording_change)

        # load history
        if self.llm_history_file.exists():
            self.state[self.previous_chats_name] = json.loads(
                self.llm_history_file.read_text()
            )

        if self.llm_client:
            if self.server.running:
                asynchronous.create_task(self.llm_client.initialize())
            else:
                self.ctrl.on_server_ready.add_task(self.llm_client.initialize)

    @property
    def enabled_message_types(self):
        return self._active_msg_types

    @enabled_message_types.setter
    def enabled_message_types(self, value):
        self._active_msg_types = set(value)

    def save(self):
        now = datetime.now()
        new_name = now.strftime("%a %d %b %Y, %I:%M%p")
        self.state[self.previous_chats_name][new_name] = self.state[self.history_name]
        self.llm_history_file.write_text(
            json.dumps(self.state[self.previous_chats_name])
        )
        self.state.dirty(self.previous_chats_name)

    def load_chat_from_history(self, name):
        self.state[self.history_name] = self.state[self.previous_chats_name][name]

    def remove_chat_from_history(self, name):
        self.state[self.previous_chats_name].pop(name)
        self.llm_history_file.write_text(
            json.dumps(self.state[self.previous_chats_name])
        )
        self.state.dirty(self.previous_chats_name)

    def process_prompt(self, prompt=None):
        if self.llm_client is None:
            msg = "LLM client is not initialized"
            raise ValueError(msg)

        if prompt is not None:
            self._set(self.prompt_name, prompt)

        if not self.prompt:
            return

        msg = self.prompt
        self._set(self.prompt_name, "")
        self._set(self.is_recording_name, False)

        if msg == "clear":
            self._set(self.history_name, [])
            self._set(self.prompt_name, "")
            return

        self.add_message(ProgressType.REQUEST, msg)
        asynchronous.create_task(self.llm_client.process_prompt(msg))

    def on_error(self, msg):
        self._set(self.prompt_name, msg)

    def on_end(self):
        # print("on speech end")
        ...

    def _start_args(self):
        return (
            self.server.trigger_name(self.process_prompt),
            self.server.trigger_name(self.on_error),
            self.server.trigger_name(self.on_end),
        )

    def add_message(self, msg_type, msg):
        if msg_type not in self._active_msg_types:
            return

        self._set(
            self.history_name,
            [
                *self.history,
                {
                    "text": msg,
                    **(
                        {"html": markdown_to_html(msg)}
                        if msg_type == ProgressType.LLM_RESPONSE
                        else {}
                    ),
                    **msg_type.style,
                },
            ],
        )

    def _on_recording_change(self, **_):
        if self.is_recording:
            self.server.js_call("speech_recognition", "start", *self._start_args())
        else:
            self.server.js_call("speech_recognition", "stop")


class VueChat(ChatLogic, v4.VCard):
    def __init__(
        self, enabled_message_types=None, llm_client=None, app_name="default", **kwargs
    ):
        self._setup_chat(enabled_message_types, llm_client, app_name)

        kwargs.setdefault("variant", "outlined")
        kwargs.setdefault("classes", "bg-white")
        kwargs.setdefault("style", (BOTTOM_RIGHT.format(self.collapse_name),))
        kwargs.setdefault("variant", "outlined")

        super().__init__(**kwargs)
        if self.server:
            self.server.enable_module(module)

        self._setup_state()

        with self:
            client.ClientStateChange(
                value=self.history_name,
                change=f"utils.get('document').querySelector('#{self.bottom_id}').scrollIntoView()",
            )

            v4.VIconBtn(
                v_if=(self.collapse_name, True),
                icon="mdi-chat-processing-outline",
                v_tooltip="'Open chat'",
                click=f"{self.collapse_name} = false",
            )
            with v4.Template(v_else=True):
                with v4.VCardTitle():
                    with v4.VRow(dense=True, classes="align-center") as line:
                        line.add_child("Interactive chat")
                        v4.VSpacer()

                        v4.VIconBtn(
                            icon="mdi-account-question",
                            v_tooltip="'Show replay buttons'",
                            click=f"{self.can_reexecute_name} = !{self.can_reexecute_name}",
                        )
                        with v4.VMenu():
                            with v4.Template(v_slot_activator="{ props }"):
                                v4.VIconBtn(
                                    icon="mdi-head-sync-outline",
                                    v_tooltip="'Saved chats'",
                                    v_bind="props",
                                )
                            with v4.VList(density="compact"):
                                with v4.VListItem(
                                    v_for=f"content, key in {self.previous_chats_name}",
                                    key="key",
                                ):
                                    v4.VListItemTitle(
                                        "{{ key }}",
                                        click=(self.load_chat_from_history, "[key]"),
                                    )
                                    with v4.Template(v_slot_append=True):
                                        v4.VIconBtn(
                                            icon="mdi-delete-forever-outline",
                                            v_tooltip="'Delete'",
                                            classes="ml-4",
                                            click=(
                                                self.remove_chat_from_history,
                                                "[key]",
                                            ),
                                        )

                        v4.VIconBtn(
                            icon="mdi-content-save-outline",
                            v_tooltip="'Save chat'",
                            click=self.save,
                        )
                        v4.VIconBtn(
                            icon="mdi-trash-can-outline",
                            v_tooltip="'Clear chat'",
                            click=f"{self.history_name} = []",
                        )
                        v4.VIconBtn(
                            icon="mdi-close",
                            v_tooltip="'Close'",
                            click=f"{self.collapse_name} = true",
                        )
                        v4.VDivider()
                with v4.VCardText(
                    style="overflow-y:auto;max-height: calc(100% - 6.5rem);",
                    classes="pb-0",
                    v_show=f"{self.history_name}.length",
                ):
                    v4.VSpacer()
                    with v4.VAlert(
                        v_for=f"entry, idx in {self.history_name}",
                        key="idx",
                        icon=("entry.icon",),
                        text=("entry.html ? undefined : entry.text",),
                        color=("`var(--trame-llm-${entry.tone})`",),
                        border=("entry.side",),
                        classes=("entry.side === 'start' ? 'mb-1 mr-2' : 'mb-1 ml-2'",),
                        density="compact",
                    ):
                        html.Div(
                            v_if="entry.html",
                            v_html="entry.html",
                            classes="trame-llm-markdown",
                        )
                        with v4.Template(
                            v_slot_append=True,
                            v_if=f"{self.can_reexecute_name} && entry.can_replay",
                        ):
                            v4.VIconBtn(
                                icon="mdi-play",
                                v_tooltip="'Replay'",
                                density="compact",
                                variant="outlined",
                                size="small",
                                click=(self.process_prompt, "[entry.text]"),
                            )

                    html.Div(id=self.bottom_id)
                with v4.VCardActions():
                    with v4.VTextField(
                        autofocus=True,
                        v_model=(self.prompt_name, ""),
                        variant="outlined",
                        hide_details=True,
                        density="compact",
                        v_on_keypress_enter=self.process_prompt,
                        color=(f"{self.is_recording_name} ? 'red' : null",),
                        placeholder=(
                            f"{self.is_recording_name} ? '🎤 Recording...' : `Type your request ${{ trame_speech_allowed ? 'or click the mic': ''}}...`",
                        ),
                    ):
                        with v4.Template(v_slot_prepend_inner=True):
                            v4.VIconBtn(
                                v_if="trame_speech_allowed",
                                icon="mdi-microphone",
                                size="small",
                                color=(
                                    f"{self.is_recording_name} ? 'red' : undefined",
                                ),
                                v_tooltip=f"{self.is_recording_name} ? 'Stop recording' : 'Record'",
                                click=f"{self.is_recording_name} = !{self.is_recording_name}",
                            )
                        with v4.Template(v_slot_append_inner=True):
                            v4.VIconBtn(
                                icon="mdi-chat-question-outline",
                                size="small",
                                v_tooltip="'Send'",
                                click=self.process_prompt,
                            )


class ReactChat(ChatLogic, AbstractElement):
    """Chat panel for ``client_type="react"`` servers (``trame-llm-chat`` component)."""

    def __init__(
        self,
        enabled_message_types=None,
        llm_client=None,
        app_name="default",
        title="Interactive chat",
        **kwargs,
    ):
        self._setup_chat(enabled_message_types, llm_client, app_name)
        super().__init__("trame-llm-chat", **kwargs)
        if self.server:
            self.server.enable_module(module)

        self.state.setdefault(self.collapse_name, True)
        self.state.setdefault(self.prompt_name, "")
        self.state.setdefault("trame_speech_allowed", False)
        self._setup_state()

        self.props += [
            "title",
            "history",
            "prompt",
            "collapsed",
            ("can_reexecute", "canReexecute"),
            ("previous_chats", "previousChats"),
            ("is_recording", "isRecording"),
            ("speech_allowed", "speechAllowed"),
        ]
        self.events += [
            ("on_prompt_change", "onPromptChange"),
            ("on_submit", "onSubmit"),
            ("on_replay", "onReplay"),
            ("on_collapsed_change", "onCollapsedChange"),
            ("on_can_reexecute_change", "onCanReexecuteChange"),
            ("on_recording_change", "onRecordingChange"),
            ("on_save", "onSave"),
            ("on_clear", "onClear"),
            ("on_load_chat", "onLoadChat"),
            ("on_remove_chat", "onRemoveChat"),
        ]

        self.title = title
        self.history = react.Bind(self.history_name)
        self.prompt = react.Bind(self.prompt_name)
        self.collapsed = react.Bind(self.collapse_name)
        self.can_reexecute = react.Bind(self.can_reexecute_name)
        self.previous_chats = react.Bind(self.previous_chats_name)
        self.is_recording = react.Bind(self.is_recording_name)
        self.speech_allowed = react.Bind("trame_speech_allowed")

        self.on_prompt_change = react.Callback(f"{self.prompt_name} = $event")
        self.on_submit = react.Callback(self.process_prompt, "[$event]")
        self.on_replay = react.Callback(self.process_prompt, "[$event]")
        self.on_collapsed_change = react.Callback(f"{self.collapse_name} = $event")
        self.on_can_reexecute_change = react.Callback(
            f"{self.can_reexecute_name} = $event"
        )
        self.on_recording_change = react.Callback(f"{self.is_recording_name} = $event")
        self.on_save = react.Callback(self.save)
        self.on_clear = react.Callback(f"{self.history_name} = []")
        self.on_load_chat = react.Callback(self.load_chat_from_history, "[$event]")
        self.on_remove_chat = react.Callback(self.remove_chat_from_history, "[$event]")


def _client_type(kwargs):
    server = kwargs.get("trame_server")
    if server is None and HTML_CTX.element_stack:
        server = HTML_CTX.element_stack[-1].server
    if server is None:
        server = HTML_CTX._server
    return getattr(server, "client_type", "vue3")


class Chat:
    """Chat panel driving an LLMClient; renders with Vuetify or React
    depending on the server's ``client_type``."""

    def __new__(cls, *args, **kwargs):
        impl = ReactChat if _client_type(kwargs) == "react" else VueChat
        return impl(*args, **kwargs)


MODEL_PICKER_FIELDS = (
    "info",
    "models",
    "open",
    "provider",
    "model",
    "base_url",
    "api_key",
)


class ModelPickerLogic:
    """State and LLMClient handling shared by the Vue and React model pickers.

    The form fields live in trame state so both clients share this logic. API
    keys only travel from the browser to the server: the form's key field is
    cleared once applied, and ``info`` reports whether a key is set, never
    the key itself.
    """

    _instance_count = 0

    def _setup_names(self, llm_client):
        ModelPickerLogic._instance_count += 1
        prefix = f"trame_llm_models_{ModelPickerLogic._instance_count}"
        self._names = {k: f"{prefix}_{k}" for k in MODEL_PICKER_FIELDS}
        self._llm_client = llm_client

    @property
    def llm_client(self):
        return self._llm_client

    def name(self, field):
        return self._names[field]

    def _setup_picker(self):
        state = self.state
        state.setdefault(self.name("info"), {"providers": [], "label": ""})
        state.setdefault(self.name("models"), [])
        state.setdefault(self.name("open"), False)
        for field in ("provider", "model", "base_url", "api_key"):
            state.setdefault(self.name(field), "")
        state.change(self.name("open"))(self._on_open)
        state.change(self.name("provider"))(self._on_provider)

        if self.server.running:
            asynchronous.create_task(self._ready())
        else:
            self.ctrl.on_server_ready.add_task(self._ready)

    async def _ready(self, **_):
        await self.llm_client.initialize()
        self.refresh()

    def refresh(self):
        config = self.llm_client.config
        info = config.info()
        active = config.active_provider
        info["label"] = config.model
        info["provider_name"] = active.name if active else config.provider
        info["error"] = self.llm_client.connection_error
        with self.state:
            self.state[self.name("info")] = info

    async def _on_open(self, **_):
        if not self.state[self.name("open")]:
            return
        with self.state:
            self.state[self.name("provider")] = self.llm_client.config.provider
            self.state[self.name("api_key")] = ""
        await self._on_provider()

    async def _on_provider(self, **_):
        config = self.llm_client.config
        provider_id = self.state[self.name("provider")]
        target = config.providers.get(provider_id)
        if target is None:
            return
        models = await self.llm_client.list_models(provider_id)
        with self.state:
            self.state[self.name("models")] = models
            self.state[self.name("model")] = (
                config.model
                if provider_id == config.provider
                else _preferred_model(target, models)
            )
            self.state[self.name("base_url")] = target.base_url or ""

    def apply(self):
        state = self.state
        self.llm_client.select(
            provider=state[self.name("provider")] or None,
            model=state[self.name("model")] or None,
            api_key=state[self.name("api_key")] or None,
            base_url=state[self.name("base_url")] or None,
        )
        with state:
            state[self.name("api_key")] = ""
            if not self.llm_client.connection_error:
                state[self.name("open")] = False
        self.refresh()


def _preferred_model(provider, models):
    """The provider's last used model, else its default if the server has it,
    else the first model the server lists."""
    if provider.model:
        return provider.model
    if models and provider.default_model not in models:
        return models[0]
    return provider.default_model


class VueModelPicker(ModelPickerLogic, v4.VMenu):
    """Model picker for ``client_type="vue3"``: a chip that opens a form."""

    def __init__(self, llm_client=None, **kwargs):
        self._setup_names(llm_client)
        n = self.name
        selected = f"{n('info')}.providers.find((p) => p.id === {n('provider')})"
        kwargs.setdefault("location", "bottom end")
        super().__init__(
            v_model=(n("open"), False), close_on_content_click=False, **kwargs
        )
        if self.server:
            self.server.enable_module(module)
        self._setup_picker()

        with self:
            with v4.Template(v_slot_activator="{ props }"):
                v4.VChip(
                    v_bind="props",
                    prepend_icon="mdi-brain",
                    text=(f"{n('info')}.label",),
                    color=(f"{n('info')}.error ? 'error' : undefined",),
                    variant="outlined",
                    v_tooltip=f"{n('info')}.error || {n('info')}.provider_name",
                )
            with v4.VCard(width=380, title="Model"):
                with v4.VCardText(classes="d-flex flex-column ga-3"):
                    v4.VSelect(
                        label="Provider",
                        v_model=(n("provider"),),
                        items=(f"{n('info')}.providers",),
                        item_title="name",
                        item_value="id",
                        density="compact",
                        hide_details=True,
                    )
                    v4.VCombobox(
                        label="Model",
                        v_model=(n("model"),),
                        items=(n("models"),),
                        density="compact",
                        hide_details=True,
                    )
                    v4.VTextField(
                        v_if=f"{selected}?.local",
                        label="Base URL",
                        v_model=(n("base_url"),),
                        density="compact",
                        hide_details=True,
                    )
                    v4.VTextField(
                        label="API key",
                        type="password",
                        autocomplete="off",
                        v_model=(n("api_key"),),
                        placeholder=(
                            f"{selected}?.has_key ? 'Set; leave empty to keep it' : 'Not set'",
                        ),
                        persistent_placeholder=True,
                        density="compact",
                        hide_details=True,
                    )
                    v4.VAlert(
                        v_if=f"{n('info')}.error",
                        text=(f"{n('info')}.error",),
                        type="error",
                        density="compact",
                    )
                with v4.VCardActions():
                    v4.VSpacer()
                    v4.VBtn("Cancel", click=f"{n('open')} = false")
                    v4.VBtn("Apply", color="primary", click=self.apply)


class ReactModelPicker(ModelPickerLogic, AbstractElement):
    """Model picker for ``client_type="react"`` (``trame-llm-model-picker``)."""

    def __init__(self, llm_client=None, **kwargs):
        self._setup_names(llm_client)
        super().__init__("trame-llm-model-picker", **kwargs)
        if self.server:
            self.server.enable_module(module)
        self._setup_picker()

        n = self.name
        self.props += [
            "info",
            "models",
            "open",
            "provider",
            "model",
            ("base_url", "baseUrl"),
            ("api_key", "apiKey"),
        ]
        self.events += [
            ("on_open_change", "onOpenChange"),
            ("on_provider_change", "onProviderChange"),
            ("on_model_change", "onModelChange"),
            ("on_base_url_change", "onBaseUrlChange"),
            ("on_api_key_change", "onApiKeyChange"),
            ("on_apply", "onApply"),
        ]
        for field in MODEL_PICKER_FIELDS:
            setattr(self, field, react.Bind(n(field)))

        self.on_open_change = react.Callback(f"{n('open')} = $event")
        self.on_provider_change = react.Callback(f"{n('provider')} = $event")
        self.on_model_change = react.Callback(f"{n('model')} = $event")
        self.on_base_url_change = react.Callback(f"{n('base_url')} = $event")
        self.on_api_key_change = react.Callback(f"{n('api_key')} = $event")
        self.on_apply = react.Callback(self.apply)


class ModelPicker:
    """Provider and model selection for an LLMClient; renders with Vuetify or
    React depending on the server's ``client_type``."""

    def __new__(cls, *args, **kwargs):
        impl = ReactModelPicker if _client_type(kwargs) == "react" else VueModelPicker
        return impl(*args, **kwargs)


MCP_SERVERS_FIELDS = ("servers", "open", "url", "busy")


class McpServersLogic:
    """State and LLMClient handling shared by the Vue and React MCP panels."""

    _instance_count = 0

    def _setup_names(self, llm_client):
        McpServersLogic._instance_count += 1
        prefix = f"trame_llm_mcp_{McpServersLogic._instance_count}"
        self._names = {k: f"{prefix}_{k}" for k in MCP_SERVERS_FIELDS}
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


class VueMcpServers(McpServersLogic, v4.VMenu):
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
            with v4.Template(v_slot_activator="{ props }"):
                v4.VBtn(
                    v_bind="props",
                    icon="mdi-tools",
                    variant="text",
                    v_tooltip="'MCP servers'",
                )
            with v4.VCard(width=440, title="MCP servers"):
                with v4.VCardText(classes="d-flex flex-column ga-3"):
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
                            v4.VBtn(
                                v_if="server.url",
                                icon="mdi-refresh",
                                size="small",
                                variant="text",
                                v_tooltip="'Reconnect'",
                                click=(self.reconnect, "[server.name]"),
                            )
                            v4.VBtn(
                                v_if="server.url",
                                icon="mdi-delete-outline",
                                size="small",
                                variant="text",
                                v_tooltip="'Remove'",
                                click=(self.remove, "[server.name]"),
                            )
                        v4.VAlert(
                            v_if="server.error",
                            text=("server.error",),
                            type="error",
                            density="compact",
                            classes="mt-1",
                        )
                        v4.VCheckbox(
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
                        v4.VTextField(
                            label="Server URL",
                            placeholder="e.g. http://localhost:8765/mcp",
                            persistent_placeholder=True,
                            v_model=(n("url"),),
                            density="compact",
                            hide_details=True,
                            v_on_keypress_enter=self.add,
                        )
                        v4.VBtn(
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
        self.props += list(MCP_SERVERS_FIELDS)
        self.events += [
            ("on_open_change", "onOpenChange"),
            ("on_url_change", "onUrlChange"),
            ("on_add", "onAdd"),
            ("on_reconnect", "onReconnect"),
            ("on_remove", "onRemove"),
            ("on_toggle_tool", "onToggleTool"),
        ]
        for field in MCP_SERVERS_FIELDS:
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
