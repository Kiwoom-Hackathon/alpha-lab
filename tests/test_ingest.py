import asyncio
import json
import time

import pyarrow as pa
import pyarrow.parquet as pq

import pytest
from fastapi.testclient import TestClient

from translator.server import create_app
from ui import ingest


@pytest.fixture(autouse=True)
def auto_mode(monkeypatch):
    monkeypatch.setenv("ALPHA_DATA_MODE", "auto")


def write_cache(directory):
    columns = ["date", "code", *ingest.prep.FIELDS, *ingest.prep.ENGINE_FIELDS]
    for name in ingest.YEARS:
        pq.write_table(pa.table({key: [1] for key in columns}), directory / name)
    (directory / "meta.json").write_text(json.dumps({"rows":11,"version":ingest.prep.data_version()}),encoding="utf-8")


def test_import_pipeline(tmp_path, monkeypatch):
    monkeypatch.setattr(ingest.prep, "OUT_DIR", tmp_path)
    calls = []
    monkeypatch.setattr(ingest.krx, "collect", lambda *args: calls.append(args))
    monkeypatch.setattr(ingest.dart, "collect", lambda *args: calls.append(args))

    def build(workers):
        write_cache(ingest.prep.OUT_DIR)

    monkeypatch.setattr(ingest.prep, "build", build)
    stages = []
    ingest.collect(stages.append)
    assert stages == list(ingest.STAGES)
    assert calls == [
        ("2014-01-01", "2024-12-31", ["kospi_price", "kosdaq_price"]),
        ("2014-01-01", "2024-12-31", ["kospi_info", "kosdaq_info"]),
        (2015, 2024),
    ]
    assert (tmp_path / "meta.json").exists()
    monkeypatch.setattr(ingest.prep, "build", lambda workers: None)
    with pytest.raises(ValueError):
        ingest.build()
    assert (tmp_path / "meta.json").exists()


def test_auto_prepare(tmp_path, monkeypatch):
    monkeypatch.setattr(ingest.prep, "OUT_DIR", tmp_path)
    monkeypatch.setattr(ingest, "configured", lambda: False)
    calls = []

    async def run(report):
        calls.append(1)
        report("info")
        if len(calls) == 1:
            raise RuntimeError("private")
        write_cache(tmp_path)
        return 0

    monkeypatch.setattr(ingest, "run", run)

    def boot(expected):
        with TestClient(create_app(tmp_path / "app.db"), base_url="http://127.0.0.1:8000") as client:
            client.headers["X-Alpha-Session"] = client.get("/api/session").json()["token"]
            for _ in range(100):
                state = client.get("/api/state").json()
                if state["ingestion"]["status"] != "running":
                    break
                time.sleep(.01)
            assert state["ingestion"]["status"] == expected
            assert state["ready"] == (expected == "done")
            assert "private" not in str(state)

    boot("idle")
    assert not calls
    monkeypatch.setattr(ingest, "configured", lambda: True)
    boot("error")
    boot("done")
    boot("done")
    assert len(calls) == 2
    (tmp_path / "2016.parquet").unlink()
    boot("done")
    assert len(calls) == 3
    monkeypatch.setattr(ingest, "configured", lambda: False)
    boot("done")
    assert len(calls) == 3
    monkeypatch.setattr(ingest.prep,"data_version",lambda:"changed")
    boot("idle")


def test_startup_nonblocking(tmp_path, monkeypatch):
    monkeypatch.setattr(ingest.prep, "OUT_DIR", tmp_path)
    monkeypatch.setattr(ingest, "configured", lambda: True)
    stopped = []

    async def run(report):
        report("price")
        try:
            await asyncio.Event().wait()
        finally:
            stopped.append(True)

    monkeypatch.setattr(ingest, "run", run)
    with TestClient(create_app(tmp_path / "app.db"), base_url="http://127.0.0.1:8000") as client:
        client.headers["X-Alpha-Session"] = client.get("/api/session").json()["token"]
        assert client.get("/api/state").json()["ingestion"]["stage"] == "price"
        assert client.get("/health").status_code == 200
    assert stopped == [True]


