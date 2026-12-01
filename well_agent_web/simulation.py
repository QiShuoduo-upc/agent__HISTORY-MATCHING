"""连接上传数据与真实 OPM。生产记录可以作为井控；储层参数来自选定模型。"""

import json
import math
import re
from pathlib import Path

from opm_agent.cases import SimulationParameters, prepare_spe1, save_json

from .data_io import production_series


def prepare_production_case(output_root: Path, info: dict, data: dict, well: str, parameters: SimulationParameters) -> dict:
    mapping = data["mapping"]
    curves = production_series(data["records"], mapping, well)
    if not curves["x"]:
        raise ValueError("没有可用的时间数据，请确认时间列。")
    has_oil = "oil" in curves["series"]
    has_pressure = "pressure" in curves["series"]
    if has_oil and mapping.get("oil_unit") not in {"m3/day", "STB/day"}:
        raise ValueError("请先确认产油量单位：m³/天 或 STB/天。")
    if not has_oil and (not has_pressure or mapping.get("pressure_unit") not in {"psi", "bar", "MPa"}):
        raise ValueError("模拟至少需要有明确单位的产油率或井底压力。")
    first_day = min(curves["x"])
    raw_values = curves["series"]["oil" if has_oil else "pressure"]["values"]
    controls = {}
    for day, value in zip(curves["x"], raw_values):
        if value is None:
            continue
        relative = float(day - first_day)
        if relative < 0 or relative > parameters.days:
            continue
        value = float(value)
        if has_oil:
            value *= 6.2898107704 if mapping["oil_unit"] == "m3/day" else 1
            if not 0 <= value <= 100000:
                raise ValueError("产油率超出当前 SPE1 示例的范围（0–100000 STB/天）。")
        else:
            value *= {"psi": 1, "bar": 14.503773773, "MPa": 145.03773773}[mapping["pressure_unit"]]
            if not 14.7 <= value <= 4800:
                raise ValueError("井底压力超出 SPE1 示例的有效范围（14.7–4800 psia）。")
        controls[relative] = value
    if not controls or len(controls) > 1000:
        raise ValueError("需要 1–1000 个有效井控时间点；更多记录请先按日或月汇总。")
    if min(controls) > 1e-6:
        raise ValueError("第一条有效井控数据必须对应数据起始时间。")
    request = prepare_spe1(output_root, parameters)
    folder = output_root / request["run_id"]
    deck = folder / "model" / request["deck_name"]
    text = deck.read_text(encoding="utf-8")
    prefix = re.split(r"(?m)^TSTEP\s*$", text)[0]
    schedule = []
    current = 0.0
    for day, value in sorted(controls.items()):
        if day > current:
            schedule.append(f"TSTEP\n {day-current:.12g} /\n")
        if has_oil:
            state = "SHUT" if value == 0 else "OPEN"
            record = f" 'PROD' '{state}' 'ORAT' {value:.12g} 4* {parameters.producer_bhp_psi:.12g} /"
        else:
            record = f" 'PROD' 'OPEN' 'BHP' 5* {value:.12g} /"
        schedule.append("WCONPROD\n" + record + "\n/\n")
        current = day
    if current < parameters.days:
        schedule.append(f"TSTEP\n {parameters.days-current:.12g} /\n")
    deck.write_text(prefix + "\n" + "\n".join(schedule) + "\nEND\n", encoding="utf-8")
    request.update(case="production_driven_spe1", source_file_id=info["id"], source_well=well,
                   control_mode="oil_rate" if has_oil else "bhp", control_points=len(controls),
                   description="上传记录映射到 SPE1 的 PROD 井，使用示例储层；不代表该井的真实地质模型。")
    save_json(folder / "request.json", request)
    return request


def curves_from_result(result: dict, well: str = "") -> dict:
    csv_path = result.get("artifacts", {}).get("summary.csv")
    if not csv_path:
        return {"x": [], "series": {}}
    from .result_io import summary_curves
    return summary_curves(Path(csv_path), result, well)
