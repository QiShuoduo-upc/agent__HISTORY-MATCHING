"""桌面助手与 LangChain 的桥接：标准输入收一条请求，标准输出逐行返回事件。

密钥只经过内存和标准输入；会话文件只保存消息，不保存连接配置。
"""

import argparse
import json
import re
import sys

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage, messages_from_dict, messages_to_dict

from opm_agent.agent import create_simulation_agent, message_text, safe_error
from opm_agent.config import ROOT, Settings


def emit(kind: str, **data):
    print(json.dumps({"kind": kind, **data}, ensure_ascii=False), flush=True)


def process_request(payload: dict, settings: Settings, model=None):
    session_id = payload.get("session_id", "")
    if not re.fullmatch(r"[a-f0-9]{32}", session_id):
        raise ValueError("会话编号无效。")
    question = payload.get("question", "").strip()
    if not question or len(question) > 8000:
        raise ValueError("请输入 1 到 8000 字的模拟要求。")
    session_dir = ROOT / "outputs" / "agent_sessions"
    session_dir.mkdir(parents=True, exist_ok=True)
    session_file = session_dir / (session_id + ".json")
    history = messages_from_dict(json.loads(session_file.read_text(encoding="utf-8"))) if session_file.exists() else []
    if len(history) > 200:
        raise ValueError("会话过长，请新建对话；已有模拟结果会保留。")
    history.append(HumanMessage(content=question))
    agent = create_simulation_agent(settings, payload.get("api_key", ""), model=model)
    emit("status", text="DeepSeek 正在理解要求…")
    for update in agent.stream({"messages": history}, config={"recursion_limit": 24}, stream_mode="updates"):
        for state in update.values():
            batch = state.get("messages", [])
            for message in batch:
                history.append(message)
                if isinstance(message, AIMessage) and message.tool_calls:
                    for call in message.tool_calls:
                        emit("tool_call", name=call["name"], arguments=call["args"])
                elif isinstance(message, ToolMessage):
                    try:
                        data = json.loads(message.content)
                    except (TypeError, json.JSONDecodeError):
                        data = {"message": str(message.content)}
                    emit("tool_result", name=message.name, data=data)
                elif isinstance(message, AIMessage):
                    emit("assistant", text=message_text(message))
            # 只保存已回答完工具请求的消息，避免失败后留下悬空 tool_call。
            if batch and (isinstance(batch[-1], ToolMessage) or not getattr(batch[-1], "tool_calls", [])):
                session_file.write_text(json.dumps(messages_to_dict(history), ensure_ascii=False, indent=2), encoding="utf-8")
    emit("done", text="本轮处理结束。")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default=Settings().model)
    args = parser.parse_args()
    payload = {}
    try:
        payload = json.loads(sys.stdin.readline())
        process_request(payload, Settings(model=args.model))
        return 0
    except Exception as error:
        emit("error", text=safe_error(error, payload.get("api_key", "")))
        return 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stdin.reconfigure(encoding="utf-8")
    raise SystemExit(main())
