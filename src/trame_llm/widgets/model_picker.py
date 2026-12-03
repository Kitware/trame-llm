from trame_client.widgets.core import AbstractElement
from trame_common.exec import asynchronous

from trame.widgets import react
from trame.widgets import vuetify3 as v3

from .. import module
from .llm import _client_type

__all__ = [
    "ModelPicker",
    "ReactModelPicker",
    "VueModelPicker",
]

FIELDS = ("info", "models", "open", "provider", "model", "base_url", "api_key")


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
        self._names = {k: f"{prefix}_{k}" for k in FIELDS}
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


class VueModelPicker(ModelPickerLogic, v3.VMenu):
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
            with v3.Template(v_slot_activator="{ props }"):
                v3.VChip(
                    v_bind="props",
                    prepend_icon="mdi-brain",
                    text=(f"{n('info')}.label",),
                    color=(f"{n('info')}.error ? 'error' : undefined",),
                    variant="outlined",
                    v_tooltip=f"{n('info')}.error || {n('info')}.provider_name",
                )
            with v3.VCard(width=380, title="Model"):
                with v3.VCardText(classes="d-flex flex-column ga-3"):
                    v3.VSelect(
                        label="Provider",
                        v_model=(n("provider"),),
                        items=(f"{n('info')}.providers",),
                        item_title="name",
                        item_value="id",
                        density="compact",
                        hide_details=True,
                    )
                    v3.VCombobox(
                        label="Model",
                        v_model=(n("model"),),
                        items=(n("models"),),
                        density="compact",
                        hide_details=True,
                    )
                    v3.VTextField(
                        v_if=f"{selected}?.local",
                        label="Base URL",
                        v_model=(n("base_url"),),
                        density="compact",
                        hide_details=True,
                    )
                    v3.VTextField(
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
                    v3.VAlert(
                        v_if=f"{n('info')}.error",
                        text=(f"{n('info')}.error",),
                        type="error",
                        density="compact",
                    )
                with v3.VCardActions():
                    v3.VSpacer()
                    v3.VBtn("Cancel", click=f"{n('open')} = false")
                    v3.VBtn("Apply", color="primary", click=self.apply)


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
        for field in FIELDS:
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
