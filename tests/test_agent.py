"""使用明确标注的测试模型，验证真实 LangChain 工具调用循环；不冒充 DeepSeek 验证。"""

import json

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from opm_agent.agent import create_simulation_agent, safe_error
from opm_agent.config import Settings
from opm_agent.tools import make_tools


class ScriptedModel(BaseChatModel):
    @property
    def _llm_type(self):
        return "offline-test-model"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        if isinstance(messages[-1], ToolMessage):
            data = json.loads(messages[-1].content)
            response = AIMessage(content=f"已准备输入，尚未运行，编号 {data['run_id']}。")
        else:
            response = AIMessage(content="", tool_calls=[{"id": "prepare-1", "name": "prepare_spe1_case",
                                                       "args": {"days": 91, "permeability_multiplier": 0.5}}])
        return ChatResult(generations=[ChatGeneration(message=response)])


def test_langchain_calls_real_preparation_tool(tmp_path):
    agent = create_simulation_agent(Settings(output_root=tmp_path), model=ScriptedModel())
    result = agent.invoke({"messages": [{"role": "user", "content": "测试：准备91天，倍率0.5，不运行"}]})
    tools = [message for message in result["messages"] if isinstance(message, ToolMessage)]
    assert len(tools) == 1
    request = json.loads(tools[0].content)
    assert request["parameters"]["days"] == 91
    assert request["parameters"]["permeability_multiplier"] == 0.5
    assert not (tmp_path / request["run_id"] / "result.json").exists()
    assert "尚未运行" in result["messages"][-1].content


def test_unit_conversion_is_deterministic(tmp_path):
    tools = {tool.name: tool for tool in make_tools(Settings(output_root=tmp_path))}
    result = json.loads(tools["convert_unit"].invoke({"value": 100, "from_unit": "bar", "to_unit": "psi"}))
    assert abs(result["value"] - 1450.3773773) < 1e-6
    result = json.loads(tools["convert_unit"].invoke({"value": 20, "from_unit": "percent", "to_unit": "fraction"}))
    assert result["value"] == 0.2


def test_error_does_not_echo_key():
    assert "test-secret-key" not in safe_error(ValueError("bad key test-secret-key"), "test-secret-key")


def test_followup_preserves_unspecified_parameters(tmp_path):
    tools = {tool.name: tool for tool in make_tools(Settings(output_root=tmp_path))}
    original = json.loads(tools["prepare_spe1_case"].invoke({"days": 91, "porosity": 0.25, "oil_rate_stb_day": 10000}))
    changed = json.loads(tools["modify_spe1_case"].invoke({"run_id": original["run_id"], "permeability_multiplier": 0.5}))
    assert changed["parameters"] == {**original["parameters"], "permeability_multiplier": 0.5}
    assert changed["run_id"] != original["run_id"]


def test_desktop_events_and_session_do_not_save_api_key(tmp_path, monkeypatch, capsys):
    import desktop_agent_worker as worker
    monkeypatch.setattr(worker, "ROOT", tmp_path)
    key = "only-for-offline-test-secret"
    worker.process_request({"session_id": "a" * 32, "question": "准备输入，不运行", "api_key": key},
                           Settings(output_root=tmp_path / "runs"), model=ScriptedModel())
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [event["kind"] for event in events] == ["status", "tool_call", "tool_result", "assistant", "done"]
    saved = (tmp_path / "outputs/agent_sessions" / ("a" * 32 + ".json")).read_text(encoding="utf-8")
    assert key not in saved
    assert "准备输入，不运行" in saved
