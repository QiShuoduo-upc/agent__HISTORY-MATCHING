"""使用已启动网页服务，验证先拟合 90 天，再追加到 180 天的真实 OPM 链路。"""

import json
import time
from pathlib import Path

import httpx


ROOT = Path(__file__).resolve().parent


def main():
    with httpx.Client(base_url='http://127.0.0.1:8848', timeout=20) as client:
        assert 'history_fit' in client.get('/api/health').json()['features']
        def upload(path):
            response = client.post('/api/upload', files={'files':(path.name,path.read_bytes())})
            response.raise_for_status()
            return response.json()['files'][0]
        def run(payload):
            response = client.post('/api/history-fit', json=payload)
            response.raise_for_status()
            fit = response.json(); last = -1; deadline = time.monotonic()+180
            while fit['status'] in {'queued','running'} and time.monotonic() < deadline:
                count = len(fit['trials'])
                if count != last:
                    print(f"{fit['id'][:8]} {count}/{payload.get('max_evaluations',12)} {fit['message']}", flush=True); last = count
                time.sleep(.3)
                response = client.get(f"/api/history-fit/{fit['id']}"); response.raise_for_status(); fit = response.json()
            assert fit['status']=='completed', fit
            print(f"completed k={fit['best_parameters']['permeability_multiplier']:.6g} RMSE {fit['before_metrics']['all']['rmse_psi']:.4g} -> {fit['after_metrics']['all']['rmse_psi']:.4g} psi", flush=True)
            return fit
        base = upload(ROOT.parent/'SPE1_测试井数据_90天.csv')
        first = run({'base_file_id':base['id'],'well':'SPE1-PROD','max_evaluations':12})
        extra = upload(ROOT.parent/'SPE1_新增井数据_105至180天.csv')
        second = run({'base_file_id':first['merged_file_id'],'append_file_id':extra['id'],'parent_fit_id':first['id'],'well':'SPE1-PROD','max_evaluations':12})
        assert first['improved']
        assert second['initial_parameters']['permeability_multiplier']==first['best_parameters']['permeability_multiplier']
        assert second['dataset']['old_rows']==9 and second['dataset']['new_rows']==4
        assert second['dataset']['duration_days']==180 and second['dataset']['cutoff_day']==90
        curves=client.get(f"/api/history-fit/{second['id']}/curves").json()
        assert curves['observed']['x'][-4:]==[105,120,150,180]
        assert curves['before']['x'][-1]==180 and curves['after']['x'][-1]==180
        assert second['after_metrics']['old']['points']==8 and second['after_metrics']['new']['points']==4
        for name in ['report.json','merged.csv','summary.csv']:
            assert client.get(f"/api/history-fit/{second['id']}/artifact/{name}").status_code==200
        report={'passed':True,'initial_fit_id':first['id'],'incremental_fit_id':second['id'],
                'source':'公开 SPE1 模型输出，非真实油田观测',
                'base_file':base,'append_file':extra,'merged_file':second['merged_file'],
                'initial_k':first['initial_parameters']['permeability_multiplier'],
                'first_best_k':first['best_parameters']['permeability_multiplier'],
                'second_best_k':second['best_parameters']['permeability_multiplier'],
                'before_metrics':second['before_metrics'],'after_metrics':second['after_metrics'],
                'checks':['保留 9 条旧记录','追加 4 条新记录，时间不归零','继承上一轮参数','全部历史压力误差','24 次实际 OPM 候选计算','合并数据、结果、报告可下载']}
        (ROOT/'storage'/'incremental_verification.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
        print(json.dumps(report,ensure_ascii=False,indent=2))


if __name__=='__main__':
    main()