def test_env_configuration(tmp_path, monkeypatch):
    monkeypatch.setattr(ingest.common, "ROOT", tmp_path)
    for name in ("KRX_API_KEY", "DART_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    assert not ingest.configured()
    (tmp_path / ".env").write_text("KRX_API_KEY=example1\nDART_API_KEY=example2\n")
    assert ingest.configured()


def test_windows_cancel_worker_tree(monkeypatch):
    from unittest.mock import AsyncMock, Mock

    async def exercise():
        worker = Mock(pid=123, returncode=None, stdout=asyncio.StreamReader(), wait=AsyncMock())
        killer = Mock(wait=AsyncMock(return_value=0))
        spawn = AsyncMock(side_effect=[worker, killer])
        monkeypatch.setattr(ingest.sys, "platform", "win32")
        monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
        task = asyncio.create_task(ingest.run(lambda stage: None))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not spawn.await_args_list[0].kwargs["start_new_session"]
        assert spawn.await_args.args == ("taskkill.exe", "/PID", "123", "/T", "/F")
        killer.wait.assert_awaited_once()
        worker.wait.assert_awaited_once()

    asyncio.run(exercise())


@pytest.mark.parametrize("mode,keys,valid", [
    ("auto", False, True),
    ("auto", True, True),
    ("local", True, True),
    ("local", True, False),
    ("invalid", True, False),
    ("auto", False, False),
])
def test_offline_start(tmp_path, monkeypatch, mode, keys, valid):
    from unittest.mock import AsyncMock

    monkeypatch.setattr(ingest.prep, "OUT_DIR", tmp_path)
    monkeypatch.setenv("ALPHA_DATA_MODE", mode)
    monkeypatch.setattr(ingest, "configured", lambda: keys)
    worker = AsyncMock()
    monkeypatch.setattr(ingest, "run", worker)
    write_cache(tmp_path)
    if not valid:
        # Same row count, but an unusable schema must not be accepted.
        pq.write_table(pa.table({"x": [1]}), tmp_path / "2014.parquet")
    with TestClient(create_app(tmp_path / "app.db"), base_url="http://127.0.0.1:8000") as client:
        client.headers["X-Alpha-Session"] = client.get("/api/session").json()["token"]
        state = client.get("/api/state").json()
        assert state["ready"] is valid
        assert state["ingestion"]["source"] == ("local" if valid else None)
    worker.assert_not_awaited()


@pytest.mark.parametrize("restored", [False, True])
def test_expired_key_rechecks_data(tmp_path, monkeypatch, restored):
    monkeypatch.setattr(ingest.prep, "OUT_DIR", tmp_path)
    monkeypatch.setattr(ingest, "configured", lambda: True)

    async def expired(report):
        if restored:
            write_cache(tmp_path)
        return 2

    monkeypatch.setattr(ingest, "run", expired)
    with TestClient(create_app(tmp_path / "app.db"), base_url="http://127.0.0.1:8000") as client:
        client.headers["X-Alpha-Session"] = client.get("/api/session").json()["token"]
        for _ in range(200):
            state = client.get("/api/state").json()
            if state["ingestion"]["status"] != "running":
                break
            time.sleep(.01)
        assert state["ready"] is restored
        assert state["ingestion"]["status"] == ("done" if restored else "error")
        assert state["ingestion"]["source"] == ("local" if restored else None)


@pytest.mark.parametrize("env,encoding", [("", "utf-8"), ("  ", "utf-8"), (None, "utf-8-sig")])
def test_local_dotenv_prevents_collection(tmp_path, monkeypatch, env, encoding):
    from unittest.mock import AsyncMock

    monkeypatch.setattr(ingest.common, "ROOT", tmp_path)
    monkeypatch.setattr(ingest.prep, "OUT_DIR", tmp_path)
    monkeypatch.delenv("ALPHA_DATA_MODE")
    if env is not None:
        monkeypatch.setenv("ALPHA_DATA_MODE", env)
    (tmp_path / ".env").write_text(
        "ALPHA_DATA_MODE=local\nKRX_API_KEY=test\nDART_API_KEY=test\n", encoding=encoding
    )
    worker = AsyncMock()
    monkeypatch.setattr(ingest, "run", worker)
    with TestClient(create_app(tmp_path / "app.db"), base_url="http://127.0.0.1:8000") as client:
        client.headers["X-Alpha-Session"] = client.get("/api/session").json()["token"]
        job = client.get("/api/state").json()["ingestion"]
        assert job["configured"] and job["mode"] == "local" and job["status"] == "idle"
        assert "meta.json" in job["message"]
    worker.assert_not_awaited()


def test_bom_first_key(tmp_path, monkeypatch):
    monkeypatch.setattr(ingest.common, "ROOT", tmp_path)
    monkeypatch.setenv("DART_API_KEY", "example")
    monkeypatch.setenv("KRX_API_KEY", "")
    monkeypatch.delenv("KRX_API_KEY")
    (tmp_path / ".env").write_text("KRX_API_KEY=example\n", encoding="utf-8-sig")
    assert ingest.configured()
    assert ingest.common.api_key("KRX_API_KEY") == "example"


def test_cache_issue_distinguishes_missing_and_stale(tmp_path, monkeypatch):
    write_cache(tmp_path)
    assert ingest.cache_issue(tmp_path) is None
    (tmp_path / "2019.parquet").unlink()
    assert "2019.parquet" in ingest.cache_issue(tmp_path)
    monkeypatch.setattr(ingest.prep, "data_version", lambda: "stale")
    assert "버전" in ingest.cache_issue(tmp_path)


@pytest.mark.parametrize("failure", [pa.ArrowNotImplementedError, RuntimeError])
def test_recheck_error_stops_progress(tmp_path, monkeypatch, failure):
    monkeypatch.setattr(ingest.prep, "OUT_DIR", tmp_path)
    monkeypatch.setattr(ingest, "configured", lambda: True)

    def broken(*args):
        raise failure("private")

    async def run(report):
        write_cache(tmp_path)
        monkeypatch.setattr(ingest.pq, "read_metadata", broken)
        return 0

    monkeypatch.setattr(ingest, "run", run)
    with TestClient(create_app(tmp_path / "app.db"), base_url="http://127.0.0.1:8000") as client:
        client.headers["X-Alpha-Session"] = client.get("/api/session").json()["token"]
        for _ in range(200):
            job = client.get("/api/state").json()["ingestion"]
            if job["status"] != "running":
                break
            time.sleep(.01)
        assert job["status"] == "error" and "private" not in job["message"]
        if failure is pa.ArrowNotImplementedError:
            assert "2014.parquet" in job["message"]
