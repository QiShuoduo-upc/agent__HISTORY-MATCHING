import struct

import pytest

from opm_agent.summary import export_summary, read_records


def block(payload):
    return struct.pack(">i", len(payload)) + payload + struct.pack(">i", len(payload))


def record(name, kind, values):
    if kind == "CHAR":
        data = b"".join(item.encode("ascii").ljust(8) for item in values)
    else:
        data = struct.pack(">" + "f" * len(values), *values)
    header = name.encode("ascii").ljust(8) + struct.pack(">i", len(values)) + kind.encode("ascii")
    return block(header) + block(data)


def test_export_uses_time_keyword_and_checks_duration(tmp_path):
    spec = tmp_path / "MODEL.SMSPEC"
    spec.write_bytes(record("KEYWORDS", "CHAR", ["FOPR", "TIME"]) + record("UNITS", "CHAR", ["STB/DAY", "DAYS"]))
    spec.with_suffix(".UNSMRY").write_bytes(record("PARAMS", "REAL", [100, 1]) + record("PARAMS", "REAL", [90, 2]))
    result = export_summary(spec, tmp_path / "summary.csv", expected_days=2)
    assert result["vectors"]["FOPR"]["value"] == 90
    assert result["vectors"]["FOPR"]["unit"] == "STB/DAY"
    with pytest.raises(ValueError, match="没有覆盖"):
        export_summary(spec, tmp_path / "short.csv", expected_days=3)


def test_reject_truncated_binary(tmp_path):
    path = tmp_path / "BROKEN.SMSPEC"
    path.write_bytes(record("PARAMS", "REAL", [100, 1])[:-2])
    with pytest.raises(ValueError, match="截断"):
        list(read_records(path))
