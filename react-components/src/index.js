import "./style.css";

import Chat from "./Chat.jsx";
import McpServers from "./McpServers.jsx";
import ModelPicker from "./ModelPicker.jsx";

export function install(registerTag) {
  registerTag("trame-llm-chat", Chat);
  registerTag("trame-llm-model-picker", ModelPicker);
  registerTag("trame-llm-mcp-servers", McpServers);
}
