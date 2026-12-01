"""历史拟合任务接口；与普通模拟共用单任务求解队列。"""

import asyncio
import copy
import csv
import json
import re
import threading
import time
from dataclasses import replace
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, StreamingResponse

from opm_agent.cases import SimulationParameters, save_json
from .data_io import production_series
from .history_fit import FitRequest, fit_parameters, merge_observations
from .simulation import curves_from_result


router = APIRouter()
FIT_JOBS, FIT_FUTURES = {}, {}
LOCK = threading.RLock()


def get_fit(fit_id):
    from .server import STORAGE
    if not re.fullmatch(r"[a-f0-9]{32}", fit_id):
        raise HTTPException(404, "拟合任务不存在。")
    with LOCK:
        if fit_id in FIT_JOBS:
            return copy.deepcopy(FIT_JOBS[fit_id])
        path = STORAGE / "fits" / fit_id / "report.json"
        if not path.is_file():
            raise HTTPException(404, "拟合任务不存在。")
        saved = json.loads(path.read_text(encoding="utf-8"))
        if saved["status"] in {"queued", "running"}:
            saved.update(status="unknown", message="服务已重启，此次拟合未确认完成；请查看试算记录后重新提交。")
        return saved


def list_fits():
    from .server import STORAGE
    paths = sorted((STORAGE / "fits").glob("*/report.json"), key=lambda path: path.stat().st_mtime, reverse=True)
    return [get_fit(path.parent.name) for path in paths[:30]]


def update_fit(fit_id, **changes):
    from .server import STORAGE
    with LOCK:
        FIT_JOBS[fit_id].update(changes)
        path = STORAGE / "fits" / fit_id / "report.json"
        temporary = path.with_suffix(".tmp")
        save_json(temporary, FIT_JOBS[fit_id])
        temporary.replace(path)


def prepare_request(request):
    from .server import load_data
    base_info, base_data = load_data(request.base_file_id)
    extra_info, extra_data = load_data(request.append_file_id) if request.append_file_id else (None, None)
    merged = merge_observations(base_info, base_data, extra_info, extra_data, request.well)
    parent = get_fit(request.parent_fit_id) if request.parent_fit_id else None
    if parent:
        if parent["status"] != "completed" or request.base_file_id != parent["merged_file_id"]:
            raise ValueError("增量更新必须选择上一轮已完成拟合的合并数据。")
        if not request.append_file_id or merged["base_fingerprint"] != parent["dataset"]["fingerprint"]:
            raise ValueError("旧历史已变化，或未选择新增片段。请保留上一轮数据后追加，修订历史请重新拟合。")
        initial = parent["best_parameters"]
    else:
        initial = request.model_dump()
    parameters = SimulationParameters(**{key: value for key, value in initial.items() if key in SimulationParameters.__dataclass_fields__})
    parameters = replace(parameters, days=merged["duration_days"])
    parameters.validate()
    if not request.k_min <= parameters.permeability_multiplier <= request.k_max:
        raise ValueError("搜索范围必须包含当前或上一轮拟合的渗透率倍率。")
    return merged, parameters, parent


@router.post("/api/history-fit/preview")
def preview(request: FitRequest):
    try:
        merged, parameters, parent = prepare_request(request)
        return {key: value for key, value in merged.items() if key not in {"records", "mapping"}} | {"initial_permeability_multiplier": parameters.permeability_multiplier}
    except ValueError as error:
        raise HTTPException(400, str(error)) from error


