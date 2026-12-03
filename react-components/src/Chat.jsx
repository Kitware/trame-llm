import { useEffect, useRef, useState } from "react";
import {
  mdiAccount,
  mdiAccountQuestion,
  mdiAccountRemove,
  mdiAlert,
  mdiBrain,
  mdiChatProcessingOutline,
  mdiChatQuestionOutline,
  mdiCheck,
  mdiClose,
  mdiCog,
  mdiContentSaveOutline,
  mdiDeleteForeverOutline,
  mdiFlagCheckered,
  mdiHammer,
  mdiHeadSyncOutline,
  mdiMicrophone,
  mdiPlay,
  mdiRefreshAuto,
  mdiSourceBranch,
  mdiTrashCanOutline,
} from "@mdi/js";

const ICONS = {
  "mdi-account": mdiAccount,
  "mdi-account-remove": mdiAccountRemove,
  "mdi-alert": mdiAlert,
  "mdi-brain": mdiBrain,
  "mdi-chat-processing-outline": mdiChatProcessingOutline,
  "mdi-check": mdiCheck,
  "mdi-cog": mdiCog,
  "mdi-flag-checkered": mdiFlagCheckered,
  "mdi-hammer": mdiHammer,
  "mdi-refresh-auto": mdiRefreshAuto,
  "mdi-source-branch": mdiSourceBranch,
};

// Vuetify color names used by trame_llm.core.MSG_STYLES
const COLORS = {
  "blue-lighten-3": "#90caf9",
  "blue-lighten-4": "#bbdefb",
  "blue-lighten-5": "#e3f2fd",
  "purple-lighten-3": "#ce93d8",
  "red-lighten-3": "#ef9a9a",
  "yellow-lighten-3": "#fff59d",
  "green-lighten-3": "#a5d6a7",
  "teal-lighten-3": "#80cbc4",
  "orange-lighten-3": "#ffcc80",
};

function Svg({ path, size = 20, color = "currentColor" }) {
  return (
    <svg viewBox="0 0 24 24" width={size} height={size} aria-hidden="true">
      <path d={path} fill={color} />
    </svg>
  );
}

function IconButton({ path, title, onClick, active, color }) {
  return (
    <button
      type="button"
      className={`tlc-icon-btn${active ? " tlc-icon-btn--active" : ""}`}
      title={title}
      aria-label={title}
      onClick={onClick}
    >
      <Svg path={path} color={color} />
    </button>
  );
}

// Apps can restyle a message kind with a CSS variable named after its color,
// e.g. --tlc-blue-lighten-4.
function messageColor(name) {
  const fallback = COLORS[name] ?? name ?? "#e0e0e0";
  return name && /^[a-z0-9-]+$/.test(name) ? `var(--tlc-${name}, ${fallback})` : fallback;
}

function Message({ entry, canReplay, onReplay }) {
  const color = messageColor(entry.color);
  const end = entry.border === "end";
  return (
    <div
      className="tlc-message"
      style={{
        background: `color-mix(in srgb, ${color} var(--tlc-message-fill, 40%), transparent)`,
        borderLeft: end ? undefined : `4px solid ${color}`,
        borderRight: end ? `4px solid ${color}` : undefined,
        marginLeft: end ? 8 : 0,
        marginRight: end ? 0 : 8,
      }}
    >
      {entry.icon && ICONS[entry.icon] ? (
        <span className="tlc-message-icon">
          <Svg path={ICONS[entry.icon]} size={18} />
        </span>
      ) : null}
      {entry.html ? (
        <div className="tlc-message-text tlc-markdown" dangerouslySetInnerHTML={{ __html: entry.html }} />
      ) : (
        <div className="tlc-message-text">{entry.text}</div>
      )}
      {canReplay && entry.can_replay ? (
        <IconButton path={mdiPlay} title="Replay" onClick={() => onReplay?.(entry.text)} />
      ) : null}
    </div>
  );
}

