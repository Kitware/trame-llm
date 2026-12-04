import { mdiDeleteOutline, mdiRefresh, mdiTools } from "@mdi/js";

import { IconButton } from "./Chat.jsx";

export default function McpServers({
  servers = [],
  open = false,
  url = "",
  busy = false,
  onOpenChange,
  onUrlChange,
  onAdd,
  onReconnect,
  onRemove,
  onToggleTool,
}) {
  return (
    <div className="tlm-root">
      <IconButton path={mdiTools} title="MCP servers" active={open} onClick={() => onOpenChange?.(!open)} />
      {open ? (
        <div className="tlm-panel tlm-panel--wide">
          <div className="tlm-title">MCP servers</div>
          {servers.length === 0 ? <div className="tlm-muted">No servers yet</div> : null}
          {servers.map((server) => (
            <div key={server.name} className="tlm-server">
              <div className="tlm-server-head">
                <div className="tlm-server-name">
                  <div>{server.name}</div>
                  <div className="tlm-muted">{server.url || "In this app"}</div>
                </div>
                {server.url ? (
                  <>
                    <IconButton path={mdiRefresh} title="Reconnect" onClick={() => onReconnect?.(server.name)} />
                    <IconButton path={mdiDeleteOutline} title="Remove" onClick={() => onRemove?.(server.name)} />
                  </>
                ) : null}
              </div>
              {server.error ? <div className="tlm-error">{server.error}</div> : null}
              {server.tools.map((tool) => (
                <label key={tool.name} className="tlm-tool" title={tool.description}>
                  <input
                    type="checkbox"
                    checked={tool.enabled}
                    onChange={(e) => onToggleTool?.({ name: tool.name, enabled: e.target.checked })}
                  />
                  {tool.name}
                </label>
              ))}
            </div>
          ))}
          <div className="tlm-add">
            <label className="tlm-field">
              <span>Server URL</span>
              <input
                value={url}
                placeholder="e.g. http://localhost:8765/mcp"
                onChange={(e) => onUrlChange?.(e.target.value)}
                onKeyDown={(e) => (e.key === "Enter" ? onAdd?.() : null)}
              />
            </label>
            <button type="button" className="tlm-btn tlm-btn--primary" disabled={busy || !url.trim()} onClick={() => onAdd?.()}>
              {busy ? "Adding" : "Add"}
            </button>
          </div>
        </div>
      ) : null}
    </div>
  );
}
