import time
from datetime import datetime
from functools import partial
from pathlib import Path

from trame_client.widgets.core import HTML_CTX, AbstractElement
from trame_common.exec import asynchronous
from trame_vuetify.module import v3_lab

from trame.widgets import client, html, react
from trame.widgets import vuetify3 as v3
from trame_llm.conversations import Conversation, ConversationStore
from trame_llm.core import ProgressType
from trame_llm.render import markdown_to_html

from .. import module

__all__ = [
    "Chat",
    "ReactChat",
    "VueChat",
]

BOTTOM_RIGHT = "`z-index:1000;position:absolute;bottom:1rem;right:1rem;${{ {} ? '':'width: 33vw;height:calc(100% - 2rem);'}}`"


class ChatLogic:
    """State and LLM handling shared by the Vue and React chat widgets.

    The chat keeps several conversations. Each has its own model history, so
    a reply always lands in the conversation that asked, even after the user
    has switched to another one. Conversations are saved after every turn.
    """

    _instance_count = 0

    def _name(self, key):
        return f"{self._prefix}_{key}"

    @property
    def collapse_name(self):
        return self._name("collapsed")

    @property
    def history_name(self):
        return self._name("history")

    @property
    def prompt_name(self):
        return self._name("prompt")

    @property
    def conversations_name(self):
        return self._name("conversations")

    @property
    def current_name(self):
        return self._name("current")

    @property
    def can_reexecute_name(self):
        return self._name("reexecute")

    @property
    def is_recording_name(self):
        return self._name("recording")

    @property
    def bottom_id(self):
        return self._name("bottom")

    @property
    def is_recording(self):
        return self.state[self.is_recording_name]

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

    @llm_client.setter
    def llm_client(self, value):
        self._llm_client = value

    @property
    def conversations(self):
        """All conversations, pinned first, then most recently updated."""
        return sorted(
            self._conversations.values(),
            key=lambda c: (not c.pinned, -c.updated),
        )

    @property
    def current(self):
        return self._conversations.get(self._current_id)

    def _setup_chat(
        self, enabled_message_types, llm_client, app_name, conversations_dir
    ):
        ChatLogic._instance_count += 1
        self._app_name = app_name
        self._llm_client = llm_client
        self._prefix = f"trame_llm_chat_{ChatLogic._instance_count}"
        self._active_msg_types = (
            set(ProgressType)
            if enabled_message_types is None
            else set(enabled_message_types)
        )
        if conversations_dir is None:
            conversations_dir = Path("~/.trame-llm/conversations") / app_name
        self._store = ConversationStore(conversations_dir or None)
        self._conversations = {c.id: c for c in self._store.load()}
        self._current_id = None

        if self.llm_client:
            self.llm_client.set_progress_handler(self.add_message)

    def _setup_state(self):
        self.state.setdefault(self.history_name, [])
        self.state.setdefault(self.conversations_name, [])
        self.state.setdefault(self.current_name, None)
        self.state.setdefault(self.is_recording_name, False)
        self.state.setdefault(self.can_reexecute_name, False)
        for key in ("menu", "editing", "rename"):
            self.state.setdefault(self._name(key), None)

        self.state.change(self.is_recording_name)(self._on_recording_change)

        recent = self.conversations
        if recent:
            self.select_conversation(recent[0].id)
        else:
            self.new_conversation()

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

    def _publish(self):
        with self.state:
            self.state[self.history_name] = list(self.current.entries)
            self.state[self.current_name] = self._current_id
            self.state[self.conversations_name] = [
                {
                    **c.summary(),
                    "updated_text": datetime.fromtimestamp(c.updated).strftime(
                        "%a %d %b, %H:%M"
                    ),
                }
                for c in self.conversations
            ]

    def new_conversation(self, title=None):
        """Start a conversation, reusing the current one while it is empty."""
        conversation = self.current
        if conversation is None or conversation.entries or conversation.busy:
            conversation = Conversation()
            self._conversations[conversation.id] = conversation
        if title:
            conversation.title = title
        self._current_id = conversation.id
        self._publish()
        return conversation

    def select_conversation(self, conversation_id):
        if conversation_id in self._conversations:
            self._current_id = conversation_id
            self.current.unseen = False
            self._set(self._name("menu"), False)
            self._publish()

    def rename_conversation(self, conversation_id, title):
        self._set(self._name("editing"), None)
        conversation = self._conversations.get(conversation_id)
        if conversation and (title := " ".join((title or "").split())):
            conversation.title = title
            self._save(conversation)
            self._publish()

    def pin_conversation(self, conversation_id, pinned):
        conversation = self._conversations.get(conversation_id)
        if conversation:
            conversation.pinned = bool(pinned)
            self._save(conversation)
            self._publish()

    def delete_conversation(self, conversation_id):
        if self._conversations.pop(conversation_id, None) is None:
            return
        self._store.delete(conversation_id)
        if conversation_id == self._current_id:
            recent = self.conversations
            self._current_id = recent[0].id if recent else None
            if self._current_id is None:
                self.new_conversation()
                return
        self._publish()

    def _save(self, conversation):
        if conversation.entries and conversation.id in self._conversations:
            self._store.save(conversation)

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
            self.new_conversation()
            return

        conversation = self.current
        conversation.title_from(msg)
        conversation.busy = True
        self.add_message(ProgressType.REQUEST, msg, conversation)
        asynchronous.create_task(self._answer(conversation, msg))

    async def _answer(self, conversation, msg):
        try:
            await self.llm_client.process_prompt(
                msg,
                messages=conversation.messages,
                progress=partial(self.add_message, conversation=conversation),
            )
        finally:
            conversation.busy = False
            self._save(conversation)
            self._publish()

    def on_error(self, msg):
        self._set(self.prompt_name, msg)

    def on_end(self): ...

    def _start_args(self):
        return (
            self.server.trigger_name(self.process_prompt),
            self.server.trigger_name(self.on_error),
            self.server.trigger_name(self.on_end),
        )

    def add_message(self, msg_type, msg, conversation=None):
        """Show a message in a conversation, the current one by default."""
        if msg_type not in self._active_msg_types:
            return
        conversation = conversation or self.current
        conversation.entries.append(
            {
                "text": msg,
                **(
                    {"html": markdown_to_html(msg)}
                    if msg_type == ProgressType.LLM_RESPONSE
                    else {}
                ),
                **msg_type.style,
            }
        )
        conversation.updated = time.time()
        if conversation.id != self._current_id:
            conversation.unseen = True
        self._publish()

    def _on_recording_change(self, **_):
        if self.is_recording:
            self.server.js_call("speech_recognition", "start", *self._start_args())
        else:
            self.server.js_call("speech_recognition", "stop")