export default function Chat({
  title = "Interactive chat",
  history = [],
  prompt = "",
  collapsed = true,
  canReexecute = false,
  previousChats = {},
  isRecording = false,
  speechAllowed = false,
  style,
  className,
  onPromptChange,
  onSubmit,
  onReplay,
  onCollapsedChange,
  onCanReexecuteChange,
  onRecordingChange,
  onSave,
  onClear,
  onLoadChat,
  onRemoveChat,
}) {
  const bottomRef = useRef(null);
  const inputRef = useRef(null);
  const [historyOpen, setHistoryOpen] = useState(false);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ block: "end" });
  }, [history, collapsed]);

  useEffect(() => {
    if (!collapsed) inputRef.current?.focus();
  }, [collapsed]);

  if (collapsed) {
    return (
      <div className={["tlc-root tlc-root--collapsed", className].filter(Boolean).join(" ")} style={style}>
        <IconButton
          path={mdiChatProcessingOutline}
          title="Open chat"
          onClick={() => onCollapsedChange?.(false)}
        />
      </div>
    );
  }

  const chats = Object.keys(previousChats ?? {});
  const submit = () => {
    if (prompt?.trim()) onSubmit?.(prompt);
  };

  return (
    <div className={["tlc-root", className].filter(Boolean).join(" ")} style={style}>
      <div className="tlc-header">
        <span className="tlc-title">{title}</span>
        <IconButton
          path={mdiAccountQuestion}
          title="Show replay buttons"
          active={canReexecute}
          onClick={() => onCanReexecuteChange?.(!canReexecute)}
        />
        <div className="tlc-menu-anchor">
          <IconButton
            path={mdiHeadSyncOutline}
            title="Saved chats"
            active={historyOpen}
            onClick={() => setHistoryOpen(!historyOpen)}
          />
          {historyOpen ? (
            <div className="tlc-menu">
              {chats.length === 0 ? <div className="tlc-menu-empty">No saved chats</div> : null}
              {chats.map((name) => (
                <div key={name} className="tlc-menu-item">
                  <span
                    onClick={() => {
                      setHistoryOpen(false);
                      onLoadChat?.(name);
                    }}
                  >
                    {name}
                  </span>
                  <IconButton
                    path={mdiDeleteForeverOutline}
                    title="Delete"
                    onClick={() => onRemoveChat?.(name)}
                  />
                </div>
              ))}
            </div>
          ) : null}
        </div>
        <IconButton path={mdiContentSaveOutline} title="Save chat" onClick={() => onSave?.()} />
        <IconButton path={mdiTrashCanOutline} title="Clear chat" onClick={() => onClear?.()} />
        <IconButton path={mdiClose} title="Close" onClick={() => onCollapsedChange?.(true)} />
      </div>

      <div className="tlc-messages">
        {history.map((entry, i) => (
          <Message key={i} entry={entry} canReplay={canReexecute} onReplay={onReplay} />
        ))}
        <div ref={bottomRef} />
      </div>

      <div className={`tlc-input${isRecording ? " tlc-input--recording" : ""}`}>
        {speechAllowed ? (
          <IconButton
            path={mdiMicrophone}
            title={isRecording ? "Stop recording" : "Record"}
            color={isRecording ? "#e53935" : undefined}
            onClick={() => onRecordingChange?.(!isRecording)}
          />
        ) : null}
        <input
          ref={inputRef}
          value={prompt ?? ""}
          placeholder={
            isRecording
              ? "Recording..."
              : `Type your request${speechAllowed ? " or click the mic" : ""}...`
          }
          onChange={(event) => onPromptChange?.(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !event.shiftKey) {
              event.preventDefault();
              submit();
            }
          }}
        />
        <IconButton path={mdiChatQuestionOutline} title="Send" onClick={submit} />
      </div>
    </div>
  );
}
