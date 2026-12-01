"""读取 OPM 的 SMSPEC / UNSMRY 输出，并保存 CSV；不调用大模型。"""

import csv
import struct
from pathlib import Path

import numpy as np


def read_records(path: Path):
    """Eclipse 二进制格式：关键字头 + 一个或多个 Fortran 数据块。"""
    with path.open("rb") as stream:
        first = stream.read(4)
        if len(first) != 4:
            raise ValueError("模拟输出文件为空或被截断。")
        endian = ">" if struct.unpack(">i", first)[0] == 16 else "<"
        stream.seek(0)

        def block():
            size_bytes = stream.read(4)
            if not size_bytes:
                return None
            if len(size_bytes) != 4:
                raise ValueError("二进制数据块头不完整。")
            size = struct.unpack(endian + "i", size_bytes)[0]
            if not 0 <= size <= 512 * 1024 * 1024:
                raise ValueError("二进制数据块长度不合法。")
            data, tail = stream.read(size), stream.read(4)
            if len(data) != size or len(tail) != 4 or struct.unpack(endian + "i", tail)[0] != size:
                raise ValueError("二进制数据块损坏或被截断。")
            return data

        while (header := block()) is not None:
            if len(header) != 16:
                raise ValueError("不支持的关键字头。")
            keyword = header[:8].decode("ascii").strip()
            count = struct.unpack(endian + "i", header[8:12])[0]
            kind = header[12:].decode("ascii")
            widths = {"INTE": 4, "LOGI": 4, "REAL": 4, "DOUB": 8, "CHAR": 8, "MESS": 0}
            width = widths.get(kind)
            if width is None and kind.startswith("C") and kind[1:].isdigit():
                width = int(kind[1:])
            if width is None or count < 0 or count * width > 512 * 1024 * 1024:
                raise ValueError("不支持的输出数组类型或长度。")
            data = bytearray()
            while len(data) < count * width:
                part = block()
                if part is None or not part:
                    raise ValueError("输出数组被截断。")
                data.extend(part)
            if len(data) != count * width:
                raise ValueError("输出数组长度与声明不一致。")
            if kind == "MESS":
                values = []
            elif kind == "CHAR" or kind.startswith("C"):
                values = [data[i:i + width].decode("ascii").strip() for i in range(0, len(data), width)]
            else:
                dtype = endian + {"INTE": "i4", "LOGI": "i4", "REAL": "f4", "DOUB": "f8"}[kind]
                values = np.frombuffer(data, dtype=dtype).copy()
            yield keyword, values


def export_summary(smspec: Path, destination: Path, expected_days: float | None = None) -> dict:
    specification = dict(read_records(smspec))
    keywords = list(specification["KEYWORDS"])
    units = list(specification["UNITS"])
    wells = specification.get("WGNAMES", specification.get("NAMES", [""] * len(keywords)))
    time_index = keywords.index("TIME")
    if units[time_index].upper() not in {"DAYS", "DAY"}:
        raise ValueError("当前结果读取器要求 TIME 单位为天。")
    rows = [np.asarray(value, dtype=float) for name, value in read_records(smspec.with_suffix(".UNSMRY")) if name == "PARAMS"]
    if not rows or any(len(row) != len(keywords) for row in rows):
        raise ValueError("没有完整的模拟时序输出。")
    data = np.stack(rows)
    if not np.isfinite(data).all():
        raise ValueError("输出存在 NaN 或无穷值。")
    # 同一报告时间重复出现时，保留最后一条。
    by_time = {float(row[time_index]): row for row in data}
    times = sorted(by_time)
    if times[-1] <= 0:
        raise ValueError("模拟没有推进时间，不能判定运行成功。")
    if expected_days is not None and abs(times[-1] - expected_days) > max(1e-5, expected_days * 1e-6):
        raise ValueError(f"实际结束于 {times[-1]} 天，没有覆盖要求的 {expected_days} 天。")
    # 入门界面只展示全场和井级曲线；不把有歧义的区域向量混在一起。
    selected = {}
    for i, keyword in enumerate(keywords):
        if keyword == "TIME" or not keyword.startswith(("F", "W")):
            continue
        name = f"{keyword}:{wells[i]}" if keyword.startswith("W") else keyword
        if name in selected:
            raise ValueError(f"输出向量名称重复，需完善编号读取规则：{name}")
        selected[name] = i
    with destination.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["time_days", *selected])
        for time_value in times:
            writer.writerow([time_value, *(float(by_time[time_value][i]) for i in selected.values())])
    return {
        "final_time_days": times[-1], "saved_points": len(times),
        "vectors": {name: {"value": float(by_time[times[-1]][i]), "unit": units[i]} for name, i in selected.items()},
        "checks": {"finite_output": True, "time_advanced": True, "requested_duration": expected_days is not None},
        "validation_scope": "检查执行完成、数值有限和已知要求的结束时间；不代表网格收敛、质量守恒或实际油藏准确性已验证。",
    }
