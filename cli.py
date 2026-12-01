"""命令行入口：先从这里学习整个对话循环，也可以独立试跑 OPM。"""

import argparse
import getpass
import json
import sys

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from opm_agent.agent import create_simulation_agent, message_text, safe_error
from opm_agent.cases import SimulationParameters, prepare_spe1
from opm_agent.config import Settings, get_api_key
from opm_agent.runner import check_environment, run_simulation


def main():
    parser = argparse.ArgumentParser(description="LangChain + DeepSeek + OPM 数值模拟助手")
    parser.add_argument("--check", action="store_true", help="只检查 OPM 环境，不调用 API")
    parser.add_argument("--demo", action="store_true", help="直接运行 SPE1，验证 OPM 工具，不调用 API")
    parser.add_argument("--days", type=float, default=90, help="独立试跑的模拟天数")
    args = parser.parse_args()
    settings = Settings()
    if args.check:
        status = check_environment(settings)
        print(json.dumps(status, ensure_ascii=False, indent=2))
        return 0 if status["available"] else 1
    if args.demo:
        request = prepare_spe1(settings.output_root, SimulationParameters(days=args.days))
        result = run_simulation(settings, request["run_id"])
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["status"] == "completed" else 1

    api_key = get_api_key() or getpass.getpass("DeepSeek API Key（输入不回显）：")
    agent = create_simulation_agent(settings, api_key)
    messages = []  # 把上一轮消息一起发给模型，才能理解“刚才那个模型”。
    print("OPM 模拟助手已就绪。示例：用 SPE1 模拟 90 天，渗透率倍率 0.5。输入 /exit 退出，/clear 清空对话。")
    while True:
        try:
            text = input("\n你：").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if text == "/exit":
            break
        if text == "/clear":
            messages = []
            print("对话已清空，已有模拟文件仍然保留。")
            continue
        if not text:
            continue
        candidate = [*messages, HumanMessage(content=text)]
        try:
            # 每次工具调用后都能看到更新；不需要等所有工具完成才显示。
            for update in agent.stream({"messages": candidate}, config={"recursion_limit": 24}, stream_mode="updates"):
                for state in update.values():
                    for message in state.get("messages", []):
                        candidate.append(message)
                        if isinstance(message, AIMessage) and message.tool_calls:
                            for call in message.tool_calls:
                                print(f"[调用工具] {call['name']}：{call['args']}")
                        elif isinstance(message, ToolMessage):
                            print(f"[工具返回] {message.name}")
                        elif isinstance(message, AIMessage):
                            print("\n助手：" + message_text(message))
            messages = candidate
        except Exception as error:
            print("本轮未完成：" + safe_error(error, api_key))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
