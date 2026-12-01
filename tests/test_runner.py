from concurrent.futures import ThreadPoolExecutor
from threading import Event

from opm_agent.cases import SimulationParameters, prepare_spe1
from opm_agent.config import Settings
from opm_agent import runner


def test_parallel_tool_calls_start_only_one_solver(tmp_path, monkeypatch):
    request = prepare_spe1(tmp_path, SimulationParameters(days=90))
    entered, release = Event(), Event()
    calls = []

    def slow_run(settings, run_id, folder):
        calls.append(run_id)
        entered.set()
        assert release.wait(5)
        return {"run_id": run_id, "status": "completed"}

    monkeypatch.setattr(runner, "_run_prepared", slow_run)
    settings = Settings(output_root=tmp_path)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(runner.run_simulation, settings, request["run_id"])
        assert entered.wait(5)
        second = pool.submit(runner.run_simulation, settings, request["run_id"])
        try:
            assert second.result(timeout=5)["status"] == "running"
        finally:
            release.set()
        assert first.result(timeout=5)["status"] == "completed"
    assert len(calls) == 1
