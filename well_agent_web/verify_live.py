"""对已启动的本地服务做真实 OPM 验收；只使用公开 SPE1 和合成井数据。"""

import io
import json
import re
import time
import zipfile
from pathlib import Path

import httpx
import pandas as pd


ROOT = Path(__file__).resolve().parent


def main():
    with httpx.Client(base_url="http://127.0.0.1:8848", timeout=15) as client:
        assert client.get('/api/health').json()['app'] == 'strata-web'
        book = io.BytesIO()
        with pd.ExcelWriter(book, engine='openpyxl') as writer:
            pd.DataFrame({'说明': ['公开示例验收用合成井记录'], '类型': ['说明']}).to_excel(writer, sheet_name='说明', index=False)
            pd.DataFrame({'日期': ['2026-01-01', '2026-01-31', '2026-04-01'], '井号': ['TEST-A'] * 3,
                          '日产油': [1000, 900, 800], '井底压力': [20, 19, 18]}).to_excel(writer, sheet_name='生产', index=False)
        response = client.post('/api/upload', files={'files': ('验收示例井.xlsx', book.getvalue())})
        response.raise_for_status()
        file = response.json()['files'][0]
        sheet = client.get(f"/api/files/{file['id']}/sheet", params={'name': '生产'}).json()
        mapping = {**sheet['mapping'], 'oil_unit': 'm3/day', 'pressure_unit': 'MPa'}
        response = client.post(f"/api/files/{file['id']}/mapping", json=mapping)
        response.raise_for_status()
        observed = client.get(f"/api/files/{file['id']}/curves", params={'well': 'TEST-A'}).json()
        assert observed['x'] == [0, 30, 90]

        def run(payload):
            response = client.post('/api/run', json=payload)
            response.raise_for_status()
            job = response.json()
            deadline = time.monotonic() + 45
            while job['status'] in {'queued', 'running'} and time.monotonic() < deadline:
                time.sleep(.25)
                job = client.get(f"/api/jobs/{job['id']}").json()
            assert job['status'] == 'completed', job
            assert abs(job['result']['final_time_days'] - 90) < 1e-4
            curves = client.get(f"/api/jobs/{job['id']}/curves").json()
            assert curves['series']['pressure']['values']
            assert client.get(f"/api/jobs/{job['id']}/artifact/summary.csv").status_code == 200
            assert '\x00' not in client.get(f"/api/jobs/{job['id']}/log").json()['text']
            return job, curves

        payload = {'mode': 'spe1', 'file_id': file['id'], 'well': 'TEST-A', 'days': 90, 'permeability_multiplier': 1}
        baseline, first = run(payload)
        changed, second = run({**payload, 'permeability_multiplier': .5})
        assert abs(first['series']['pressure']['values'][-1] - second['series']['pressure']['values'][-1]) > 1

        # 完整模型包：使用真实已求解的输入，把 PORO 拆为 INCLUDE 再次调用 OPM。
        model = ROOT / 'storage' / 'runs' / baseline['run_id'] / 'model' / 'SPE1CASE1.DATA'
        deck = model.read_text(encoding='utf-8')
        deck, count = re.subn(r'(?m)^PORO[^\n]*\n(?:--[^\n]*\n)*\s*300\*[^\n]+', "INCLUDE\n 'props/PORO.INC' /", deck)
        assert count == 1
        package = io.BytesIO()
        with zipfile.ZipFile(package, 'w') as archive:
            archive.writestr('field/MAIN.DATA', deck)
            archive.writestr('field/props/PORO.INC', 'PORO\n 300*0.3 /\n')
        response = client.post('/api/upload', files={'files': ('SPE1-模型包.zip', package.getvalue())})
        response.raise_for_status()
        model_info = next(info for info in response.json()['files'] if info['extension'] == '.data')
        packed, packed_curves = run({'mode': 'uploaded', 'file_id': model_info['id']})
        assert abs(packed_curves['series']['pressure']['values'][-1] - first['series']['pressure']['values'][-1]) < .01

        # 回读真实 OPM 的二进制汇总输出，验证成对文件导入而非预置曲线。
        spec = next((ROOT / 'storage' / 'runs' / baseline['run_id']).rglob('*.SMSPEC'))
        response = client.post('/api/upload', files=[('files', (spec.name, spec.read_bytes())),
                    ('files', (spec.with_suffix('.UNSMRY').name, spec.with_suffix('.UNSMRY').read_bytes()))])
        response.raise_for_status()
        imported = next(info for info in response.json()['files'] if info['extension'] == '.smspec')
        assert imported['status'] == 'parsed', imported
        roundtrip = client.get(f"/api/files/{imported['id']}/curves", params={'well': 'PROD'}).json()
        assert roundtrip['series']['pressure']['values'] == first['series']['pressure']['values']
        report = {'passed': True, 'source': '公开 SPE1 模型与合成井记录，非真实井资料',
                  'excel_file_id': file['id'], 'model_file_id': model_info['id'], 'result_file_id': imported['id'],
                  'jobs': [{key: job[key] for key in ['id', 'run_id', 'status', 'request']} for job in [baseline, changed, packed]],
                  'baseline_bhp_psi': first['series']['pressure']['values'][-1],
                  'half_permeability_bhp_psi': second['series']['pressure']['values'][-1],
                  'checks': ['Excel 工作表与单位映射', '生产记录生成井控', '渗透率改变产生不同压力',
                             'ZIP 内嵌 INCLUDE 模型实际运行', 'CSV 导出', '真实日志解码', 'SMSPEC/UNSMRY 回读一致']}
        (ROOT / 'storage' / 'verification.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
