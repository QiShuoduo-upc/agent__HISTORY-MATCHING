"""本地网页 API：文件 → 列映射 → 模型 → 后台 OPM → 曲线。"""

import asyncio
import json
import math
import os
import re
import shutil
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path, PurePosixPath
from uuid import uuid4

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict
from starlette.concurrency import run_in_threadpool

from opm_agent.cases import SimulationParameters, prepare_existing, prepare_spe1, save_json
from opm_agent.config import Settings
from opm_agent.runner import check_environment, run_simulation
from .data_io import analyze_file, dataset_curves, guess_mapping, read_table
from .simulation import curves_from_result, prepare_production_case
from .conversations import ConversationSnapshot, list_conversations, read_conversation, save_conversation


ROOT = Path(__file__).resolve().parent
STORAGE = ROOT / "storage"
FILES = STORAGE / "files"
RUNS = STORAGE / "runs"
for directory in [FILES, RUNS, STORAGE / "jobs"]:
    directory.mkdir(parents=True, exist_ok=True)
SETTINGS = replace(Settings(), output_root=RUNS)
EXECUTOR = ThreadPoolExecutor(max_workers=1)
JOBS = {}
FUTURES = {}
CATALOG_LOCK = threading.RLock()
CONNECTION = {"api_key": "", "model": "deepseek-flash"}
app = FastAPI(title="井数据助手", docs_url="/api/docs")


@app.get("/api/health")
def health():
    return {"app": "strata-web", "version": "0.3", "pid": os.getpid(), "project": str(ROOT.parent), "features": ["conversations", "history_fit"]}


@app.middleware("http")
async def local_requests_only(request: Request, call_next):
    origin = request.headers.get("origin")
    if request.method not in {"GET", "HEAD", "OPTIONS"} and origin and origin != str(request.base_url).rstrip("/"):
        return JSONResponse({"detail": "只接受当前本地网页的操作。"}, status_code=403)
    return await call_next(request)


def read_catalog():
    file = STORAGE / "catalog.json"
    return json.loads(file.read_text(encoding="utf-8")) if file.exists() else []


def info_for(file_id: str):
    with CATALOG_LOCK:
        info = next((item for item in read_catalog() if item["id"] == file_id), None)
    if info is None:
        raise ValueError("文件不存在，请重新导入。")
    path = FILES / info["batch"] / info["name"]
    return info, path


def load_data(file_id: str):
    info, path = info_for(file_id)
    data_file = STORAGE / (file_id + ".json")
    return info, json.loads(data_file.read_text(encoding="utf-8")) if data_file.exists() else None


def safe_relative(name: str) -> str:
    path = PurePosixPath(name.replace("\\", "/"))
    if path.is_absolute() or not path.parts or any(part in {"..", "."} or ":" in part for part in path.parts):
        raise ValueError("文件路径不合法。")
    return str(path)


def register_paths(batch: str, paths: list[Path]) -> list[dict]:
    root = FILES / batch
    entries = []
    for path in paths:
        file_id = uuid4().hex
        info, data = analyze_file(path, file_id, path.relative_to(root).as_posix())
        info["batch"] = batch
        if data is not None:
            save_json(STORAGE / (file_id + ".json"), data)
        entries.append(info)
    with CATALOG_LOCK:
        catalog = read_catalog()
        catalog.extend(entries)
        (STORAGE / "catalog.json").write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8")
    return entries


@app.get("/api/workspace")
def workspace():
    with CATALOG_LOCK:
        files = read_catalog()
    jobs = []
    for path in sorted((STORAGE / "jobs").glob("*.json"), key=lambda path: path.stat().st_mtime, reverse=True)[:30]:
        job = json.loads(path.read_text(encoding="utf-8"))
        if job["status"] in {"queued", "running"} and job["id"] not in FUTURES:
            job = {**job, "status": "unknown", "message": "服务已重新启动，请查看上次运行日志核实状态。"}
        jobs.append(job)
    from .fit_api import list_fits
    return {"files": files, "jobs": jobs, "fits": list_fits(), "connection": {"configured": bool(CONNECTION["api_key"]), "model": CONNECTION["model"]}}


