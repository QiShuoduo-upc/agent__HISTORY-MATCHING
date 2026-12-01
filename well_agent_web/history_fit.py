"""SPE1 的顺序历史拟合：追加观测、继承参数，并在完整历史上运行真实 OPM。

首版仅估计全场渗透率倍率。产油率是井控，独立 BHP 是拟合目标；
保留全部历史观测，不声称使用 EnKF、贝叶斯后验或 RESTART 状态续算。
"""

import hashlib
import json
import math
from dataclasses import asdict, replace

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, model_validator

from opm_agent.cases import SimulationParameters
from opm_agent.runner import run_simulation
from .simulation import curves_from_result, prepare_production_case


class FitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    base_file_id: str
    append_file_id: str = ""
    parent_fit_id: str = ""
    well: str = ""
    k_min: float = Field(default=.1, ge=.01, le=100)
    k_max: float = Field(default=5, ge=.01, le=100)
    max_evaluations: int = Field(default=12, ge=7, le=24)
    permeability_multiplier: float = 1
    porosity: float = .3
    producer_bhp_psi: float = 1000
    gas_rate_mscf_day: float = 100000

    @model_validator(mode="after")
    def check_bounds(self):
        if self.k_min >= self.k_max:
            raise ValueError("渗透率搜索下限必须小于上限。")
        return self


MAPPING = {"time": "time_days", "time_unit": "days", "well": "well_name", "oil": "oil_rate_stb_day",
           "oil_unit": "STB/day", "pressure": "bhp_psi", "pressure_unit": "psi", "water_cut": "", "sheet": ""}


