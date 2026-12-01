"""提供给 LangChain 的工具。每个工具只做一件明确的事。"""

import json
from dataclasses import replace

from langchain.tools import tool

from .cases import SimulationParameters, get_run_folder, prepare_existing, prepare_spe1
from .config import Settings
from .runner import check_environment, run_simulation


def make_tools(settings: Settings):
    """闭包让工具共用配置，同时保持函数参数对大模型清晰可见。"""

    def respond(action):
        try:
            return json.dumps(action(), ensure_ascii=False)
        except (OSError, ValueError, KeyError) as error:
            return json.dumps({"status": "failed", "error": str(error)}, ensure_ascii=False)

    @tool
    def inspect_simulator() -> str:
        """检查本机 OPM Flow 是否可用，并返回版本，不会启动模拟。"""
        return respond(lambda: check_environment(settings))

    @tool
    def describe_spe1() -> str:
        """说明 SPE1 模板的物理模型、默认参数和单位，帮助用户确定模拟要求。"""
        return json.dumps({
            "case": "SPE1", "grid": [10, 10, 3], "cells": 300,
            "phases": ["oil", "gas", "water"], "injection": "gas",
            "wells": {"INJ": "气体注入井，地面体积注入控制，有最高井底压力限制", "PROD": "采油井，产油量控制，有最低井底压力限制"},
            "layer_permeability_md": [500, 50, 200],
            "defaults": SimulationParameters().__dict__,
            "units": {"days": "天", "report_step_days": "天", "permeability_multiplier": "无量纲",
                      "porosity": "体积分数", "oil_rate_stb_day": "STB/DAY", "gas_rate_mscf_day": "MSCF/DAY",
                      "producer_bhp_psi": "PSIA"},
            "supported": "调整上述参数；或运行已有的自包含 DATA 模型。SPE1 模板的网格、相态及 PVT 表保持固定。",
        }, ensure_ascii=False)

    @tool
    def convert_unit(value: float, from_unit: str, to_unit: str) -> str:
        """转换单位。支持 bar/MPa/psi、m3/day/STB/day、sm3/day/Mscf/day、percent/fraction；不转换油藏体积与地面体积。"""
        import math
        groups = [
            {"bar": 1.0, "MPa": 10.0, "psi": 1 / 14.503773773},
            {"m3/day": 1.0, "STB/day": 1 / 6.2898107704},
            {"sm3/day": 1.0, "Mscf/day": 1 / 0.035314666721},
            {"percent": 0.01, "fraction": 1.0},
        ]
        if not math.isfinite(value):
            return json.dumps({"status": "failed", "error": "数值必须有限。"}, ensure_ascii=False)
        for group in groups:
            if from_unit in group and to_unit in group:
                return json.dumps({"value": value * group[from_unit] / group[to_unit], "unit": to_unit})
        return json.dumps({"status": "failed", "error": "单位组合不受支持，请核对原始单位。"}, ensure_ascii=False)

    @tool
    def prepare_spe1_case(days: float = 365, report_step_days: float = 30,
                          permeability_multiplier: float = 1, porosity: float = 0.3,
                          oil_rate_stb_day: float = 20000, gas_rate_mscf_day: float = 100000,
                          producer_bhp_psi: float = 1000) -> str:
        """按给定参数生成 SPE1 输入副本，返回 run_id；此工具不会运行模拟。全部省略参数使用 describe_spe1 的默认值。"""
        parameters = SimulationParameters(days, report_step_days, permeability_multiplier, porosity,
                                          oil_rate_stb_day, gas_rate_mscf_day, producer_bhp_psi)
        return respond(lambda: prepare_spe1(settings.output_root, parameters))

    @tool
    def prepare_existing_case(deck_path: str) -> str:
        """复制用户明确指定的已有 DATA 模型和 INCLUDE 文件，返回 run_id。保持输入参数不变；不会运行模拟。"""
        return respond(lambda: prepare_existing(settings.output_root, deck_path))

    @tool
    def modify_spe1_case(run_id: str, days: float | None = None, report_step_days: float | None = None,
                         permeability_multiplier: float | None = None, porosity: float | None = None,
                         oil_rate_stb_day: float | None = None, gas_rate_mscf_day: float | None = None,
                         producer_bhp_psi: float | None = None) -> str:
        """基于已有 SPE1 运行准备新副本，只改用户指定的参数，其余参数完整继承。不会运行或覆盖旧结果。"""
        values = {"days": days, "report_step_days": report_step_days,
                  "permeability_multiplier": permeability_multiplier, "porosity": porosity,
                  "oil_rate_stb_day": oil_rate_stb_day, "gas_rate_mscf_day": gas_rate_mscf_day,
                  "producer_bhp_psi": producer_bhp_psi}
        changes = {name: value for name, value in values.items() if value is not None}
        def prepare():
            folder = get_run_folder(settings.output_root, run_id)
            previous = json.loads((folder / "request.json").read_text(encoding="utf-8"))
            if previous["case"] != "SPE1":
                raise ValueError("当前只能对 SPE1 模板执行参数修改；已有 DATA 模型保持原样运行。")
            parameters = replace(SimulationParameters(**previous["parameters"]), **changes)
            return prepare_spe1(settings.output_root, parameters)
        return respond(prepare)

    @tool
    def execute_simulation(run_id: str) -> str:
        """运行已准备的模型，通过真实 OPM Flow 求解并读取结果；传入准备工具返回的 run_id。同一编号不会重复运行。"""
        return respond(lambda: run_simulation(settings, run_id))

    @tool
    def read_simulation_result(run_id: str) -> str:
        """读取指定运行编号的结果和输入参数，适用于后续追问和比较。尚未运行时只返回准备状态。"""
        def read():
            folder = get_run_folder(settings.output_root, run_id)
            file = folder / "result.json"
            if not file.exists():
                file = folder / "request.json"
            return json.loads(file.read_text(encoding="utf-8"))
        return respond(read)

    return [inspect_simulator, describe_spe1, convert_unit, prepare_spe1_case,
            modify_spe1_case, prepare_existing_case, execute_simulation, read_simulation_result]
