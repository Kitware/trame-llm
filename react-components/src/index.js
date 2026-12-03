import "./style.css";

import Chat from "./Chat.jsx";
import ModelPicker from "./ModelPicker.jsx";

export function install(registerTag) {
  registerTag("trame-llm-chat", Chat);
  registerTag("trame-llm-model-picker", ModelPicker);
}
