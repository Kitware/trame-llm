from pathlib import Path

serve_path = str(Path(__file__).with_name("serve").resolve())
serve = {"__trame_llm": serve_path}

VUE = {
    "scripts": ["__trame_llm/speech.js"],
    "styles": ["__trame_llm/tones.css", "__trame_llm/markdown.css"],
}

REACT = {
    "scripts": [
        "__trame_llm/speech.js",
        "__trame_llm/react/trame-llm-react.umd.js",
    ],
    "styles": [
        "__trame_llm/tones.css",
        "__trame_llm/react/trame-llm-react.css",
    ],
    "react_use": ["TrameLlmReact"],
}


def setup(server, **_):
    server.enable_module(REACT if server.client_type == "react" else VUE)