@app.get("/api/environment")
async def environment():
    return await run_in_threadpool(check_environment, SETTINGS)


@app.post("/api/upload")
async def upload(files: list[UploadFile] = File(...), paths: str = Form("[]")):
    batch = uuid4().hex
    directory = FILES / batch
    directory.mkdir()
    saved = []
    total = 0
    try:
        relatives = json.loads(paths)
        for i, upload_file in enumerate(files):
            name = safe_relative(relatives[i] if i < len(relatives) else upload_file.filename or "file")
            destination = directory / name
            if destination.exists():
                raise ValueError("同批文件存在重复路径。")
            destination.parent.mkdir(parents=True, exist_ok=True)
            with destination.open("wb") as target:
                while chunk := await upload_file.read(1024 * 1024):
                    total += len(chunk)
                    if total > 150 * 1024 * 1024:
                        raise ValueError("一批文件最多 150 MB。")
                    target.write(chunk)
            if destination.suffix.lower() == ".zip":
                unpacked = directory / (destination.stem + "_files")
                with zipfile.ZipFile(destination) as archive:
                    members = [member for member in archive.infolist() if not member.is_dir()]
                    if len(members) > 500 or sum(member.file_size for member in members) > 300 * 1024 * 1024:
                        raise ValueError("压缩包超过 500 个文件或解压后超过 300 MB。")
                    for member in members:
                        relative = safe_relative(member.filename)
                        path = unpacked / relative
                        path.parent.mkdir(parents=True, exist_ok=True)
                        if path.exists():
                            raise ValueError("压缩包中存在重复路径。")
                        with archive.open(member) as source, path.open("wb") as target:
                            shutil.copyfileobj(source, target)
                        saved.append(path)
            else:
                saved.append(destination)
        entries = await run_in_threadpool(register_paths, batch, saved)
        return {"files": entries, "batch": batch}
    except (ValueError, zipfile.BadZipFile, json.JSONDecodeError) as error:
        raise HTTPException(400, str(error)) from error


@app.get("/api/files/{file_id}/curves")
def file_curves(file_id: str, well: str = ""):
    try:
        info, data = load_data(file_id)
        if data is None:
            return {"x": [], "series": {}, "note": info["note"]}
        return dataset_curves(info, data, well)
    except ValueError as error:
        raise HTTPException(404, str(error)) from error


@app.get("/api/files/{file_id}/download")
def file_download(file_id: str):
    try:
        info, path = info_for(file_id)
        return FileResponse(path, filename=path.name)
    except ValueError as error:
        raise HTTPException(404, str(error)) from error


@app.post("/api/files/{file_id}/mapping")
def map_file(file_id: str, mapping: dict):
    try:
        info, path = info_for(file_id)
        columns, records, sheets = read_table(path, mapping.get("sheet"))
        for name in ["time", "well", "oil", "pressure", "water_cut"]:
            if mapping.get(name) and mapping[name] not in columns:
                raise ValueError("选择的列不在工作表中。")
        if not mapping.get("time"):
            raise ValueError("请选择时间或日期列。")
        if mapping.get("time_unit") not in {"days", "date"}:
            raise ValueError("时间格式必须是日期或相对天数。")
        if mapping.get("oil_unit", "") not in {"", "m3/day", "STB/day"} or mapping.get("pressure_unit", "") not in {"", "psi", "bar", "MPa"}:
            raise ValueError("请选择支持的产油率和压力单位。")
        data = {"columns": columns, "records": records, "sheets": sheets, "mapping": mapping}
        save_json(STORAGE / (file_id + ".json"), data)
        info.update(columns=columns, rows=len(records), sheets=sheets, mapping=mapping, preview=records[:8],
                    wells=sorted({str(row[mapping["well"]]) for row in records if mapping.get("well") and row.get(mapping["well"]) is not None}),
                    status="parsed", note="字段与单位已确认。")
        with CATALOG_LOCK:
            catalog = read_catalog()
            catalog = [info if item["id"] == file_id else item for item in catalog]
            (STORAGE / "catalog.json").write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8")
        return info
    except (ValueError, OSError) as error:
        raise HTTPException(400, str(error)) from error