@router.post("/api/history-fit")
def start_fit(request: FitRequest):
    from .server import CATALOG_LOCK, EXECUTOR, FILES, STORAGE, read_catalog, register_paths
    try:
        merged, parameters, parent = prepare_request(request)
        fit_id, batch = uuid4().hex, uuid4().hex
        folder = STORAGE / "fits" / fit_id
        folder.mkdir(parents=True)
        directory = FILES / batch
        directory.mkdir(parents=True)
        path = directory / ("增量合并数据.csv" if merged["is_incremental"] else "历史拟合数据.csv")
        with path.open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(merged["records"][0]))
            writer.writeheader(); writer.writerows(merged["records"])
        info = register_paths(batch, [path])[0]
        dataset = {key: value for key, value in merged.items() if key not in {"records", "mapping"}}
        save_json(folder / "input.json", merged)
        with LOCK:
            FIT_JOBS[fit_id] = {"id": fit_id, "task_type": "history_fit", "status": "queued", "stage": "prepare", "created": time.time(),
                "request": request.model_dump(), "dataset": dataset, "parent_fit_id": request.parent_fit_id,
                "merged_file_id": info["id"], "merged_file": info, "trials": [],
                "message": "增量历史拟合已排队。" if merged["is_incremental"] else "历史拟合已排队。"}
            update_fit(fit_id)
            FIT_FUTURES[fit_id] = EXECUTOR.submit(execute_fit, fit_id, request, merged, info, parameters)
            return copy.deepcopy(FIT_JOBS[fit_id])
    except ValueError as error:
        raise HTTPException(400, str(error)) from error


def execute_fit(fit_id, request, merged, info, parameters):
    from .server import SETTINGS
    trials = []
    try:
        update_fit(fit_id, status="running", stage="solve", message="正在评估初始参数与全部历史压力观测…")
        def progress(trial, best):
            trials.append(trial)
            update_fit(fit_id, trials=list(trials),
                message=f"OPM 试算 {len(trials)}/{request.max_evaluations}；最佳压力 RMSE：{best['rmse_psi']:.3f} psi。" if best else f"OPM 试算 {len(trials)}/{request.max_evaluations}。")
        result = fit_parameters(SETTINGS, merged, info, parameters, request, progress)
        update_fit(fit_id, **result, status="completed", stage="complete",
                   message="参数更新已完成，已保留全部历史约束。" if merged["is_incremental"] else "历史拟合已完成。")
    except Exception as error:
        update_fit(fit_id, status="failed", stage="failed", message=str(error))


@router.get("/api/history-fit/{fit_id}")
def fit_status(fit_id: str):
    return get_fit(fit_id)


@router.get("/api/history-fit/{fit_id}/events")
async def fit_events(fit_id: str):
    get_fit(fit_id)
    async def events():
        last = ""
        while True:
            fit = get_fit(fit_id)
            body = json.dumps(fit, ensure_ascii=False)
            if body != last:
                yield "data: " + body + "\n\n"; last = body
            if fit["status"] in {"completed", "failed", "unknown"}:
                break
            await asyncio.sleep(.35)
    return StreamingResponse(events(), media_type="text/event-stream")


@router.get("/api/history-fit/{fit_id}/curves")
def fit_curves(fit_id: str):
    from .server import STORAGE
    fit = get_fit(fit_id)
    if fit["status"] != "completed":
        raise HTTPException(400, "拟合尚未完成。")
    merged = json.loads((STORAGE / "fits" / fit_id / "input.json").read_text(encoding="utf-8"))
    return {"observed": production_series(merged["records"], merged["mapping"], merged["well"]),
            "before": curves_from_result(fit["baseline_result"]), "after": curves_from_result(fit["best_result"]),
            "boundary_day": merged["cutoff_day"] if merged["is_incremental"] else None}


@router.get("/api/history-fit/{fit_id}/artifact/{name}")
def fit_artifact(fit_id: str, name: str):
    from .server import STORAGE, info_for
    fit = get_fit(fit_id)
    if name == "report.json":
        return FileResponse(STORAGE / "fits" / fit_id / "report.json", filename="历史拟合报告.json")
    if name == "merged.csv":
        return FileResponse(info_for(fit["merged_file_id"])[1], filename="合并井数据.csv")
    if name == "summary.csv" and fit.get("best_result"):
        return FileResponse(fit["best_result"]["artifacts"]["summary.csv"], filename="拟合后模拟结果.csv")
    raise HTTPException(404, "拟合输出不存在。")
