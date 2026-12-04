import json
import logging
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

NEW_TITLE = "New conversation"
PERSISTED = ("id", "title", "created", "updated", "pinned", "messages", "entries")


@dataclass
class Conversation:
    """One conversation: the model's message history and what the chat shows."""

    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    title: str = NEW_TITLE
    created: float = field(default_factory=time.time)
    updated: float = field(default_factory=time.time)
    pinned: bool = False
    messages: list = field(default_factory=list)
    entries: list = field(default_factory=list)
    busy: bool = False
    unseen: bool = False

    def title_from(self, prompt: str, limit: int = 60):
        """Name the conversation after its first prompt."""
        if self.title == NEW_TITLE and (text := " ".join(prompt.split())):
            self.title = text[:limit] + ("..." if len(text) > limit else "")

    def summary(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "updated": self.updated,
            "pinned": self.pinned,
            "busy": self.busy,
            "unseen": self.unseen,
        }

    def to_dict(self) -> dict:
        data = asdict(self)
        return {k: data[k] for k in PERSISTED}

    @classmethod
    def from_dict(cls, data: dict) -> "Conversation":
        if "id" not in data:
            msg = "conversation has no id"
            raise KeyError(msg)
        return cls(**{k: data[k] for k in PERSISTED if k in data})


class ConversationStore:
    """Conversations saved as one JSON file each in a directory, or kept in
    memory only when no directory is given."""

    def __init__(self, directory: str | Path | None = None):
        self.directory = Path(directory).expanduser() if directory else None

    def _path(self, conversation_id: str) -> Path:
        return self.directory / f"{conversation_id}.json"

    def load(self) -> list[Conversation]:
        if self.directory is None or not self.directory.exists():
            return []
        conversations = []
        for path in self.directory.glob("*.json"):
            try:
                conversations.append(
                    Conversation.from_dict(json.loads(path.read_text("utf-8")))
                )
            except (OSError, ValueError, TypeError, KeyError) as e:
                logger.warning("Skipping conversation %s: %s", path.name, e)
        return conversations

    def save(self, conversation: Conversation):
        if self.directory is None:
            return
        self.directory.mkdir(parents=True, exist_ok=True)
        self._path(conversation.id).write_text(
            json.dumps(conversation.to_dict()), "utf-8"
        )

    def delete(self, conversation_id: str):
        if self.directory is not None:
            self._path(conversation_id).unlink(missing_ok=True)
