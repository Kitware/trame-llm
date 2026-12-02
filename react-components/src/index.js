import "./style.css";

import Chat from "./Chat.jsx";

export function install(registerTag) {
  registerTag("trame-llm-chat", Chat);
}
