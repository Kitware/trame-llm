import { useEffect, useRef, useState } from "react";
import {
  mdiAccount,
  mdiAccountQuestion,
  mdiAccountRemove,
  mdiAlert,
  mdiBrain,
  mdiChatPlusOutline,
  mdiChatProcessingOutline,
  mdiChatQuestionOutline,
  mdiCheck,
  mdiChevronDown,
  mdiChevronRight,
  mdiFormatListChecks,
  mdiClose,
  mdiCog,
  mdiDeleteForeverOutline,
  mdiFlagCheckered,
  mdiForumOutline,
  mdiHammer,
  mdiMicrophone,
  mdiPencilOutline,
  mdiPin,
  mdiPinOutline,
  mdiPlay,
  mdiRefreshAuto,
  mdiSourceBranch,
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

export function Svg({ path, size = 20, color = "currentColor" }) {
  return (
    <svg viewBox="0 0 24 24" width={size} height={size} aria-hidden="true">
      <path d={path} fill={color} />
    </svg>
  );
}

export function IconButton({ path, title, onClick, active, color }) {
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

function Message({ entry, canReplay, onReplay }) {
  const color = `var(--trame-llm-${entry.tone ?? "info"})`;
  const border = `4px solid color-mix(in srgb, ${color}, black 25%)`;
  const end = entry.side === "end";
  return (
    <div
      className="tlc-message"
      style={{
        background: color,
        borderLeft: end ? undefined : border,
        borderRight: end ? border : undefined,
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

function ConversationMenu({ conversations, current, onSelect, onRename, onPin, onDelete }) {
  const [editing, setEditing] = useState(null);
  const [text, setText] = useState("");
  const rename = (id) => {
    onRename?.({ id, title: text });
    setEditing(null);
  };

  return (
    <div className="tlc-menu tlc-menu--conversations">
      {conversations.length === 0 ? <div className="tlc-menu-empty">No conversations yet</div> : null}
      {conversations.map((c) => (
        <div key={c.id} className={`tlc-conv${c.id === current ? " tlc-conv--current" : ""}`}>
          <div className="tlc-conv-text" onClick={() => (editing === c.id ? null : onSelect(c.id))}>
            {editing === c.id ? (
              <input
                autoFocus
                value={text}
                onChange={(e) => setText(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") rename(c.id);
                  if (e.key === "Escape") setEditing(null);
                }}
                onBlur={() => setEditing(null)}
              />
            ) : (
              <div className="tlc-conv-title">
                {c.unseen ? <span className="tlc-conv-dot" /> : null}
                {c.title}
              </div>
            )}
            <div className="tlc-conv-meta">{c.busy ? "Answering..." : c.updated_text}</div>
          </div>
          <IconButton
            path={c.pinned ? mdiPin : mdiPinOutline}
            title={c.pinned ? "Unpin" : "Pin"}
            onClick={() => onPin?.({ id: c.id, pinned: !c.pinned })}
          />
          <IconButton
            path={mdiPencilOutline}
            title="Rename"
            onClick={() => {
              setEditing(c.id);
              setText(c.title);
            }}
          />
          <IconButton path={mdiDeleteForeverOutline} title="Delete" onClick={() => onDelete?.(c.id)} />
        </div>
      ))}
    </div>
  );
}

function Steps({ block }) {
  const [open, setOpen] = useState(false);
  return (
    <div className={`tlc-steps${block.error ? " tlc-steps--error" : ""}`}>
      <button type="button" className="tlc-steps-head" aria-expanded={open} onClick={() => setOpen(!open)}>
        <Svg path={open ? mdiChevronDown : mdiChevronRight} size={18} />
        <Svg path={mdiFormatListChecks} size={16} />
        <span>{block.label}</span>
        {block.running ? <span className="tlc-steps-running">running</span> : null}
      </button>
      {open ? (
        <div className="tlc-steps-body">
          {block.steps.map((entry, i) => (
            <Message key={i} entry={entry} />
          ))}
        </div>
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
  conversations = [],
  current = null,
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
  onNewConversation,
  onSelectConversation,
  onRenameConversation,
  onPinConversation,
  onDeleteConversation,
}) {
  const bottomRef = useRef(null);
  const inputRef = useRef(null);
  const [menuOpen, setMenuOpen] = useState(false);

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
            path={mdiForumOutline}
            title="Conversations"
            active={menuOpen}
            onClick={() => setMenuOpen(!menuOpen)}
          />
          {menuOpen ? (
            <ConversationMenu
              conversations={conversations}
              current={current}
              onSelect={(id) => {
                setMenuOpen(false);
                onSelectConversation?.(id);
              }}
              onRename={onRenameConversation}
              onPin={onPinConversation}
              onDelete={onDeleteConversation}
            />
          ) : null}
        </div>
        <IconButton path={mdiChatPlusOutline} title="New conversation" onClick={() => onNewConversation?.()} />
        <IconButton path={mdiClose} title="Close" onClick={() => onCollapsedChange?.(true)} />
      </div>

      <div className="tlc-messages">
        {history.map((entry, i) =>
          entry.steps ? (
            <Steps key={i} block={entry} />
          ) : (
            <Message key={i} entry={entry} canReplay={canReexecute} onReplay={onReplay} />
          ),
        )}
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
