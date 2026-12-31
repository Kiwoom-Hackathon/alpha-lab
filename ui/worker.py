"""A single supervised child owns market data. Only the API writes to SQLite."""

import gc
import multiprocessing as mp
import os
from pathlib import Path
from threading import Lock, Timer

from registry.research import MarketCache, evaluate


def _serve(pipe, evaluator, threads):
    # Prefer killing the disposable worker over the API under Linux memory pressure.
    try:
        Path("/proc/self/oom_score_adj").write_text("500")
    except OSError:
        pass
    cache = MarketCache()
    with pipe:
        while True:
            try:
                job = pipe.recv()
            except EOFError:
                return
            if job is None:
                return
            spec, period, pool, artifacts = job
            try:
                result = evaluator(
                    spec,
                    period,
                    pool,
                    artifacts=artifacts,
                    cache=cache,
                    workers=threads,
                    on_progress=lambda update: pipe.send(("progress", update)),
                )
            except Exception as exc:
                message = (
                    str(exc)
                    if period == "IS" and isinstance(exc, ValueError)
                    else "실행 환경과 데이터 파일을 확인하세요"
                )
                pipe.send(("error", message))
                return
            del job, spec, pool
            gc.collect()
            pipe.send(("result", result))
            del result


def _rss_mb(pid):
    try:
        resident = int(Path(f"/proc/{pid}/statm").read_text().split()[1])
        return resident * os.sysconf("SC_PAGE_SIZE") / (1024 * 1024)
    except (OSError, ValueError, IndexError):
        return 0


class BacktestWorker:
    def __init__(self, evaluator=evaluate, *, max_jobs=4, idle_seconds=120):
        self.evaluator = evaluator
        self.max_jobs = max_jobs
        self.idle_seconds = idle_seconds
        self.limit_mb = int(os.getenv("ALPHA_WORKER_RSS_MB", "8192"))
        self.threads = max(1, min(4, int(os.getenv("ALPHA_WORKERS", "2"))))
        self.lock = Lock()
        self.process = self.pipe = self.timer = None
        self.completed = 0

    def _start(self):
        ctx = mp.get_context("spawn")
        parent, child = ctx.Pipe()
        process = ctx.Process(
            target=_serve, args=(child, self.evaluator, self.threads), daemon=True
        )
        try:
            process.start()
        finally:
            child.close()
        self.process, self.pipe = process, parent
        self.completed = 0

    def _stop(self):
        if self.timer:
            self.timer.cancel()
            self.timer = None
        if self.process is None:
            return
        self.pipe.close()
        self.process.join(timeout=2)
        if self.process.is_alive():
            self.process.kill()
            self.process.join()
        self.process.close()
        self.process = self.pipe = None

    def close(self):
        with self.lock:
            self._stop()

    def _expire(self, process, completed):
        with self.lock:
            if self.process is process and self.completed == completed:
                self._stop()

    def run(self, spec, period, pool, *, artifacts, on_progress):
        with self.lock:
            if self.timer:
                self.timer.cancel()
            # Test never shares the address space of IS.
            if self.process and (period != "IS" or not self.process.is_alive()):
                self._stop()
            if self.process is None:
                self._start()
            try:
                self.pipe.send((spec, period, pool, artifacts))
                while True:
                    if _rss_mb(self.process.pid) > self.limit_mb:
                        self.process.kill()
                        raise ValueError("백테스트 작업의 메모리 한도를 초과했습니다.")
                    if not self.pipe.poll(0.25):
                        continue
                    kind, payload = self.pipe.recv()
                    if kind == "error":
                        raise ValueError(payload)
                    if kind == "result":
                        break
                    on_progress(payload)
            except (EOFError, OSError) as exc:
                self._stop()
                raise ValueError(
                    "백테스트 작업 프로세스가 종료되었습니다. 메모리와 실행 환경을 확인하세요."
                ) from exc
            except Exception:
                self._stop()
                raise
            self.completed += 1
            if period != "IS" or self.completed >= self.max_jobs:
                self._stop()
            else:
                self.timer = Timer(
                    self.idle_seconds, self._expire, (self.process, self.completed)
                )
                self.timer.daemon = True
                self.timer.start()
            return payload
