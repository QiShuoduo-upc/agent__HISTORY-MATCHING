"""文件识别、表格映射和曲线读取。上传成功与可用于模拟是两个不同状态。"""

import json
import math
import re
from pathlib import Path

import numpy as np
import pandas as pd


TABLE_EXTENSIONS = {".csv", ".xlsx", ".xls", ".tsv"}
MODEL_EXTENSIONS = {".data", ".inc", ".include", ".grdecl"}
RESULT_EXTENSIONS = {".smspec", ".unsmry", ".egrid", ".unrst", ".init", ".rsm", ".prt"}


def clean_value(value):
    if value is None or pd.isna(value):
        return None
    if isinstance(value, (float, np.floating)):
        return float(value) if math.isfinite(value) else None
    if isinstance(value, (int, np.integer)):
        return int(value)
    return str(value)


def read_table(path: Path, sheet: str | None = None) -> tuple[list[str], list[dict], list[str]]:
    sheets = []
    if path.suffix.lower() in {".xls", ".xlsx"}:
        with pd.ExcelFile(path) as book:
            sheets = book.sheet_names
            frame = pd.read_excel(book, sheet_name=sheet or sheets[0])
    else:
        for encoding in ["utf-8-sig", "gb18030"]:
            try:
                frame = pd.read_csv(path, encoding=encoding, sep=None, engine="python")
                break
            except UnicodeDecodeError:
                continue
        else:
            raise ValueError("无法读取表格编码，请保存为 UTF-8 CSV。")
    if frame.empty or len(frame.columns) < 2:
        raise ValueError("表格至少需要一行数据和两列。")
    if len(frame) > 100000:
        raise ValueError("单个表格最多读取 100000 行，请先拆分文件。")
    if len(frame.columns) > 150:
        raise ValueError("表格列数超过 150，请先保留需要的工作表和字段。")
    columns = [str(column).strip() for column in frame.columns]
    if len(set(columns)) != len(columns):
        raise ValueError("表格存在重复列名，请先为每列指定唯一名称。")
    frame.columns = columns
    records = [{key: clean_value(value) for key, value in row.items()} for row in frame.to_dict("records")]
    return columns, records, sheets


def guess_mapping(columns: list[str]) -> dict:
    mapping = {"time": "", "well": "", "oil": "", "pressure": "", "water_cut": "",
               "oil_unit": "", "pressure_unit": "", "time_unit": "days"}
    for column in columns:
        name = re.sub(r"[\s\[\]()]", "", column.lower())
        if name in {"well", "well_name", "wellname", "井名", "井号", "井名称"}:
            mapping["well"] = column
        if name in {"date", "datetime", "time", "time_days", "days", "日期", "时间", "天数"}:
            mapping["time"] = column
            mapping["time_unit"] = "date" if name in {"date", "datetime", "日期"} else "days"
        if name in {"oil_rate", "oil_rate_stb_day", "oil_rate_m3_day", "wopr", "产油量", "产油率", "日产油", "日产油量"} or name.startswith("oil_rate_"):
            mapping["oil"] = column
            mapping["oil_unit"] = "STB/day" if "stb" in name else "m3/day" if "m3" in name or "m³" in name else ""
        if name in {"pressure", "bhp", "bhp_psi", "bhp_bar", "pressure_bar", "pressure_mpa", "wbhp", "井底压力", "压力"} or name.startswith(("bhp_", "pressure_")):
            mapping["pressure"] = column
            mapping["pressure_unit"] = "psi" if "psi" in name else "bar" if "bar" in name else "MPa" if "mpa" in name else ""
        if name in {"water_cut", "watercut", "wwct", "含水率"}:
            mapping["water_cut"] = column
    return mapping


def production_series(records: list[dict], mapping: dict, well: str = "") -> dict:
    time_column = mapping.get("time")
    if not time_column:
        return {"x": [], "series": {}, "well": well, "x_label": "时间 / 天"}
    if mapping.get("well") and well:
        records = [row for row in records if str(row.get(mapping["well"], "")) == well]
    points = []
    origin = None
    if mapping.get("time_unit") == "date":
        dates = pd.to_datetime([row.get(time_column) for row in records], errors="coerce")
        valid = dates[~dates.isna()]
        if len(valid):
            origin = valid.min()
    for row in records:
        try:
            if origin is not None:
                day = (pd.to_datetime(row[time_column]) - origin).total_seconds() / 86400
            else:
                day = float(row[time_column])
            if not math.isfinite(day):
                continue
            point = {"day": day}
            for name in ["oil", "pressure", "water_cut"]:
                column = mapping.get(name)
                if column:
                    try:
                        number = float(row[column])
                        point[name] = number if math.isfinite(number) else None
                    except (TypeError, ValueError):
                        point[name] = None
            points.append(point)
        except (ValueError, TypeError, KeyError):
            continue
    points.sort(key=lambda row: row["day"])
    if not points:
        return {"x": [], "series": {}, "well": well, "x_label": "时间 / 天"}
    names = {"oil": ("产油量", mapping.get("oil_unit") or "单位待确认"),
             "pressure": ("井底压力", mapping.get("pressure_unit") or "单位待确认"),
             "water_cut": ("含水率", "原始单位")}
    series = {name: {"label": label, "unit": unit, "values": [row.get(name) for row in points]}
              for name, (label, unit) in names.items() if any(row.get(name) is not None for row in points)}
    start_day = points[0]["day"]
    return {"x": [row["day"] - start_day for row in points], "series": series, "well": well,
            "x_label": "时间 / 天", "origin_date": str(origin) if origin is not None else None}


