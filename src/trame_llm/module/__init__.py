from pathlib import Path

serve_path = str(Path(__file__).with_name("serve").resolve())
serve = {"__trame_llm": serve_path}
scripts = ["__trame_llm/speech.js"]
styles = ["__trame_llm/markdown.css"]

react = {
    "serve": serve,
    "scripts": [
        "__trame_llm/speech.js",
        "__trame_llm/react/trame-llm-react.umd.js",
    ],
    "styles": ["__trame_llm/react/trame-llm-react.css"],
    "react_use": ["TrameLlmReact"],
}
