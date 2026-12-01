"""只通过固定参数调用 OPM Flow，不执行模型生成的 shell 命令。"""

import json
import os
import re
import subprocess
import time
from pathlib import Path

from .cases import get_run_folder, save_json
from .config import Settings
from .summary import export_summary


def linux_path(path: Path) -> str:
    absolute = str(path.resolve())
    match = re.match(r"^([A-Za-z]):[\\/](.*)", absolute)
    if match:
        return f"/mnt/{match[1].lower()}/" + match[2].replace("\\", "/")
    return absolute


def decode_output(data: bytes) -> str:
    return data.decode("utf-16-le" if b"\x00" in data[:100] else "utf-8", errors="replace").strip()


def check_environment(settings: Settings) -> dict:
    command = [settings.flow_executable, "--version"]
    if os.name == "nt":
        command = ["wsl.exe", "-d", settings.wsl_distribution, "--", *command]
    try:
        process = subprocess.run(command, capture_output=True, timeout=25,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if process.returncode:
            return {"available": False, "message": decode_output(process.stderr or process.stdout)}
        return {"available": True, "version": decode_output(process.stdout), "distribution": settings.wsl_distribution}
    except (OSError, subprocess.TimeoutExpired) as error:
        return {"available": False, "message": str(error)}


def run_simulation(settings: Settings, run_id: str) -> dict:
    folder = get_run_folder(settings.output_root, run_id)
    result_file = folder / "result.json"
    if result_file.exists():
        return json.loads(result_file.read_text(encoding="utf-8"))
    # 工具可能被模型并行调用。独占文件保证同一输入只启动一个 OPM 进程。
    lock = folder / "running.lock"
    try:
        handle = lock.open("x", encoding="utf-8")
    except FileExistsError:
        return {"run_id": run_id, "status": "running", "message": "该模拟已在运行，请等待结果。"}
    try:
        handle.close()
        return _run_prepared(settings, run_id, folder)
    finally:
        lock.unlink(missing_ok=True)


def _run_prepared(settings: Settings, run_id: str, folder: Path) -> dict:
    request = json.loads((folder / "request.json").read_text(encoding="utf-8"))
    # 一次运行编号只执行一次。重复调用只读取结果，避免模型误触发重复模拟。
    result_file = folder / "result.json"
    if result_file.exists():
        return json.loads(result_file.read_text(encoding="utf-8"))
    if request["status"] != "prepared":
        raise ValueError("该运行已启动过但没有完成，请查看日志或准备新运行。")
    deck = folder / "model" / request["deck_name"]
    output = folder / "output"
    output.mkdir(exist_ok=False)
    command = ["timeout", "--kill-after=5s", f"{settings.timeout_seconds}s", "env", "OMP_NUM_THREADS=2",
               settings.flow_executable, linux_path(deck), "--output-dir=" + linux_path(output)]
    if os.name == "nt":
        command = ["wsl.exe", "-d", settings.wsl_distribution, "--", *command]
    started = time.monotonic()
    request["status"] = "running"
    save_json(folder / "request.json", request)
    save_json(folder / "command.json", {"command": command})
    result = {"run_id": run_id, "status": "failed", "case": request["case"], "parameters": request["parameters"]}
    try:
        with (folder / "flow.log").open("wb") as log:
            process = subprocess.run(command, cwd=deck.parent, stdout=log, stderr=subprocess.STDOUT,
                                     timeout=settings.timeout_seconds + 20,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        result["returncode"] = process.returncode
        if process.returncode != 0:
            raise RuntimeError(f"OPM Flow 退出码 {process.returncode}，请查看 flow.log。")
        summary = output / (deck.stem + ".SMSPEC")
        expected = request["parameters"].get("days")
        result.update(export_summary(summary, folder / "summary.csv", expected))
        result["status"] = "completed"
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.TimeoutExpired) as error:
        result["error"] = str(error)
    result["elapsed_seconds"] = round(time.monotonic() - started, 3)
    result["artifacts"] = {name: str(folder / name) for name in ["request.json", "command.json", "flow.log"]}
    if result["status"] == "completed":
        result["artifacts"]["summary.csv"] = str(folder / "summary.csv")
    save_json(result_file, result)
    request["status"] = result["status"]
    save_json(folder / "request.json", request)
    return result
