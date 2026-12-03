"""Markdown replies as sanitized HTML for the chat panels."""

import markdown
import nh3


def markdown_to_html(text: str) -> str:
    """HTML for ``text``, with scripts, event handlers and other unsafe markup removed."""
    html = markdown.markdown(
        text or "", extensions=["fenced_code", "tables", "sane_lists"]
    )
    return nh3.clean(html)
