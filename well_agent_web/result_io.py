"""把 OPM 汇总输出统一为图表数据，井级结果与全场结果分别选择。"""

from pathlib import Path

import pandas as pd


def summary_curves(csv_path: Path, metadata: dict, well: str = "") -> dict:
    frame = pd.read_csv(csv_path)
    vectors = metadata.get("vectors", {})
    wells = sorted({name.split(":", 1)[1] for name in frame if name.startswith("W") and ":" in name})
    producers = [name.split(":", 1)[1] for name in frame if name.startswith("WOPR:")]
    selected = well if well in wells or well == "__field__" else "PROD" if "PROD" in wells else next(iter(producers or wells), "__field__")
    candidates = {
        "oil": ("WOPR", "FOPR", "产油率"),
        "pressure": ("WBHP", "FPR", "井底压力" if selected != "__field__" else "平均地层压力"),
        "cumulative": ("WOPT", "FOPT", "累计产油"),
        "gas": ("WGPR", "FGPR", "产气率"),
        "water": ("WWPR", "FWPR", "产水率"),
        "water_cut": ("WWCT", "FWCT", "含水率"),
    }
    series = {}
    for key, (prefix, field, label) in candidates.items():
        column = field if selected == "__field__" else f"{prefix}:{selected}"
        if column in frame:
            series[key] = {"label": label, "unit": vectors.get(column, {}).get("unit", ""),
                           "values": frame[column].tolist(), "vector": column}
    # 保留其他输出向量的入口，不把另一口井的压力补进当前井。
    if not series:
        columns = [name for name in frame if name != "time_days" and
                   (name.endswith(":" + selected) or selected == "__field__" and ":" not in name)]
        for column in columns[:8]:
            series[column] = {"label": column, "unit": vectors.get(column, {}).get("unit", ""), "values": frame[column].tolist()}
    return {"x": frame["time_days"].tolist(), "series": series, "x_label": "时间 / 天",
            "well": selected, "wells": wells, "has_field": any(name.startswith("F") for name in frame)}