@app.get("/api/files/{file_id}/sheet")
def preview_sheet(file_id: str, name: str):
    try:
        info, path = info_for(file_id)
        if info["kind"] != "production":
            raise ValueError("请选择表格文件。")
        columns, records, sheets = read_table(path, name)
        return {"columns": columns, "preview": records[:8], "mapping": {**guess_mapping(columns), "sheet": name}, "sheets": sheets}
    except (ValueError, OSError) as error:
        raise HTTPException(400, str(error)) from error


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: str = "spe1"
    file_id: str = ""
    well: str = ""
    days: float = 90
    permeability_multiplier: float = 1
    porosity: float = 0.3
    oil_rate_stb_day: float = 20000
    gas_rate_mscf_day: float = 100000
    producer_bhp_psi: float = 1000


def update_job(job_id, **changes):
    JOBS[job_id].update(changes)
    save_json(STORAGE / "jobs" / (job_id + ".json"), JOBS[job_id])


def execute_job(job_id: str, request: RunRequest):
    try:
        update_job(job_id, status="running", stage="prepare", message="正在准备模型与井控…")
        if request.mode == "uploaded":
            info, path = info_for(request.file_id)
            if path.suffix.lower() != ".data":
                raise ValueError("请选择主 DATA 模型文件。")
            prepared = prepare_existing(RUNS, str(path))
        else:
            parameters = SimulationParameters(**{name: value for name, value in request.model_dump().items() if name in SimulationParameters.__dataclass_fields__})
            if request.file_id:
                info, data = load_data(request.file_id)
                if info["kind"] != "production" or data is None:
                    raise ValueError("请选择生产表格作为井控，或切换为已有 DATA 模型。")
                well = request.well or (info.get("wells") or [""])[0]
                prepared = prepare_production_case(RUNS, info, data, well, parameters)
            else:
                prepared = prepare_spe1(RUNS, parameters)
        update_job(job_id, run_id=prepared["run_id"], stage="solve", message="OPM Flow 正在求解…", model_description=prepared["description"])
        result = run_simulation(SETTINGS, prepared["run_id"])
        if result["status"] != "completed":
            update_job(job_id, status="failed", stage="failed", message=result.get("error", "OPM 未完成。"), result=result)
            return
        update_job(job_id, status="completed", stage="complete", message="模拟已完成，曲线已就绪。", result=result)
    except Exception as error:
        update_job(job_id, status="failed", stage="failed", message=str(error))


def start_job(request: RunRequest):
    if request.mode not in {"spe1", "uploaded"}:
        raise ValueError("未知模型类型。")
    if request.mode == "spe1":
        SimulationParameters(**{name: value for name, value in request.model_dump().items() if name in SimulationParameters.__dataclass_fields__}).validate()
    if request.file_id:
        info_for(request.file_id)
    job_id = uuid4().hex
    JOBS[job_id] = {"id": job_id, "status": "queued", "stage": "queued", "message": "模拟任务已提交。", "created": time.time(), "request": request.model_dump()}
    save_json(STORAGE / "jobs" / (job_id + ".json"), JOBS[job_id])
    FUTURES[job_id] = EXECUTOR.submit(execute_job, job_id, request)
    return JOBS[job_id].copy()


@app.post("/api/run")
def run(request: RunRequest):
    try:
        return start_job(request)
    except ValueError as error:
        raise HTTPException(400, str(error)) from error


def get_job(job_id: str):
    if not re.fullmatch(r"[a-f0-9]{32}", job_id):
        raise HTTPException(404, "任务不存在。")
    file = STORAGE / "jobs" / (job_id + ".json")
    if job_id in JOBS:
        return JOBS[job_id].copy()
    if file.exists():
        job = json.loads(file.read_text(encoding="utf-8"))
        if job["status"] in {"queued", "running"} and job_id not in FUTURES:
            job.update(status="unknown", message="服务已重新启动，请查看上次日志核实状态后再运行。")
        return job
    raise HTTPException(404, "任务不存在。")


