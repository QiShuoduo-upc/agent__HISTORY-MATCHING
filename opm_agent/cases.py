"""按明确规则准备输入文件；大模型只选择参数，不自由编写物理模型。"""

import hashlib
import json
import math
import re
import shutil
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from .config import ROOT


@dataclass(frozen=True)
class SimulationParameters:
    """SPE1 使用 FIELD 单位制：天、mD、psi、STB/天、Mscf/天。"""

    days: float = 365.0
    report_step_days: float = 30.0
    permeability_multiplier: float = 1.0
    porosity: float = 0.3
    oil_rate_stb_day: float = 20000.0
    gas_rate_mscf_day: float = 100000.0
    producer_bhp_psi: float = 1000.0

    def validate(self) -> None:
        bounds = {
            "days": (0.01, 3650),
            "report_step_days": (0.01, 365),
            "permeability_multiplier": (0.01, 100),
            "porosity": (0.01, 0.8),
            "oil_rate_stb_day": (1, 100000),
            "gas_rate_mscf_day": (0, 1000000),
            "producer_bhp_psi": (14.7, 4800),
        }
        for name, (lower, upper) in bounds.items():
            value = getattr(self, name)
            if isinstance(value, bool) or not math.isfinite(value) or not lower <= value <= upper:
                raise ValueError(f"{name} 必须是 {lower} 到 {upper} 之间的有限数值。")
        if math.ceil(self.days / self.report_step_days) > 500:
            raise ValueError("输出时间点超过 500 个，请增大输出间隔。")


def save_json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def get_run_folder(output_root: Path, run_id: str) -> Path:
    """模型只传递运行编号，不能构造任意输出路径。"""
    if not re.fullmatch(r"\d{8}-\d{6}-[a-f0-9]{8}", run_id):
        raise ValueError("运行编号格式不正确。请使用工具返回的 run_id。")
    folder = output_root / run_id
    if not (folder / "request.json").is_file():
        raise ValueError("找不到这次运行。")
    return folder


def new_run(output_root: Path) -> Path:
    output_root.mkdir(parents=True, exist_ok=True)
    run_id = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid4().hex[:8]
    folder = output_root / run_id
    (folder / "model").mkdir(parents=True)
    return folder


def prepare_spe1(output_root: Path, parameters: SimulationParameters) -> dict:
    parameters.validate()
    source = ROOT / "examples" / "SPE1CASE1.DATA"
    text = source.read_text(encoding="utf-8")
    # 每处必须恰好匹配一次；模板变动后不能悄悄生成不同的模型。
    changes = [
        (r"(?m)^\s*300\*0\.3\s*/", f" 300*{parameters.porosity:.12g} /"),
        (r"(?m)^PROPS\s*$", "MULTIPLY\n"
         + "\n".join(f" {axis} {parameters.permeability_multiplier:.12g} /" for axis in ["PERMX", "PERMY", "PERMZ"])
         + "\n/\n\nPROPS"),
        (r"(?m)^\s*'PROD' 'OPEN' 'ORAT' 20000 4\* 1000 /", 
         f" 'PROD' 'OPEN' 'ORAT' {parameters.oil_rate_stb_day:.12g} 4* {parameters.producer_bhp_psi:.12g} /"),
        (r"(?m)^\s*'INJ'\s*'GAS'\s*'OPEN'\s*'RATE'\s*100000 1\* 9014 /",
         f" 'INJ' 'GAS' 'OPEN' 'RATE' {parameters.gas_rate_mscf_day:.12g} 1* 9014 /"),
    ]
    # 最后一个报告步取剩余天数，准确结束在用户要求的时间。
    full_steps = int(parameters.days // parameters.report_step_days)
    steps = [parameters.report_step_days] * full_steps
    remainder = parameters.days - sum(steps)
    if remainder > 1e-8:
        steps.append(remainder)
    changes.append((r"(?ms)^TSTEP\s*\n.*?^END\s*$", "TSTEP\n " + " ".join(f"{step:.12g}" for step in steps) + " /\n\nEND\n"))
    for pattern, replacement in changes:
        text, count = re.subn(pattern, lambda match: replacement, text)
        if count != 1:
            raise ValueError("SPE1 模板结构发生变化，停止生成，请检查 cases.py。")
    folder = new_run(output_root)
    deck = folder / "model" / "SPE1CASE1.DATA"
    deck.write_text(text, encoding="utf-8")
    request = {
        "run_id": folder.name, "case": "SPE1", "status": "prepared",
        "deck_name": deck.name, "parameters": asdict(parameters), "unit_system": "FIELD",
        "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
        "description": "公开 SPE1 三层、300 网格、气体注入井 INJ 和采油井 PROD。未修改的流体和岩石模型沿用 SPE1。",
    }
    save_json(folder / "request.json", request)
    return request


def prepare_existing(output_root: Path, deck_path: str) -> dict:
    """复制已有 DATA 及其 INCLUDE 文件；原文件不会被修改。"""
    source = Path(deck_path).expanduser().resolve()
    if source.suffix.upper() != ".DATA" or not source.is_file():
        raise ValueError("请提供存在的 .DATA 文件的绝对路径。")
    source_root = source.parent
    files: dict[Path, str] = {}

    def collect(path: Path) -> None:
        resolved = path.resolve()
        if not resolved.is_relative_to(source_root):
            raise ValueError("当前版本要求 INCLUDE 文件位于主 DATA 文件所在目录或子目录，请先整理模型。")
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"模型引用文件不存在或是符号链接：{path.name}")
        if resolved in files:
            return
        if len(files) >= 300 or path.stat().st_size > 100 * 1024 * 1024:
            raise ValueError("模型文件过多或过大，超过入门版限制。")
        text = path.read_text(encoding="utf-8-sig")
        files[resolved] = text
        uncommented = re.sub(r"--[^\n]*", "", text)
        for reference in re.findall(r"(?im)^\s*INCLUDE\s*\n?\s*['\"]([^'\"]+)['\"]\s*/", uncommented):
            collect(source_root / reference.replace("\\", "/"))

    collect(source)
    # 外部重启、导入网格等还需要相应二进制文件，不能只复制 DATA 就声称可运行。
    combined = "\n".join(re.sub(r"--[^\n]*", "", text) for text in files.values())
    if re.search(r"(?im)^\s*(RESTART|GDFILE|IMPORT)\b", combined):
        raise ValueError("当前版本暂不支持引用外部重启或二进制网格文件的模型。")
    if len(re.findall(r"(?im)^\s*INCLUDE\b", combined)) != sum(
        len(re.findall(r"(?im)^\s*INCLUDE\s*\n?\s*['\"]([^'\"]+)['\"]\s*/", re.sub(r"--[^\n]*", "", t))) for t in files.values()
    ):
        raise ValueError("INCLUDE 路径格式无法识别，请使用单引号包围路径。")
    folder = new_run(output_root)
    for path in files:
        destination = folder / "model" / path.relative_to(source_root)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, destination)
    request = {
        "run_id": folder.name, "case": "existing", "status": "prepared",
        "deck_name": source.name, "source_deck": str(source),
        "copied_files": len(files), "parameters": {},
        "description": "运行用户提供的已有模型副本，不修改其物理参数。",
    }
    save_json(folder / "request.json", request)
    return request
