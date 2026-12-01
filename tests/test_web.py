"""网页的数据接入与任务协议测试，不访问外部模型服务。"""

import asyncio
import io
import json
import zipfile
from pathlib import Path

import httpx
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from langchain_deepseek import ChatDeepSeek

from opm_agent.cases import SimulationParameters
from well_agent_web import chat, server
from well_agent_web.data_io import analyze_file, dataset_curves, guess_mapping, production_series
from well_agent_web.result_io import summary_curves
from well_agent_web.simulation import prepare_production_case


@pytest.fixture
def client(tmp_path, monkeypatch):
    for key, value in {"STORAGE": tmp_path, "FILES": tmp_path / "files", "RUNS": tmp_path / "runs"}.items():
        monkeypatch.setattr(server, key, value)
        value.mkdir(exist_ok=True)
    (tmp_path / "jobs").mkdir()
    monkeypatch.setattr(server, "JOBS", {})
    monkeypatch.setattr(server, "FUTURES", {})
    monkeypatch.setattr(server, "CONNECTION", {"api_key": "", "model": "deepseek-flash"})
    with TestClient(server.app) as test_client:
        yield test_client


def test_table_mapping_units_and_date_origin(client):
    raw = '日期,井号,日产油,井底压力\n2026-11-01,A-1,100,20\n2026-11-03,A-1,80,19\n2026-11-01,B-2,200,21\n'.encode('utf-8')
    response = client.post('/api/upload', files={'files': ('井数据.csv', raw, 'text/csv')})
    info = response.json()['files'][0]
    assert info['mapping']['oil_unit'] == ''  # 缺失单位不能猜测。
    assert info['wells'] == ['A-1', 'B-2']
    mapping = {**info['mapping'], 'oil_unit': 'm3/day', 'pressure_unit': 'MPa'}
    assert client.post(f"/api/files/{info['id']}/mapping", json=mapping).status_code == 200
    curve = client.get(f"/api/files/{info['id']}/curves?well=A-1").json()
    assert curve['x'] == [0, 2]
    assert curve['series']['oil']['values'] == [100, 80]
    assert curve['series']['pressure']['unit'] == 'MPa'
    mapping['time_unit'] = 'hours'
    assert client.post(f"/api/files/{info['id']}/mapping", json=mapping).status_code == 400


def test_excel_sheet_switch_and_mapping(client):
    buffer = io.BytesIO()
    with pd.ExcelWriter(buffer, engine='openpyxl') as writer:
        pd.DataFrame({'说明': ['见生产表'], '类型': ['附件']}).to_excel(writer, sheet_name='说明', index=False)
        pd.DataFrame({'time_days': [100, 130], 'oil_rate_stb_day': [1000, 800]}).to_excel(writer, sheet_name='生产', index=False)
    info = client.post('/api/upload', files={'files': ('well.xlsx', buffer.getvalue())}).json()['files'][0]
    preview = client.get(f"/api/files/{info['id']}/sheet", params={'name': '生产'}).json()
    mapping = preview['mapping']
    assert mapping['sheet'] == '生产' and mapping['oil_unit'] == 'STB/day'
    response = client.post(f"/api/files/{info['id']}/mapping", json=mapping)
    assert response.status_code == 200 and response.json()['rows'] == 2
    curve = client.get(f"/api/files/{info['id']}/curves").json()
    assert curve['x'] == [0, 30]
    assert curve['series']['oil']['values'] == [1000, 800]


def test_archive_retains_include_paths_and_rejects_escape(client):
    package = io.BytesIO()
    with zipfile.ZipFile(package, 'w') as archive:
        archive.writestr('field/MAIN.DATA', "RUNSPEC\nINCLUDE\n 'props/ROCK.INC' /\n")
        archive.writestr('field/props/ROCK.INC', 'PORO\n 1*0.3 /\n')
    files = client.post('/api/upload', files={'files': ('field.zip', package.getvalue())}).json()['files']
    assert len(files) == 2
    main = next(file for file in files if file['extension'] == '.data')
    assert main['references'] == ['props/ROCK.INC']
    _, main_path = server.info_for(main['id'])
    assert (main_path.parent / 'props/ROCK.INC').is_file()
    invalid = io.BytesIO()
    with zipfile.ZipFile(invalid, 'w') as archive:
        archive.writestr('../../escape.txt', 'invalid')
    assert client.post('/api/upload', files={'files': ('invalid.zip', invalid.getvalue())}).status_code == 400
    assert client.post('/api/upload', files={'files': ('valid.txt', b'text')}, data={'paths': '["../escape.txt"]'}).status_code == 400


