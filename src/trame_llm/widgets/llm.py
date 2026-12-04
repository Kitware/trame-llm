import time
from datetime import datetime
from functools import partial
from pathlib import Path
from types import SimpleNamespace

from trame_client.widgets.core import HTML_CTX, AbstractElement
from trame_common.exec import asynchronous

from trame.widgets import client, html, react
from trame_llm.conversations import Conversation, ConversationStore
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


def group_steps(entries, running=False):
    """Fold each turn's intermediate messages (progress notes, tool calls and
    their results) into one block for display. The request, the reply and
    errors stay as they are."""
    blocks, steps = [], None
    for entry in entries:
        if not entry.get("step"):
            if entry.get("tone") == "user":
                steps = None
            blocks.append(entry)
            continue
        if steps is None:
            steps = {"steps": [], "tools": [], "error": False}
            blocks.append(steps)
        steps["steps"].append(entry)
        text = entry.get("text") or ""
        if text.startswith("Calling: "):
            steps["tools"].append(text.removeprefix("Calling: "))
        steps["error"] = steps["error"] or entry.get("tone") == "error"

    for block in blocks:
        if "steps" in block:
            count = len(block["steps"])
            tools = ", ".join(dict.fromkeys(block["tools"]))
            block["label"] = f"{count} step{'' if count == 1 else 's'}" + (
                f": {tools}" if tools else ""
            )
    if running and steps is not None:
        steps["running"] = True
    return blocks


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
            self.state[self.history_name] = group_steps(
                self.current.entries, self.current.busy
            )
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


class VueChat(ChatLogic, v4.VCard):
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
                        with v4.VMenu(
                            v_model=(self._name("menu"), False),
                            close_on_content_click=False,
                        ):
                            with v4.Template(v_slot_activator="{ props }"):
                                v4.VIconBtn(
                                    icon="mdi-forum-outline",
                                    v_tooltip="'Conversations'",
                                    v_bind="props",
                                )
                            with v4.VList(density="compact", width=380, max_height=440):
                                with v4.VListItem(
                                    v_for=f"c in {self.conversations_name}",
                                    key="c.id",
                                    active=(f"c.id === {self.current_name}",),
                                ):
                                    with v4.Template(v_slot_prepend=True):
                                        v4.VProgressCircular(
                                            v_if="c.busy",
                                            indeterminate=True,
                                            size=16,
                                            width=2,
                                            classes="mr-3",
                                        )
                                        v4.VBadge(
                                            v_else_if="c.unseen",
                                            dot=True,
                                            inline=True,
                                            color="primary",
                                            classes="mr-3",
                                        )
                                    v4.VTextField(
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
                                    v4.VListItemTitle(
                                        "{{ c.title }}",
                                        v_else=True,
                                        style="cursor: pointer",
                                        click=(self.select_conversation, "[c.id]"),
                                    )
                                    v4.VListItemSubtitle(
                                        "{{ c.busy ? 'Answering...' : c.updated_text }}"
                                    )
                                    with v4.Template(v_slot_append=True):
                                        v4.VIconBtn(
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
                                        v4.VIconBtn(
                                            icon="mdi-pencil-outline",
                                            v_tooltip="'Rename'",
                                            size="small",
                                            click=(
                                                f"{self._name('editing')} = c.id;"
                                                f" {self._name('rename')} = c.title"
                                            ),
                                        )
                                        v4.VIconBtn(
                                            icon="mdi-delete-forever-outline",
                                            v_tooltip="'Delete'",
                                            size="small",
                                            click=(self.delete_conversation, "[c.id]"),
                                        )

                        v4.VIconBtn(
                            icon="mdi-chat-plus-outline",
                            v_tooltip="'New conversation'",
                            click=self.new_conversation,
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
                    with v4.Template(
                        v_for=f"(entry, idx) in {self.history_name}", key="idx"
                    ):
                        with v4.VExpansionPanels(
                            v_if="entry.steps",
                            classes="mb-1 ml-2",
                            variant="accordion",
                        ):
                            with v4.VExpansionPanel(
                                classes="trame-llm-steps",
                                color=(
                                    "entry.error ? 'var(--trame-llm-error)' : undefined",
                                ),
                            ):
                                with v4.VExpansionPanelTitle(classes="py-1"):
                                    v4.VIcon(
                                        icon="mdi-format-list-checks",
                                        size="small",
                                        classes="mr-2",
                                    )
                                    html.Span("{{ entry.label }}")
                                    v4.VProgressCircular(
                                        v_if="entry.running",
                                        indeterminate=True,
                                        size=14,
                                        width=2,
                                        classes="ml-2",
                                    )
                                with v4.VExpansionPanelText():
                                    v4.VAlert(
                                        v_for="(step, s) in entry.steps",
                                        key="s",
                                        icon=("step.icon",),
                                        text=("step.text",),
                                        color=("`var(--trame-llm-${step.tone})`",),
                                        density="compact",
                                        classes="mb-1",
                                    )
                        with v4.VAlert(
                            v_else=True,
                            icon=("entry.icon",),
                            text=("entry.html ? undefined : entry.text",),
                            color=("`var(--trame-llm-${entry.tone})`",),
                            border=("entry.side",),
                            classes=(
                                "entry.side === 'start' ? 'mb-1 mr-2' : 'mb-1 ml-2'",
                            ),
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
                    v4.VAlert(
                        v_if=f"{selected}?.kind === 'claude-code'",
                        text="Uses the Claude login on the machine running the app. Sign in once there with: python -m trame_llm.claude_code login",
                        type="info",
                        variant="tonal",
                        density="compact",
                    )
                    v4.VTextField(
                        v_else=True,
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
