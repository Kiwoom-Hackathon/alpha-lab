import gc
import os
import sys
import time
import weakref

import pytest

from expr import evaluate_expression
from ui.worker import BacktestWorker


def _probe(spec, period, pool, *, artifacts, cache, workers, on_progress):
    if spec == "crash":
        os._exit(9)
    if spec == "invalid":
        raise ValueError("invalid")
    on_progress({"done": 1})
    cache.calls = getattr(cache, "calls", 0) + 1
    return os.getpid(), cache.calls


def call(worker, spec="ok", period="IS"):
    progress = []
    result = worker.run(spec, period, {}, artifacts=None, on_progress=progress.append)
    assert progress == [{"done": 1}]
    return result


def test_process_reuse_recycling_and_test_separation():
    worker = BacktestWorker(_probe, max_jobs=2)
    try:
        pid, calls = call(worker)
        assert pid != os.getpid() and calls == 1
        assert call(worker) == (pid, 2)
        assert worker.process is None
        assert call(worker)[1] == 1
        assert call(worker, period="Test")[1] == 1
        assert worker.process is None
    finally:
        worker.close()


def test_worker_dies_without_taking_down_parent():
    worker = BacktestWorker(_probe)
    try:
        for spec, msg in [("crash", "프로세스"), ("invalid", "invalid")]:
            with pytest.raises(ValueError, match=msg):
                call(worker, spec)
            assert worker.process is None
            assert call(worker)[1] == 1
    finally:
        worker.close()


def test_memory_guard_and_idle_eviction(monkeypatch):
    worker = BacktestWorker(_probe, idle_seconds=0.1)
    try:
        with monkeypatch.context() as m:
            m.setattr("ui.worker._rss_mb", lambda pid: worker.limit_mb + 1)
            with pytest.raises(ValueError, match="메모리"):
                call(worker)
        assert call(worker)[1] == 1
        deadline = time.monotonic() + 5
        while worker.process is not None and time.monotonic() < deadline:
            time.sleep(0.05)
        assert worker.process is None
    finally:
        worker.close()


@pytest.mark.skipif(
    sys.implementation.name != "cpython", reason="CPython reference counting"
)
def test_score_evaluation_releases_market_without_cyclic_gc():
    from tests.sample import sample_market

    def run():
        market = sample_market("IS")
        ref = weakref.ref(market)
        evaluate_expression(
            "abs(ts_mean(sub(close,open),3))", market, market.traded
        )
        return ref

    enabled = gc.isenabled()
    gc.disable()
    try:
        ref = run()
        assert ref() is None
    finally:
        if enabled:
            gc.enable()