def test_las_real_curves(tmp_path):
    path = tmp_path / 'well.las'
    path.write_text('''~Version
VERS. 2.0 : CWLS LOG ASCII STANDARD
WRAP. NO : ONE LINE PER DEPTH STEP
~Well
STRT.M 1000 : START
STOP.M 1001 : STOP
STEP.M 0.5 : STEP
NULL. -999.25 : NULL
WELL. TEST-1 : WELL
~Curve
DEPT.M : DEPTH
GR.API : GAMMA RAY
RHOB.G/C3 : BULK DENSITY
~ASCII
1000 50 2.4
1000.5 -999.25 2.5
1001 60 2.6
''', encoding='utf-8')
    info, data = analyze_file(path, 'test-las', path.name)
    assert info['status'] == 'parsed'
    curves = dataset_curves(info, data)
    assert curves['x'] == [1000, 1000.5, 1001]
    assert curves['series']['GR']['values'] == [50, None, 60]
    assert curves['series']['GR']['unit'] == 'API'


def test_production_controls_convert_units_and_copy_inputs(tmp_path):
    mapping = guess_mapping(['time_days', 'oil_rate_m3_day'])
    data = {'mapping': mapping, 'records': [{'time_days': 20, 'oil_rate_m3_day': 100}, {'time_days': 50, 'oil_rate_m3_day': 0}]}
    before = json.dumps(data)
    request = prepare_production_case(tmp_path, {'id': 'test'}, data, '', SimulationParameters(days=90))
    deck = (tmp_path / request['run_id'] / 'model' / request['deck_name']).read_text(encoding='utf-8')
    assert "'ORAT' 628.98107704" in deck
    assert "'PROD' 'SHUT' 'ORAT' 0" in deck
    assert 'TSTEP\n 30 /' in deck and 'TSTEP\n 60 /' in deck
    assert request['case'] == 'production_driven_spe1'
    assert request['control_points'] == 2
    assert json.dumps(data) == before
    data['mapping']['oil_unit'] = ''
    with pytest.raises(ValueError, match='单位'):
        prepare_production_case(tmp_path, {'id': 'test'}, data, '', SimulationParameters(days=90))


def test_result_wells_do_not_mix_vectors(tmp_path):
    path = tmp_path / 'summary.csv'
    pd.DataFrame({'time_days': [1, 2], 'WOPR:A': [100, 80], 'WBHP:B': [1000, 900], 'FOPR': [300, 250]}).to_csv(path, index=False)
    meta = {'vectors': {'WOPR:A': {'unit': 'STB/DAY'}, 'WBHP:B': {'unit': 'PSIA'}, 'FOPR': {'unit': 'STB/DAY'}}}
    a = summary_curves(path, meta, 'A')
    assert a['series']['oil']['vector'] == 'WOPR:A'
    assert 'pressure' not in a['series']
    field = summary_curves(path, meta, '__field__')
    assert field['series']['oil']['values'] == [300, 250]


def test_api_boundary_and_parameter_validation(client):
    assert client.post('/api/run', json={'days': -1}).status_code == 400
    assert client.post('/api/run', json={'days': 'NaN'}).status_code == 400
    assert client.post('/api/run', json={'unknown_parameter': 1}).status_code == 422
    assert client.post('/api/settings', json={}, headers={'origin': 'https://other.invalid'}).status_code == 403
    assert client.get('/api/jobs/../../secret').status_code == 404


def test_interrupted_job_is_reported_as_unknown(client):
    job_id = 'c' * 32
    (server.STORAGE / 'jobs' / (job_id + '.json')).write_text(json.dumps({'id': job_id, 'status': 'running', 'message': 'old'}), encoding='utf-8')
    assert client.get(f'/api/jobs/{job_id}').json()['status'] == 'unknown'
    assert '"status": "unknown"' in client.get(f'/api/jobs/{job_id}/events').text


def test_conversations_store_real_chat_and_context_separately_from_jobs(client, monkeypatch):
    monkeypatch.setattr('well_agent_web.conversations.time.time', lambda: 1000)
    first_id, second_id = 'd' * 32, 'e' * 32
    saved = {'messages': [{'role': 'user', 'text': '看看 A 井的压力'}, {'role': 'assistant', 'text': '请先上传井数据。', 'label': 'DeepSeek'}],
             'file_ids': ['f' * 32], 'selected_file': 'f' * 32, 'well': 'A', 'parameters': {'days': 180}, 'selected_series': 'pressure'}
    response = client.put(f'/api/conversations/{first_id}', json=saved)
    assert response.status_code == 200
    assert response.json()['title'] == '看看 A 井的压力'
    monkeypatch.setattr('well_agent_web.conversations.time.time', lambda: 2000)
    second = client.put(f'/api/conversations/{second_id}', json={'messages': [{'role': 'user', 'text': '另一个问题'}]})
    assert second.status_code == 200
    chats = client.get('/api/conversations').json()['conversations']
    assert [item['id'] for item in chats] == [second_id, first_id]
    restored = client.get(f'/api/conversations/{first_id}').json()
    assert restored['messages'][0]['text'] == '看看 A 井的压力'
    assert restored['parameters']['days'] == 180 and restored['selected_series'] == 'pressure'
    assert restored['file_ids'] == ['f' * 32]
    assert len(client.get('/api/workspace').json()['jobs']) == 0
    assert 'conversations' in client.get('/api/health').json()['features']