@app.get("/api/jobs/{job_id}")
def job_status(job_id: str):
    return get_job(job_id)


@app.get("/api/jobs/{job_id}/events")
async def job_events(job_id: str):
    get_job(job_id)
    async def events():
        last = ""
        while True:
            job = get_job(job_id)
            body = json.dumps(job, ensure_ascii=False)
            if body != last:
                yield "data: " + body + "\n\n"
                last = body
            if job["status"] in {"completed", "failed", "unknown"}:
                break
            await asyncio.sleep(0.3)
    return StreamingResponse(events(), media_type="text/event-stream")


@app.get("/api/jobs/{job_id}/curves")
def job_curves(job_id: str, well: str = ""):
    job = get_job(job_id)
    if job["status"] != "completed":
        raise HTTPException(400, "任务尚未完成。")
    return curves_from_result(job["result"], well)


@app.get("/api/jobs/{job_id}/artifact/{name}")
def artifact(job_id: str, name: str):
    job = get_job(job_id)
    if name not in {"summary.csv", "flow.log", "request.json", "result.json"} or not job.get("run_id"):
        raise HTTPException(404, "文件不存在。")
    path = RUNS / job["run_id"] / name
    if not path.is_file():
        raise HTTPException(404, "文件尚未生成。")
    return FileResponse(path, filename=name)


@app.get("/api/jobs/{job_id}/log")
def readable_log(job_id: str):
    job = get_job(job_id)
    path = RUNS / job.get("run_id", "missing") / "flow.log"
    if not path.is_file():
        return {"text": job["message"]}
    raw = path.read_bytes()
    # WSL 偶尔先以 UTF-16 输出启动提示，再以 UTF-8 输出 Flow 日志。
    # 分段解码，避免中文提示和空字符污染日志；原始日志仍可下载。
    marker = raw.find(b"**********")
    if marker > 0 and b"\x00" in raw[:marker]:
        prefix = raw[:marker].decode("utf-16-le", errors="replace")
        text = prefix.strip() + "\n\n" + raw[marker:].decode("utf-8", errors="replace")
    else:
        text = raw.decode("utf-8-sig", errors="replace")
    return {"text": text[-50000:]}


@app.get("/api/example")
def example_file():
    return FileResponse(ROOT / "examples" / "well-production.csv", filename="SPE1-示例井.csv")


@app.post("/api/settings")
def settings(payload: dict):
    if "api_key" in payload:
        CONNECTION["api_key"] = str(payload["api_key"]).strip()
    CONNECTION["model"] = str(payload.get("model", "deepseek-flash")).strip() or "deepseek-flash"
    return {"configured": bool(CONNECTION["api_key"]), "model": CONNECTION["model"]}


@app.post("/api/chat")
async def chat(payload: dict):
    from .chat import chat_events
    return StreamingResponse(chat_events(payload), media_type="text/event-stream")


@app.get("/api/conversations")
def conversations():
    return {"conversations": list_conversations(STORAGE)}


@app.get("/api/conversations/{conversation_id}")
def conversation(conversation_id: str):
    try:
        saved = read_conversation(STORAGE, conversation_id)
        if saved is None:
            raise HTTPException(404, "对话不存在。")
        return saved
    except ValueError as error:
        raise HTTPException(400, str(error)) from error


@app.put("/api/conversations/{conversation_id}")
def store_conversation(conversation_id: str, snapshot: ConversationSnapshot):
    try:
        return save_conversation(STORAGE, conversation_id, snapshot)
    except ValueError as error:
        raise HTTPException(400, str(error)) from error


from .fit_api import router as fit_router
app.include_router(fit_router)
app.mount("/", StaticFiles(directory=ROOT / "static", html=True), name="web")