def fingerprint(records):
    normalized = [{key: format(value, '.10g') if isinstance(value, (int, float)) else value for key, value in row.items()} for row in records]
    return hashlib.sha256(json.dumps(normalized, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def merge_observations(base_info, base_data, append_info=None, append_data=None, well=""):
    """在共同时间轴合并；冲突不覆盖，新增片段不单独归零。"""
    if base_info.get("kind") != "production" or not base_data:
        raise ValueError("历史数据必须是已经解析的生产表格。")
    well = well or (base_info.get("wells") or ["PROD"])[0]
    first_mapping = base_data["mapping"]
    time_kind = first_mapping.get("time_unit", "days")
    selected = [row for row in base_data["records"] if not first_mapping.get("well") or str(row.get(first_mapping["well"])) == well]
    if not selected:
        raise ValueError("历史表格中找不到所选井。")
    try:
        origin = min(pd.Timestamp(row[first_mapping["time"]]) if time_kind == "date" else float(row[first_mapping["time"]]) for row in selected)
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError("历史时间列有缺失或无法读取的值，请先确认字段映射。") from error

    def canonical(info, data):
        if info.get("kind") != "production" or not data:
            raise ValueError("新增数据必须是已解析的生产表格。")
        mapping = data["mapping"]
        if mapping.get("time_unit", "days") != time_kind:
            raise ValueError("历史和新增文件必须使用相同时间基准：都用日期，或都用同一起点的相对天数。")
        if not mapping.get("time") or not mapping.get("oil") or not mapping.get("pressure"):
            raise ValueError("历史拟合需要时间、产油率和独立井底压力三列。请先确认字段映射。")
        if mapping.get("oil_unit") not in {"STB/day", "m3/day"} or mapping.get("pressure_unit") not in {"psi", "bar", "MPa"}:
            raise ValueError("请先确认产油率和井底压力的单位。")
        rows = [row for row in data["records"] if not mapping.get("well") or str(row.get(mapping["well"])) == well]
        if not rows:
            raise ValueError(f"文件 {info['name']} 不包含 {well}，请确认井名一致。")
        by_day = {}
        for row in rows:
            try:
                value = row[mapping["time"]]
                day = (pd.Timestamp(value) - origin).total_seconds()/86400 if time_kind == "date" else float(value)-origin
                oil = float(row[mapping["oil"]]) * (6.2898107704 if mapping["oil_unit"] == "m3/day" else 1)
                pressure = row.get(mapping["pressure"])
                pressure = None if pressure is None else float(pressure) * {"psi": 1, "bar": 14.503773773, "MPa": 145.03773773}[mapping["pressure_unit"]]
                if not math.isfinite(day) or day < -1e-7 or day > 3650 or not math.isfinite(oil) or not 0 <= oil <= 100000:
                    raise ValueError("时间或产油率超出当前示例模型范围。")
                if pressure is not None and (not math.isfinite(pressure) or not 0 < pressure <= 20000):
                    raise ValueError("井底压力必须是正的有限数值。")
                day = round(day, 7)
                record = {"time_days": day, "well_name": well, "oil_rate_stb_day": oil, "bhp_psi": pressure}
                if day in by_day and not compatible(by_day[day], record):
                    raise ValueError(f"同一时刻 {day:g} 天存在冲突记录。")
                by_day[day] = record
            except (TypeError, KeyError, OverflowError) as error:
                raise ValueError("存在无法读取的时间、产油率或压力，请检查缺失值和字段映射。") from error
        return by_day

    old = canonical(base_info, base_data)
    if not old or min(old) != 0:
        raise ValueError("历史数据必须有可用的起始井控。")
    cutoff = max(old)
    combined = dict(old)
    duplicate_count = 0
    if append_info is not None:
        if append_info["id"] == base_info["id"]:
            raise ValueError("新增文件不能与历史文件相同。")
        new = canonical(append_info, append_data)
        for day, record in new.items():
            if day <= cutoff:
                if day not in old or not compatible(old[day], record):
                    raise ValueError(f"新增文件在 {day:g} 天修改了旧历史。请保留旧值；修订历史需要单独重拟合。")
                duplicate_count += 1
            else:
                combined[day] = record
        if not any(day > cutoff for day in new):
            raise ValueError(f"没有晚于 {cutoff:g} 天的新数据。相对天数要延续旧起点，不能从 0 重新编号。")
        if not any(day > cutoff and record["bhp_psi"] is not None for day, record in new.items()):
            raise ValueError("新增片段需要至少一个独立井底压力观测，才能进行参数更新。")
    records = [combined[day] for day in sorted(combined)]
    if len(records) > 1000 or sum(row["time_days"] > 0 and row["bhp_psi"] is not None for row in records) < 3:
        raise ValueError("需要至少 3 个正时间的压力观测，且合并后的井控不超过 1000 点。")
    if records[-1]["time_days"] <= 0:
        raise ValueError("数据必须覆盖正的模拟时长。")
    return {"records": records, "mapping": dict(MAPPING), "well": well, "cutoff_day": cutoff,
            "is_incremental": append_info is not None, "old_rows": len(old), "new_rows": len(combined)-len(old),
            "duplicate_rows": duplicate_count, "duration_days": records[-1]["time_days"],
            "base_fingerprint": fingerprint([old[day] for day in sorted(old)]), "fingerprint": fingerprint(records),
            "source_file_ids": [base_info["id"]] + ([append_info["id"]] if append_info is not None else [])}


def compatible(left, right):
    for key in ["oil_rate_stb_day", "bhp_psi"]:
        a, b = left[key], right[key]
        if (a is None) != (b is None) or a is not None and not math.isclose(a, b, rel_tol=1e-6, abs_tol=1e-3):
            return False
    return True


def pressure_metrics(curves, merged):
    pressure = curves.get("series", {}).get("pressure")
    if pressure is None or pressure["unit"].upper() not in {"PSIA", "PSI"}:
        raise ValueError("拟合要求 OPM 输出 PROD 井的 psia 压力。")
    observed = [row for row in merged["records"] if row["time_days"] > 1e-7 and row["bhp_psi"] is not None]
    times = np.asarray([row["time_days"] for row in observed])
    simulated_times = np.asarray(curves["x"])
    if times.min() < simulated_times.min()-1e-5 or times.max() > simulated_times.max()+1e-5:
        raise ValueError("模拟输出没有覆盖全部压力观测时间。")
    residuals = np.interp(times, simulated_times, pressure["values"]) - [row["bhp_psi"] for row in observed]
    if not np.isfinite(residuals).all():
        raise ValueError("压力残差存在非有限值。")
    def describe(mask):
        values = residuals[mask]
        return {"points": len(values), "rmse_psi": float(np.sqrt(np.mean(values**2))), "mae_psi": float(np.mean(np.abs(values)))} if len(values) else {"points": 0, "rmse_psi": None, "mae_psi": None}
    return {"all": describe(np.ones(len(times), dtype=bool)), "old": describe(times <= merged["cutoff_day"]+1e-7),
            "new": describe(times > merged["cutoff_day"]+1e-7), "excluded_initial_pressure": sum(row["time_days"] == 0 and row["bhp_psi"] is not None for row in merged["records"])}


def fit_parameters(settings, merged, info, parameters, request, on_trial=lambda trial, best: None):
    """有限预算的对数粗搜索 + 黄金分割局部细化；每次目标计算均调用 OPM。"""
    if not request.k_min <= parameters.permeability_multiplier <= request.k_max:
        raise ValueError("搜索范围必须包含当前渗透率倍率，才能公平比较更新前后的结果。")
    cache = {}
    best = None

    def evaluate(log_k):
        nonlocal best
        key = round(float(log_k), 9)
        if key in cache:
            return cache[key]
        if len(cache) >= request.max_evaluations:
            return None
        trial = {"index": len(cache)+1, "permeability_multiplier": 10**float(log_k)}
        try:
            params = replace(parameters, permeability_multiplier=trial["permeability_multiplier"])
            prepared = prepare_production_case(settings.output_root, info, merged, merged["well"], params)
            trial["run_id"] = prepared["run_id"]
            result = run_simulation(settings, prepared["run_id"])
            if result["status"] != "completed":
                raise ValueError(result.get("error", "OPM 未完成。"))
            curves = curves_from_result(result)
            metrics = pressure_metrics(curves, merged)
            trial.update(status="completed", rmse_psi=metrics["all"]["rmse_psi"], metrics=metrics, result=result)
            if best is None or trial["rmse_psi"] < best["rmse_psi"]-1e-9:
                best = trial
        except Exception as error:
            trial.update(status="failed", error=str(error), rmse_psi=None)
        cache[key] = trial
        on_trial({name: value for name, value in trial.items() if name != "result"}, best)
        return trial

    baseline = evaluate(math.log10(parameters.permeability_multiplier))
    if baseline["status"] != "completed":
        raise ValueError("初始参数未能完成模拟：" + baseline.get("error", "请查看日志。"))
    lower, upper = math.log10(request.k_min), math.log10(request.k_max)
    for point in np.linspace(lower, upper, 5):
        evaluate(point)
    # 先检验上一轮参数附近的倍增/减半，避免粗网格错过压力受限的窄敏感区。
    seed = parameters.permeability_multiplier
    for value in [seed/2, seed*2]:
        if request.k_min <= value <= request.k_max:
            evaluate(math.log10(value))
    positions = sorted(cache)
    center = min(positions, key=lambda key: (cache[key]["rmse_psi"] if cache[key]["rmse_psi"] is not None else math.inf, -key))
    index = positions.index(center)
    a, b = positions[max(0, index-1)], positions[min(len(positions)-1, index+1)]
    ratio = (math.sqrt(5)-1)/2
    def score(trial):
        return trial["rmse_psi"] if trial and trial["rmse_psi"] is not None else math.inf
    c, d = b-ratio*(b-a), a+ratio*(b-a)
    fc, fd = evaluate(c), evaluate(d)
    while len(cache) < request.max_evaluations and b-a > .002:
        if math.isfinite(score(fc)) and abs(score(fc)-score(fd)) < 1e-9:
            # 压力下限会形成平坦区；不能任意丢弃另一侧可能存在的最优点。
            left_probe, right_probe = evaluate((a+c)/2), evaluate((d+b)/2)
            successful_positions = [key for key in sorted(cache) if cache[key]["rmse_psi"] is not None]
            index = min(range(len(successful_positions)), key=lambda i: (cache[successful_positions[i]]["rmse_psi"], -successful_positions[i]))
            a, b = successful_positions[max(0,index-1)], successful_positions[min(len(successful_positions)-1,index+1)]
            c, d = b-ratio*(b-a), a+ratio*(b-a)
            fc, fd = evaluate(c), evaluate(d)
            continue
        if score(fc) <= score(fd):
            b, d, fd = d, c, fc
            c = b-ratio*(b-a); fc = evaluate(c)
        else:
            a, c, fc = c, d, fd
            d = a+ratio*(b-a); fd = evaluate(d)
    successful = [trial["rmse_psi"] for trial in cache.values() if trial["rmse_psi"] is not None]
    before, after = baseline["rmse_psi"], best["rmse_psi"]
    return {"baseline_result": baseline["result"], "best_result": best["result"],
            "before_metrics": baseline["metrics"], "after_metrics": best["metrics"],
            "initial_parameters": asdict(parameters), "best_parameters": best["result"]["parameters"],
            "evaluation_count": len(cache), "improved": after < before-1e-6,
            "improvement_percent": (before-after)/before*100 if before > 1e-9 else 0,
            "sensitivity_warning": "当前观测在已评估参数范围内对渗透率不敏感，无法识别唯一倍率。" if max(successful)-min(successful) < 1e-4 else "",
            "stopping_reason": "evaluation_budget" if len(cache) >= request.max_evaluations else "parameter_interval",
            "method": "继承上一轮参数，以全部历史及新增 BHP 的 RMSE 最小化，单参数对数粗搜索与黄金分割细化。",
            "scope": "仅 SPE1 全场渗透率倍率；产油率为井控，BHP 为独立目标。每个候选从初始状态重算，不是 RESTART、EnKF 或后验不确定性估计。"}