def test_conversation_rejects_credentials_and_invalid_references(client):
    url = '/api/conversations/' + 'a' * 32
    assert client.put(url, json={}).status_code == 400
    assert client.put(url, json={'messages': [{'role': 'user', 'text': 'hello'}], 'api_key': 'must-not-store'}).status_code == 422
    assert client.put(url, json={'messages': [{'role': 'user', 'text': 'hello'}], 'selected_file': '../outside'}).status_code == 400
    assert client.get('/api/conversations/invalid-id').status_code == 400
    assert not list((server.STORAGE / 'conversations').glob('*.json'))


def test_settings_model_change_preserves_key_when_not_provided(client):
    server.CONNECTION['api_key'] = 'offline-only-key'
    response = client.post('/api/settings', json={'model': 'deepseek-flash'})
    assert response.json()['configured'] is True
    assert server.CONNECTION['api_key'] == 'offline-only-key'
    assert 'offline-only-key' not in response.text


def test_local_chat_does_not_run_on_status_question(client, monkeypatch):
    called = []
    monkeypatch.setattr(server, 'start_job', lambda request: called.append(request))
    for text in ['正在运行中吗', '先别运行', '不要运行90天', '查看结果']:
        response = client.post('/api/chat', json={'text': text, 'context': {}})
        assert response.status_code == 200 and '"kind": "message"' in response.text
    assert not called


def test_web_langchain_async_tools_with_mock_http(client, monkeypatch):
    requests = []
    submitted = []
    def submit(request):
        submitted.append(request.model_dump())
        return {'id': 'a' * 32, 'status': 'queued', 'message': '测试任务'}
    monkeypatch.setattr(server, 'start_job', submit)
    server.CONNECTION['api_key'] = 'offline-contract-key'
    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        if body['messages'][-1]['role'] == 'user':
            message = {'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'call1', 'type': 'function', 'function': {'name': 'start_simulation', 'arguments': '{"days":30,"permeability_multiplier":0.5}'}}]}
            finish = 'tool_calls'
        else:
            message, finish = {'role': 'assistant', 'content': '已提交测试任务。'}, 'stop'
        return httpx.Response(200, json={'id': 'test', 'object': 'chat.completion', 'created': 1, 'model': 'deepseek-flash', 'choices': [{'index': 0, 'message': message, 'finish_reason': finish}]})
    async def invoke():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as transport:
            monkeypatch.setattr(chat, 'ChatDeepSeek', lambda **kwargs: ChatDeepSeek(http_async_client=transport, **kwargs))
            return ''.join([event async for event in chat.chat_events({'text': '运行30天，倍率0.5', 'session_id': 'b' * 32, 'context': {'mode': 'spe1', 'porosity': 0.25}})])
    result = asyncio.run(invoke())
    assert '"kind": "job"' in result and '已提交测试任务' in result
    assert len(requests) == 2 and requests[0]['thinking'] == {'type': 'disabled'}
    assert submitted[0]['days'] == 30 and submitted[0]['permeability_multiplier'] == 0.5
    assert submitted[0]['porosity'] == 0.25
    assert 'offline-contract-key' not in result


def test_model_context_restores_from_saved_chat_without_duplicate_question(client, monkeypatch):
    session_id = 'f' * 32
    current = '继续解释压力变化'
    client.put(f'/api/conversations/{session_id}', json={'messages': [
        {'role': 'user', 'text': '我研究的是 A 井'},
        {'role': 'assistant', 'text': '已记录 A 井。', 'label': 'DeepSeek'},
        {'role': 'user', 'text': current}]})
    chat.SESSIONS.pop(session_id, None)
    server.CONNECTION['api_key'] = 'offline-restoration-test'
    requests = []
    def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        return httpx.Response(200, json={'id': 'restored', 'object': 'chat.completion', 'created': 1, 'model': 'deepseek-flash',
            'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': '继续讨论 A 井。'}, 'finish_reason': 'stop'}]})
    async def invoke():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as transport:
            monkeypatch.setattr(chat, 'ChatDeepSeek', lambda **kwargs: ChatDeepSeek(http_async_client=transport, **kwargs))
            return ''.join([event async for event in chat.chat_events({'text': current, 'session_id': session_id, 'context': {}})])
    result = asyncio.run(invoke())
    assert '继续讨论 A 井' in result
    assert [message['content'] for message in requests[0]['messages'] if message['role'] == 'user'] == ['我研究的是 A 井', current]
