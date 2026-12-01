"""验证真实 ChatDeepSeek 适配器的消息格式，HTTP 响应在本地模拟。

这里没有访问 DeepSeek 服务，也没有测试它理解自然语言的能力。
"""

import json

import httpx
import pytest
from langchain_deepseek import ChatDeepSeek

import opm_agent.agent as agent_module
from opm_agent.agent import create_simulation_agent, safe_error
from opm_agent.config import Settings


def completion(content=None, tool_call=None):
    message = {"role": "assistant", "content": content}
    if tool_call:
        message["tool_calls"] = [tool_call]
    return {
        "id": "offline-contract-test", "object": "chat.completion", "created": 1,
        "model": "deepseek-flash",
        "choices": [{"index": 0, "message": message,
                     "finish_reason": "tool_calls" if tool_call else "stop"}],
    }


def tool_call(name, arguments, call_id):
    return {"id": call_id, "type": "function",
            "function": {"name": name, "arguments": json.dumps(arguments)}}


def test_actual_adapter_roundtrip_and_followup(tmp_path, monkeypatch):
    requests = []
    run_ids = []

    def handler(request):
        assert request.url.host == "api.deepseek.com"
        body = json.loads(request.content)
        requests.append(body)
        last = body["messages"][-1]
        if last["role"] == "user":
            if len(run_ids) == 0:
                response = completion(tool_call=tool_call("prepare_spe1_case",
                    {"days": 91, "porosity": 0.25, "oil_rate_stb_day": 10000}, "first"))
            else:
                # 第二轮 HTTP 请求必须包含上一轮工具结果，才能继续修改。
                assert any(item.get("role") == "tool" for item in body["messages"])
                response = completion(tool_call=tool_call("modify_spe1_case",
                    {"run_id": run_ids[0], "permeability_multiplier": 0.5}, "followup"))
        else:
            assert last["role"] == "tool"
            data = json.loads(last["content"])
            run_ids.append(data["run_id"])
            response = completion(content="输入已准备，尚未运行。这是本地 HTTP 测试响应。")
        return httpx.Response(200, json=response)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        monkeypatch.setattr(agent_module, "ChatDeepSeek", lambda **kwargs: ChatDeepSeek(http_client=client, **kwargs))
        agent = create_simulation_agent(Settings(output_root=tmp_path), api_key="offline-test-key")
        first = agent.invoke({"messages": [{"role": "user", "content": "准备91天，孔隙度0.25，采油目标10000，不运行。"}]})
        agent.invoke({"messages": [*first["messages"], {"role": "user", "content": "其他不变，倍率改为0.5，仍不运行。"}]})

    assert len(requests) == 4
    assert all(body["model"] == "deepseek-flash" for body in requests)
    assert all(body["thinking"] == {"type": "disabled"} for body in requests)
    assert "execute_simulation" in {tool["function"]["name"] for tool in requests[0]["tools"]}
    last = json.loads((tmp_path / run_ids[-1] / "request.json").read_text(encoding="utf-8"))
    assert last["parameters"]["days"] == 91
    assert last["parameters"]["porosity"] == 0.25
    assert last["parameters"]["oil_rate_stb_day"] == 10000
    assert last["parameters"]["permeability_multiplier"] == 0.5
    assert not list(tmp_path.glob("*/result.json"))


def test_authentication_error_is_actionable_and_redacted(tmp_path, monkeypatch):
    def handler(request):
        return httpx.Response(401, json={"error": {"message": "Invalid API key", "type": "authentication_error"}})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        monkeypatch.setattr(agent_module, "ChatDeepSeek", lambda **kwargs: ChatDeepSeek(http_client=client, **kwargs))
        agent = create_simulation_agent(Settings(output_root=tmp_path), api_key="offline-invalid-key")
        with pytest.raises(Exception) as caught:
            agent.invoke({"messages": [{"role": "user", "content": "介绍模型"}]})
    message = safe_error(caught.value, "offline-invalid-key")
    assert "密钥无效" in message
    assert "offline-invalid-key" not in message
