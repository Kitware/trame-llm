from pathlib import Path

serve_path = str(Path(__file__).with_name("serve").resolve())
serve = {"__trame_llm": serve_path}
scripts = ["__trame_llm/speech.js"]
