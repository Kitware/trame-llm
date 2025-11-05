from trame_common.exec import asynchronous

from trame.widgets import client, html
from trame.widgets import vuetify3 as v3
from trame_llm.core import ProgressType

from .. import module

__all__ = [
    "Chat",
]

BOTTOM_RIGHT = "`z-index:1000;position:absolute;bottom:1rem;right:1rem;${{ {} ? '':'width: 33vw;height:calc(100% - 2rem);'}}`"


# Expose your vue component(s)
class Chat(v3.VCard):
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
    def is_recording_name(self):
        return f"{self._prefix}_recording"

    @property
    def is_recording(self):
        return self.state[self.is_recording_name]

    @is_recording.setter
    def is_recording(self, value):
        with self.state:
            self.state[self.is_recording_name] = value

    @property
    def bottom_id(self):
        return f"{self._prefix}_bottom"

    @property
    def prompt(self):
        return self.state[self.prompt_name]

    @prompt.setter
    def prompt(self, value):
        with self.state:
            self.state[self.prompt_name] = value

    @property
    def history(self):
        return self.state[self.history_name]

    @history.setter
    def history(self, value):
        with self.state:
            self.state[self.history_name] = value

    @property
    def llm_client(self):
        return self._llm_client

    @llm_client.setter
    def llm_client(self, value):
        self._llm_client = value

    def __init__(self, enabled_message_types=None, llm_client=None, **kwargs):
        Chat._instance_count += 1
        self._llm_client = llm_client
        self._prefix = f"trame_llm_chat_{Chat._instance_count}"
        self._active_msg_types = (
            set(ProgressType)
            if enabled_message_types is None
            else set(enabled_message_types)
        )

        kwargs.setdefault("variant", "outlined")
        kwargs.setdefault("classes", "bg-white")
        kwargs.setdefault("style", (BOTTOM_RIGHT.format(self.collapse_name),))
        kwargs.setdefault("variant", "outlined")

        if self.llm_client:
            self.llm_client.set_progress_handler(self._on_progress)

        super().__init__(**kwargs)
        if self.server:
            self.server.enable_module(module)

        self.state.setdefault(self.history_name, [])
        self.state.setdefault(self.is_recording_name, False)

        self.state.change(self.is_recording_name)(self._on_recording_change)

        if self.llm_client:
            if self.server.running:
                asynchronous.create_task(self.llm_client.initialize())
            else:
                self.ctrl.on_server_ready.add_task(self.llm_client.initialize)

        with self:
            client.ClientStateChange(
                value=self.history_name,
                change=f"utils.get('document').querySelector('#{self.bottom_id}').scrollIntoView()",
            )

            v3.VIconBtn(
                v_if=(self.collapse_name, True),
                icon="mdi-chat-processing-outline",
                click=f"{self.collapse_name} = false",
            )
            with v3.Template(v_else=True):
                with v3.VCardTitle():
                    with v3.VRow(dense=True, classes="align-center") as line:
                        line.add_child("Interactive chat")
                        v3.VSpacer()
                        v3.VIconBtn(
                            icon="mdi-trash-can-outline",
                            click=f"{self.history_name} = []",
                        )
                        v3.VIconBtn(
                            icon="mdi-close",
                            click=f"{self.collapse_name} = true",
                        )
                        v3.VDivider()
                with v3.VCardText(
                    style="overflow-y:auto;max-height: calc(100% - 6.5rem);",
                    classes="pb-0",
                    v_show=f"{self.history_name}.length",
                ):
                    v3.VSpacer()
                    v3.VAlert(
                        v_for=f"entry, idx in {self.history_name}",
                        key="idx",
                        v_bind="entry",
                        density="compact",
                    )
                    html.Div(id=self.bottom_id)
                with v3.VCardActions():
                    v3.VTextField(
                        autofocus=True,
                        v_model=(self.prompt_name, ""),
                        variant="outlined",
                        hide_details=True,
                        density="compact",
                        v_on_keypress_enter=self.process_prompt,
                        append_inner_icon="mdi-chat-question-outline",
                        prepend_inner_icon=(
                            "trame_speech_allowed ? 'mdi-microphone' : false",
                        ),
                        color=(f"{self.is_recording_name} ? 'red' : null",),
                        click_prependInner=f"{self.is_recording_name} = !{self.is_recording_name}",
                        click_appendInner=self.process_prompt,
                        placeholder=(
                            f"{self.is_recording_name} ? '🎤 Recording...' : `Type your request ${{ trame_speech_allowed ? 'or click the mic': ''}}...`",
                        ),
                    )

    @property
    def enabled_message_types(self):
        return self._active_msg_types

    @enabled_message_types.setter
    def enabled_message_types(self, value):
        self._active_msg_types = set(value)

    def process_prompt(self, prompt=None):
        if self.llm_client is None:
            msg = "LLM client is not initialized"
            raise ValueError(msg)

        if prompt is not None:
            self.prompt = prompt

        if not self.prompt:
            return

        msg = self.prompt
        self.prompt = ""
        self.is_recording = False

        if msg == "clear":
            self.history = []
            self.prompt = ""
            return

        self._on_progress(ProgressType.REQUEST, msg)
        asynchronous.create_task(self.llm_client.process_prompt(msg))

    def on_error(self, msg):
        self.prompt = msg

    def on_end(self):
        # print("on speech end")
        ...

    def _start_args(self):
        return (
            self.server.trigger_name(self.process_prompt),
            self.server.trigger_name(self.on_error),
            self.server.trigger_name(self.on_end),
        )

    def _on_progress(self, msg_type, msg):
        # print("progress", msg_type, msg)
        if msg_type not in self._active_msg_types:
            return

        self.history = [
            *self.history,
            {
                "text": msg,
                **msg_type.style,
            },
        ]

    def _on_recording_change(self, **_):
        if self.is_recording:
            self.server.js_call("speech_recognition", "start", *self._start_args())
        else:
            self.server.js_call("speech_recognition", "stop")