def analyze_file(path: Path, file_id: str, relative_name: str) -> tuple[dict, dict | None]:
    extension = path.suffix.lower()
    info = {"id": file_id, "name": relative_name, "extension": extension, "size": path.stat().st_size,
            "kind": "attachment", "status": "stored", "label": "工程附件", "note": "文件已保留，当前版本暂未接入该格式的解析器。"}
    data = None
    try:
        if extension in TABLE_EXTENSIONS:
            columns, records, sheets = read_table(path)
            mapping = guess_mapping(columns)
            mapping["sheet"] = sheets[0] if sheets else ""
            wells = sorted({str(row.get(mapping["well"])) for row in records if mapping["well"] and row.get(mapping["well"]) is not None})
            data = {"columns": columns, "records": records, "sheets": sheets, "mapping": mapping}
            info.update(kind="production", status="parsed", label="生产数据", columns=columns, rows=len(records),
                        wells=wells, sheets=sheets, mapping=mapping, preview=records[:8], note="数据已读取，可确认列映射与单位后使用。")
        elif extension == ".las":
            import lasio
            las = lasio.read(str(path))
            columns = [curve.mnemonic for curve in las.curves]
            records = [{column: clean_value(value) for column, value in zip(columns, row)} for row in las.data]
            if not records:
                raise ValueError("LAS 文件没有曲线采样。")
            if len(records) > 100000:
                raise ValueError("首版最多显示 100000 个测井采样点，请先按深度拆分。")
            data = {"columns": columns, "records": records,
                    "units": {curve.mnemonic: curve.unit for curve in las.curves}}
            info.update(kind="log", status="parsed", label="测井曲线", columns=columns, rows=len(records),
                        preview=records[:8], note="LAS 曲线已读取，可选择曲线查看。")
        elif extension in MODEL_EXTENSIONS:
            info.update(kind="model", label="OPM 主模型" if extension == ".data" else "模型参数", note="输入文件已保存；主 DATA 与引用文件齐全后可调用 OPM。")
            if extension == ".data":
                text = path.read_text(encoding="utf-8-sig")
                info["status"] = "ready"
                info["references"] = re.findall(r"(?im)^\s*INCLUDE\s*\n?\s*['\"]([^'\"]+)['\"]", re.sub(r"--[^\n]*", "", text))
        elif extension in RESULT_EXTENSIONS:
            info.update(kind="result", label="模拟输出", note="原始输出已保存。成对导入同名 SMSPEC 与 UNSMRY 可查看汇总曲线；三维网格与重启场暂仅保存。")
            if extension == ".smspec":
                from opm_agent.summary import export_summary
                paired = path.with_suffix(".UNSMRY")
                if paired.is_file():
                    csv_path = path.parent / ("strata_summary_" + file_id + ".csv")
                    metadata = export_summary(path, csv_path)
                    columns, records, _ = read_table(csv_path)
                    wells = sorted({name.split(":", 1)[1] for name in columns if name.startswith("W") and ":" in name})
                    data = {"csv_path": str(csv_path), "metadata": metadata}
                    info.update(status="parsed", rows=len(records), columns=columns, wells=wells,
                                preview=records[:8], note="已读取 SMSPEC / UNSMRY 汇总曲线，数值来自上传的模拟结果。")
        elif extension in {".txt", ".json", ".md", ".prn"}:
            info.update(note="文本附件已保存。", text_preview=path.read_text(encoding="utf-8", errors="replace")[:4000])
    except Exception as error:
        info.update(status="error", note=f"文件已保存，解析未完成：{error}")
    return info, data


def dataset_curves(info: dict, data: dict, well: str = "") -> dict:
    if info["kind"] == "result":
        from .result_io import summary_curves
        return summary_curves(Path(data["csv_path"]), data["metadata"], well)
    if info["kind"] == "production":
        return production_series(data["records"], data["mapping"], well or (info.get("wells") or [""])[0])
    if info["kind"] == "log":
        columns = data["columns"]
        return {"x": [row[columns[0]] for row in data["records"]], "x_label": f"深度 / {data['units'].get(columns[0], '')}",
                "series": {column: {"label": column, "unit": data["units"].get(column, ""), "values": [row[column] for row in data["records"]]} for column in columns[1:]}}
    return {"x": [], "series": {}}