class VueChat(ChatLogic, v3.VCard):
    def __init__(
        self,
        enabled_message_types=None,
        llm_client=None,
        app_name="default",
        conversations_dir=None,
        **kwargs,
    ):
        self._setup_chat(enabled_message_types, llm_client, app_name, conversations_dir)

        kwargs.setdefault("variant", "outlined")
        kwargs.setdefault("classes", "bg-white")
        kwargs.setdefault("style", (BOTTOM_RIGHT.format(self.collapse_name),))
        kwargs.setdefault("variant", "outlined")

        super().__init__(**kwargs)
        if self.server:
            self.server.enable_module(v3_lab)
            self.server.enable_module(module)

        self._setup_state()

        with self:
            client.ClientStateChange(
                value=self.history_name,
                change=f"utils.get('document').querySelector('#{self.bottom_id}').scrollIntoView()",
            )

            v3.VIconBtn(
                v_if=(self.collapse_name, True),
                icon="mdi-chat-processing-outline",
                v_tooltip="'Open chat'",
                click=f"{self.collapse_name} = false",
            )
            with v3.Template(v_else=True):
                with v3.VCardTitle():
                    with v3.VRow(dense=True, classes="align-center") as line:
                        line.add_child("Interactive chat")
                        v3.VSpacer()

                        v3.VIconBtn(
                            icon="mdi-account-question",
                            v_tooltip="'Show replay buttons'",
                            click=f"{self.can_reexecute_name} = !{self.can_reexecute_name}",
                        )
                        with v3.VMenu(
                            v_model=(self._name("menu"), False),
                            close_on_content_click=False,
                        ):
                            with v3.Template(v_slot_activator="{ props }"):
                                v3.VIconBtn(
                                    icon="mdi-forum-outline",
                                    v_tooltip="'Conversations'",
                                    v_bind="props",
                                )
                            with v3.VList(density="compact", width=380, max_height=440):
                                with v3.VListItem(
                                    v_for=f"c in {self.conversations_name}",
                                    key="c.id",
                                    active=(f"c.id === {self.current_name}",),
                                ):
                                    with v3.Template(v_slot_prepend=True):
                                        v3.VProgressCircular(
                                            v_if="c.busy",
                                            indeterminate=True,
                                            size=16,
                                            width=2,
                                            classes="mr-3",
                                        )
                                        v3.VBadge(
                                            v_else_if="c.unseen",
                                            dot=True,
                                            inline=True,
                                            color="primary",
                                            classes="mr-3",
                                        )
                                    v3.VTextField(
                                        v_if=f"{self._name('editing')} === c.id",
                                        v_model=(self._name("rename"),),
                                        density="compact",
                                        hide_details=True,
                                        autofocus=True,
                                        v_on_keydown_enter=(
                                            self.rename_conversation,
                                            f"[c.id, {self._name('rename')}]",
                                        ),
                                        blur=f"{self._name('editing')} = null",
                                    )
                                    v3.VListItemTitle(
                                        "{{ c.title }}",
                                        v_else=True,
                                        style="cursor: pointer",
                                        click=(self.select_conversation, "[c.id]"),
                                    )
                                    v3.VListItemSubtitle(
                                        "{{ c.busy ? 'Answering...' : c.updated_text }}"
                                    )
                                    with v3.Template(v_slot_append=True):
                                        v3.VIconBtn(
                                            icon=(
                                                "c.pinned ? 'mdi-pin' : 'mdi-pin-outline'",
                                            ),
                                            v_tooltip="c.pinned ? 'Unpin' : 'Pin'",
                                            size="small",
                                            click=(
                                                self.pin_conversation,
                                                "[c.id, !c.pinned]",
                                            ),
                                        )
                                        v3.VIconBtn(
                                            icon="mdi-pencil-outline",
                                            v_tooltip="'Rename'",
                                            size="small",
                                            click=(
                                                f"{self._name('editing')} = c.id;"
                                                f" {self._name('rename')} = c.title"
                                            ),
                                        )
                                        v3.VIconBtn(
                                            icon="mdi-delete-forever-outline",
                                            v_tooltip="'Delete'",
                                            size="small",
                                            click=(self.delete_conversation, "[c.id]"),
                                        )

                        v3.VIconBtn(
                            icon="mdi-chat-plus-outline",
                            v_tooltip="'New conversation'",
                            click=self.new_conversation,
                        )
                        v3.VIconBtn(
                            icon="mdi-close",
                            v_tooltip="'Close'",
                            click=f"{self.collapse_name} = true",
                        )
                        v3.VDivider()
                with v3.VCardText(
                    style="overflow-y:auto;max-height: calc(100% - 6.5rem);",
                    classes="pb-0",
                    v_show=f"{self.history_name}.length",
                ):
                    v3.VSpacer()
                    with v3.VAlert(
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
                        with v3.Template(
                            v_slot_append=True,
                            v_if=f"{self.can_reexecute_name} && entry.can_replay",
                        ):
                            v3.VIconBtn(
                                icon="mdi-play",
                                v_tooltip="'Replay'",
                                density="compact",
                                variant="outlined",
                                size="small",
                                click=(self.process_prompt, "[entry.text]"),
                            )

                    html.Div(id=self.bottom_id)
                with v3.VCardActions():
                    with v3.VTextField(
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
                        with v3.Template(v_slot_prepend_inner=True):
                            v3.VIconBtn(
                                v_if="trame_speech_allowed",
                                icon="mdi-microphone",
                                size="small",
                                color=(
                                    f"{self.is_recording_name} ? 'red' : undefined",
                                ),
                                v_tooltip=f"{self.is_recording_name} ? 'Stop recording' : 'Record'",
                                click=f"{self.is_recording_name} = !{self.is_recording_name}",
                            )
                        with v3.Template(v_slot_append_inner=True):
                            v3.VIconBtn(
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
        conversations_dir=None,
        **kwargs,
    ):
        self._setup_chat(enabled_message_types, llm_client, app_name, conversations_dir)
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
            "conversations",
            "current",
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
            ("on_new_conversation", "onNewConversation"),
            ("on_select_conversation", "onSelectConversation"),
            ("on_rename_conversation", "onRenameConversation"),
            ("on_pin_conversation", "onPinConversation"),
            ("on_delete_conversation", "onDeleteConversation"),
        ]

        self.title = title
        self.history = react.Bind(self.history_name)
        self.prompt = react.Bind(self.prompt_name)
        self.collapsed = react.Bind(self.collapse_name)
        self.can_reexecute = react.Bind(self.can_reexecute_name)
        self.conversations = react.Bind(self.conversations_name)
        self.current = react.Bind(self.current_name)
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
        self.on_new_conversation = react.Callback(self.new_conversation)
        self.on_select_conversation = react.Callback(
            self.select_conversation, "[$event]"
        )
        self.on_rename_conversation = react.Callback(
            self.rename_conversation, "[$event.id, $event.title]"
        )
        self.on_pin_conversation = react.Callback(
            self.pin_conversation, "[$event.id, $event.pinned]"
        )
        self.on_delete_conversation = react.Callback(
            self.delete_conversation, "[$event]"
        )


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
