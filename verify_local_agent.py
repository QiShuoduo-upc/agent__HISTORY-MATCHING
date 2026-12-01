r"""本地完整联调：真实 LangChain + ChatDeepSeek 适配器 + 真实 OPM。

DeepSeek HTTP 回复使用固定测试数据；不联网、不需要密钥。
此脚本证明接口和工具能够连通，不证明 DeepSeek 的自然语言理解效果。
运行：.venv\Scripts\python.exe -X utf8 verify_local_agent.py
"""

import contextlib
import io
import json
import math
from uuid import uuid4

import httpx
from langchain_deepseek import ChatDeepSeek

from desktop_agent_worker import process_request
from opm_agent.config import ROOT, Settings


def reply(content=None, name=None, arguments=None, call_id=""):
    message = {"role": "assistant", "content": content}
    if name:
        message["tool_calls"] = [{"id": call_id, "type": "function", "function": {
            "name": name, "arguments": json.dumps(arguments or {})}}]
    return {"id": "local-integration-test", "object": "chat.completion", "created": 1,
            "model": "deepseek-flash", "choices": [{"index": 0, "message": message,
                "finish_reason": "tool_calls" if name else "stop"}]}


def main():
    step = 0
    run_ids = []
    results = []

    def handler(request):
        """固定回复只用于验收消息协议；每次工具都由真实 Python 执行。"""
        nonlocal step
        body = json.loads(request.content)
        assert request.url.host == "api.deepseek.com"
        last = body["messages"][-1]
        if step == 0:
            response = reply(name="inspect_simulator", call_id="check")
        elif step == 1:
            assert json.loads(last["content"])["available"], "本机 OPM 不可用。"
            response = reply(name="prepare_spe1_case", arguments={"days": 90, "porosity": 0.25}, call_id="prepare")
        elif step in {2, 5}:
            prepared = json.loads(last["content"])
            assert prepared["status"] == "prepared"
            run_ids.append(prepared["run_id"])
            response = reply(name="execute_simulation", arguments={"run_id": prepared["run_id"]}, call_id="execute-" + str(step))
        elif step in {3, 6}:
            result = json.loads(last["content"])
            assert result["status"] == "completed", result.get("error")
            results.append(result)
            response = reply(content="本地协议测试回复：真实 OPM 已完成 90 天模拟，结果已返回。此文字由测试脚本提供。")
        elif step == 4:
            assert last["role"] == "user"
            response = reply(name="modify_spe1_case", arguments={"run_id": run_ids[0], "permeability_multiplier": 0.5}, call_id="modify")
        else:
            raise AssertionError("出现了计划之外的 HTTP 请求。")
        step += 1
        return httpx.Response(200, json=response)

    session_id = uuid4().hex
    events = []
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        model = ChatDeepSeek(model="deepseek-flash", api_key="offline-test-key", http_client=client,
                             api_base="https://api.deepseek.com", max_retries=0,
                             extra_body={"thinking": {"type": "disabled"}})
        for question in ["本地联调：SPE1 模拟90天，孔隙度0.25。", "本地联调：其他不变，渗透率倍率改为0.5，再模拟。"]:
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                process_request({"session_id": session_id, "question": question}, Settings(), model=model)
            events.extend(json.loads(line) for line in output.getvalue().splitlines())

    assert step == 7 and len(results) == 2
    assert results[0]["parameters"]["porosity"] == results[1]["parameters"]["porosity"] == 0.25
    assert results[1]["parameters"]["permeability_multiplier"] == 0.5
    assert all(result["final_time_days"] == 90 and result["returncode"] == 0 for result in results)
    keys = ["WBHP:PROD", "WOPT:PROD"]
    assert any(not math.isclose(results[0]["vectors"][key]["value"], results[1]["vectors"][key]["value"], rel_tol=1e-6) for key in keys)
    session_file = ROOT / "outputs/agent_sessions" / (session_id + ".json")
    assert "offline-test-key" not in session_file.read_text(encoding="utf-8")
    evidence = {
        "passed": True,
        "scope": "真实 LangChain/ChatDeepSeek 适配器、桌面消息协议、两轮真实 OPM 模拟和结果提取。",
        "live_deepseek_called": False,
        "deepseek_response_source": "本地固定 HTTP 测试回复，不测试自然语言理解。",
        "session_id": session_id,
        "runs": [{"run_id": result["run_id"], "days": result["final_time_days"],
                  "parameters": result["parameters"],
                  "selected_outputs": {key: result["vectors"][key] for key in keys}} for result in results],
        "events": events,
    }
    report = ROOT / "outputs/verification/local-agent.json"
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print("本地完整联调通过；完成两轮真实 OPM 模拟。DeepSeek 服务未调用。")
    print("验收记录：" + str(report))


if __name__ == "__main__":
    main()
