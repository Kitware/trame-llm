import { useId } from "react";
import { mdiBrain } from "@mdi/js";

import { Svg } from "./Chat.jsx";

export default function ModelPicker({
  info = { providers: [] },
  models = [],
  open = false,
  provider = "",
  model = "",
  baseUrl = "",
  apiKey = "",
  onOpenChange,
  onProviderChange,
  onModelChange,
  onBaseUrlChange,
  onApiKeyChange,
  onApply,
}) {
  const listId = useId();
  const providers = info.providers ?? [];
  const selected = providers.find((p) => p.id === provider);

  return (
    <div className="tlm-root">
      <button
        type="button"
        className={`tlm-chip${info.error ? " tlm-chip--error" : ""}`}
        title={info.error || info.provider_name}
        onClick={() => onOpenChange?.(!open)}
      >
        <Svg path={mdiBrain} size={16} />
        <span>{info.label || "No model"}</span>
      </button>
      {open ? (
        <div className="tlm-panel">
          <div className="tlm-title">Model</div>
          <label className="tlm-field">
            <span>Provider</span>
            <select value={provider} onChange={(e) => onProviderChange?.(e.target.value)}>
              {providers.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
          </label>
          <label className="tlm-field">
            <span>Model</span>
            <input list={listId} value={model} onChange={(e) => onModelChange?.(e.target.value)} />
            <datalist id={listId}>
              {models.map((m) => (
                <option key={m} value={m} />
              ))}
            </datalist>
          </label>
          {selected?.local ? (
            <label className="tlm-field">
              <span>Base URL</span>
              <input value={baseUrl} onChange={(e) => onBaseUrlChange?.(e.target.value)} />
            </label>
          ) : null}
          {selected?.kind === "claude-code" ? (
            <div className="tlm-note">Uses the Claude login on the machine running the app. Sign in once there with: python -m trame_llm.claude_code login</div>
          ) : (
          <label className="tlm-field">
            <span>API key</span>
            <input
              type="password"
              autoComplete="off"
              value={apiKey}
              placeholder={selected?.has_key ? "Set; leave empty to keep it" : "Not set"}
              onChange={(e) => onApiKeyChange?.(e.target.value)}
            />
          </label>
          )}
          {info.error ? <div className="tlm-error">{info.error}</div> : null}
          <div className="tlm-actions">
            <button type="button" className="tlm-btn" onClick={() => onOpenChange?.(false)}>
              Cancel
            </button>
            <button type="button" className="tlm-btn tlm-btn--primary" onClick={() => onApply?.()}>
              Apply
            </button>
          </div>
        </div>
      ) : null}
    </div>
  );
}
