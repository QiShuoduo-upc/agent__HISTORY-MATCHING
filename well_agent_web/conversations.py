"""本地对话持久化。聊天记录和模拟任务分别保存，不把运行记录当作聊天历史。"""

import json
import re
import threading
import time
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


LOCK = threading.RLock()


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["user", "assistant", "tool", "error"]
    text: str = Field(max_length=64000)
    label: str = Field(default="", max_length=80)


class ConversationSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(default="", max_length=120)
    messages: list[ChatMessage] = Field(default_factory=list, max_length=1000)
    file_ids: list[str] = Field(default_factory=list, max_length=500)
    selected_file: str = ""
    model: Literal["spe1", "uploaded"] = "spe1"
    deck: str = ""
    parameters: dict[str, float] = Field(default_factory=dict)
    well: str = ""
    job_id: str = ""
    fit_id: str = ""
    selected_series: str = "oil"
    range: str = "all"


def conversation_path(storage: Path, conversation_id: str) -> Path:
    if not re.fullmatch(r"[a-f0-9]{32}", conversation_id):
        raise ValueError("对话编号不合法。")
    return storage / "conversations" / (conversation_id + ".json")


def read_conversation(storage: Path, conversation_id: str) -> dict | None:
    path = conversation_path(storage, conversation_id)
    with LOCK:
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def metadata(conversation: dict) -> dict:
    return {**{key: conversation[key] for key in ["id", "title", "created", "updated"]},
            "message_count": len(conversation["messages"]),
            "preview": next((message["text"][:100] for message in reversed(conversation["messages"])
                             if message["role"] in {"user", "assistant"}), "")}


def list_conversations(storage: Path) -> list[dict]:
    with LOCK:
        result = [metadata(json.loads(path.read_text(encoding="utf-8")))
                  for path in (storage / "conversations").glob("*.json")]
    return sorted(result, key=lambda item: item["updated"], reverse=True)


def save_conversation(storage: Path, conversation_id: str, snapshot: ConversationSnapshot) -> dict:
    path = conversation_path(storage, conversation_id)
    data = snapshot.model_dump()
    if not data["messages"] and not data["file_ids"] and not data["job_id"]:
        raise ValueError("空白对话无需保存，发送消息或添加文件后会自动记录。")
    references = [*data["file_ids"], data["selected_file"], data["deck"], data["job_id"], data["fit_id"]]
    if any(value and not re.fullmatch(r"[a-f0-9]{32}", value) for value in references):
        raise ValueError("附件或任务编号不合法。")
    with LOCK:
        previous = read_conversation(storage, conversation_id)
        first_question = next((message["text"] for message in data["messages"] if message["role"] == "user"), "")
        data.update(id=conversation_id, title=data["title"].strip() or first_question[:36] or "附件分析",
                    created=previous["created"] if previous else time.time(), updated=time.time())
        encoded = json.dumps(data, ensure_ascii=False, indent=2)
        if len(encoded.encode("utf-8")) > 8 * 1024 * 1024:
            raise ValueError("当前对话记录较长，请新建对话继续。")
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(encoded, encoding="utf-8")
        temporary.replace(path)
    return metadata(data)
