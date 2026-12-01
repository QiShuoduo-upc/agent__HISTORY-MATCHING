"""检查输入构造与路径边界，不把模板匹配当作物理求解测试。"""

import json
from pathlib import Path

import pytest

from opm_agent.cases import SimulationParameters, get_run_folder, prepare_existing, prepare_spe1
from opm_agent.config import ROOT


@pytest.mark.parametrize("values", [{"days": -1}, {"permeability_multiplier": float("nan")},
                                  {"porosity": 1.2}, {"days": 3650, "report_step_days": 0.01}])
def test_reject_invalid_parameters(values):
    with pytest.raises(ValueError):
        SimulationParameters(**values).validate()


def test_prepare_preserves_template_and_exact_horizon(tmp_path):
    original = (ROOT / "examples/SPE1CASE1.DATA").read_bytes()
    request = prepare_spe1(tmp_path, SimulationParameters(days=91, permeability_multiplier=0.5, porosity=0.25))
    folder = get_run_folder(tmp_path, request["run_id"])
    deck = (folder / "model/SPE1CASE1.DATA").read_text(encoding="utf-8")
    assert "30 30 30 1 /" in deck
    assert "300*0.25 /" in deck
    assert "PERMX 0.5 /" in deck
    assert (ROOT / "examples/SPE1CASE1.DATA").read_bytes() == original
    assert request["parameters"]["permeability_multiplier"] == 0.5


def test_existing_include_is_copied(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "MODEL.DATA").write_text("RUNSPEC\nINCLUDE\n 'rocks.inc' /\nEND\n", encoding="utf-8")
    (source / "rocks.inc").write_text("PORO\n 1*0.3 /\n", encoding="utf-8")
    result = prepare_existing(tmp_path / "runs", str(source / "MODEL.DATA"))
    assert result["copied_files"] == 2
    assert (tmp_path / "runs" / result["run_id"] / "model/rocks.inc").is_file()


def test_existing_rejects_include_escape(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (tmp_path / "outside.inc").write_text("PORO\n 1*0.3 /\n", encoding="utf-8")
    (source / "MODEL.DATA").write_text("INCLUDE\n '../outside.inc' /\n", encoding="utf-8")
    with pytest.raises(ValueError, match="INCLUDE"):
        prepare_existing(tmp_path / "runs", str(source / "MODEL.DATA"))


def test_reject_path_instead_of_run_id(tmp_path):
    with pytest.raises(ValueError):
        get_run_folder(tmp_path, "../../outside")
