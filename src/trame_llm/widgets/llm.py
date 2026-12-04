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

__all__ = ["Chat"]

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
