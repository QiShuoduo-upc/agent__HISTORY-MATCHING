"""增量合并、独立目标函数、参数更新与数据版本的行为验证。"""

from concurrent.futures import Future
from dataclasses import asdict, replace

import numpy as np
import pytest
from fastapi.testclient import TestClient

from opm_agent.cases import SimulationParameters
from opm_agent.config import Settings
from well_agent_web import fit_api, history_fit, server
from well_agent_web.history_fit import FitRequest, MAPPING, fit_parameters, merge_observations, pressure_metrics


def source(end=90, start=0, file_id='a'*32, well='A'):
    rows = [{'time_days': day, 'well_name': well, 'oil_rate_stb_day': 100-day/3, 'bhp_psi': 2000-day*2}
            for day in range(start, end+1, 30)]
    return {'id': file_id, 'name': 'well.csv', 'kind': 'production', 'wells': [well]}, {'records': rows, 'mapping': dict(MAPPING)}


def test_append_uses_common_timeline_and_converts_units():
    base_info, base = source()
    new_info, new = source(150, 90, 'b'*32)
    new['mapping'].update(oil_unit='m3/day', pressure_unit='MPa')
    for row in new['records']:
        row['oil_rate_stb_day'] /= 6.2898107704
        row['bhp_psi'] /= 145.03773773
    merged = merge_observations(base_info, base, new_info, new, 'A')
    assert [row['time_days'] for row in merged['records']] == [0, 30, 60, 90, 120, 150]
    assert merged['old_rows'] == 4 and merged['new_rows'] == 2 and merged['duplicate_rows'] == 1
    assert merged['cutoff_day'] == 90
    assert merged['records'][4]['bhp_psi'] == pytest.approx(1760)
    assert base['records'][3]['bhp_psi'] == 1820  # 合并不修改源记录。


@pytest.mark.parametrize('change,message', [
    ('conflict', '修改了旧历史'), ('restart_time', '没有晚于'), ('wrong_well', '不包含'), ('no_pressure_unit', '单位')])
def test_invalid_increment_is_rejected(change, message):
    info, base = source()
    new_info, new = source(150, 90, 'b'*32)
    if change == 'conflict': new['records'][0]['bhp_psi'] += 10
    if change == 'restart_time': new_info, new = source(60, 0, 'b'*32)
    if change == 'wrong_well': new_info, new = source(150, 90, 'b'*32, 'B')
    if change == 'no_pressure_unit': new['mapping']['pressure_unit'] = ''
    with pytest.raises(ValueError, match=message):
        merge_observations(info, base, new_info, new, 'A')


def test_date_increment_keeps_old_origin():
    info, base = source()
    new_info, new = source(120, 90, 'b'*32)
    base['mapping']['time_unit'] = new['mapping']['time_unit'] = 'date'
    for row, date in zip(base['records'], ['2026-01-01', '2026-01-31', '2026-03-02', '2026-04-01']): row['time_days'] = date
    for row, date in zip(new['records'], ['2026-04-01', '2026-05-01']): row['time_days'] = date
    merged = merge_observations(info, base, new_info, new, 'A')
    assert merged['records'][-1]['time_days'] == 120
    assert merged['cutoff_day'] == 90


def test_objective_uses_pressure_and_keeps_old_new_residuals():
    info, base = source()
    new_info, new = source(120, 90, 'b'*32)
    merged = merge_observations(info, base, new_info, new, 'A')
    curves = {'x': [30,60,90,120], 'series': {'pressure': {'unit':'PSIA', 'values':[1950,1870,1810,1740]},
                                           'oil': {'unit':'STB/DAY','values':[90,80,70,60]}}}
    metrics = pressure_metrics(curves, merged)
    assert metrics['all']['points'] == 4 and metrics['old']['points'] == 3 and metrics['new']['points'] == 1
    assert metrics['all']['rmse_psi'] == pytest.approx(np.sqrt((100+100+100+400)/4))
    assert metrics['excluded_initial_pressure'] == 1
    curves['series']['oil']['values'] = [0,0,0,0]
    assert pressure_metrics(curves, merged) == metrics


def test_bounded_search_recovers_parameter_and_honors_budget(tmp_path, monkeypatch):
    info, data = source()
    for row in data['records']: row['bhp_psi'] = 1100 + 5*row['time_days']
    merged = merge_observations(info, data)
    runs = {}
    def prepare(folder, info, data, well, parameters):
        run_id = str(len(runs)); runs[run_id] = parameters
        return {'run_id':run_id}
    def solve(settings, run_id):
        return {'status':'completed','run_id':run_id,'parameters':asdict(runs[run_id])}
    def curves(result):
        k = result['parameters']['permeability_multiplier']
        return {'x':[30,60,90], 'series':{'pressure':{'unit':'PSIA','values':[1000+200*k+5*t for t in [30,60,90]]}}}
    monkeypatch.setattr(history_fit, 'prepare_production_case', prepare)
    monkeypatch.setattr(history_fit, 'run_simulation', solve)
    monkeypatch.setattr(history_fit, 'curves_from_result', curves)
    result = fit_parameters(Settings(output_root=tmp_path), merged, info, SimulationParameters(days=90),
                            FitRequest(base_file_id=info['id'], k_min=.1, k_max=2, max_evaluations=12))
    assert len(runs) <= 12 and result['evaluation_count'] == len(runs)
    assert result['best_parameters']['permeability_multiplier'] == pytest.approx(.5, abs=.04)
    assert result['improvement_percent'] > 90


def test_api_increment_inherits_parent_and_preserves_data_version(tmp_path, monkeypatch):
    for key, value in {'STORAGE': tmp_path, 'FILES': tmp_path/'files', 'RUNS':tmp_path/'runs'}.items():
        value.mkdir(exist_ok=True); monkeypatch.setattr(server,key,value)
    class Immediate:
        def submit(self, fn, *args):
            future = Future(); fn(*args); future.set_result(None); return future
    monkeypatch.setattr(server, 'EXECUTOR', Immediate())
    starts = []
    def fit(settings, merged, info, parameters, request, progress):
        starts.append(parameters.permeability_multiplier)
        best = replace(parameters, permeability_multiplier=.6)
        result = {'status':'completed','parameters':asdict(best)}
        return {'baseline_result':result,'best_result':result,'best_parameters':asdict(best)}
    monkeypatch.setattr(fit_api, 'fit_parameters', fit)
    with TestClient(server.app) as client:
        def upload(raw):
            return client.post('/api/upload',files={'files':('test.csv',raw)}).json()['files'][0]['id']
        base_id = upload(b'time_days,well_name,oil_rate_stb_day,bhp_psi\n0,A,100,2000\n30,A,90,1940\n60,A,80,1880\n90,A,70,1820\n')
        first = client.post('/api/history-fit',json={'base_file_id':base_id,'well':'A'}).json()
        assert first['status'] == 'completed'
        extra_id = upload(b'time_days,well_name,oil_rate_stb_day,bhp_psi\n90,A,70,1820\n120,A,60,1760\n')
        second = client.post('/api/history-fit',json={'base_file_id':first['merged_file_id'], 'append_file_id':extra_id,'parent_fit_id':first['id'],'well':'A'})
        assert second.status_code == 200
        assert starts == [1, .6]
        assert second.json()['dataset']['new_rows'] == 1 and second.json()['dataset']['cutoff_day'] == 90
        assert client.post('/api/history-fit',json={'base_file_id':base_id,'append_file_id':extra_id,'parent_fit_id':first['id']}).status_code == 400
