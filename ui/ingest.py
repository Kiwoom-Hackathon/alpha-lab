"""One local import. Only stage identifiers cross the worker's output pipe."""

import os
import asyncio
import json
import signal
from contextlib import suppress

import pyarrow as pa
import pyarrow.parquet as pq
import sys
from tempfile import TemporaryDirectory
from pathlib import Path

from dotenv import dotenv_values

from data import common, dart, krx, prep


STAGES = ("price", "info", "accounts", "prepare")


YEARS = [f"{year}.parquet" for year in range(2014, 2025)]


def cache_issue(directory: Path) -> str | None:
    """Return a display-safe reason, or None for a usable local dataset."""
    name = "meta.json"
    try:
        meta = json.loads((directory / name).read_text(encoding="utf-8"))
        expected_rows = meta["rows"]
        if meta["version"] != prep.data_version():
            return "전처리 버전이 일치하지 않습니다. 원본과 전처리 파일의 버전을 확인하세요."
        required = {"date", "code", *prep.FIELDS, *prep.ENGINE_FIELDS}
        rows = 0
        for name in YEARS:
            info = pq.read_metadata(directory / name)
            if not info.num_rows or not required.issubset(info.schema.names):
                return f"{name}에 데이터 또는 필수 열이 없습니다."
            rows += info.num_rows
        if rows != expected_rows:
            return "연도별 데이터 행 수가 meta.json과 일치하지 않습니다."
    except FileNotFoundError:
        return f"데이터 파일이 없습니다. data/processed/{name}"
    except (OSError, ValueError, KeyError, TypeError, pa.ArrowException):
        return f"{name}을 읽을 수 없습니다. 파일 형식과 접근 권한을 확인하세요."
    return None


def build():
    # Keep the last published dataset intact if preparation fails.
    target = prep.OUT_DIR
    target.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target) as directory:
        stage = Path(directory)
        prep.OUT_DIR = stage
        try:
            prep.build(workers=2)
        finally:
            prep.OUT_DIR = target
        if issue := cache_issue(stage):
            raise ValueError(issue)
        (target / "meta.json").unlink(missing_ok=True)
        for name in [*YEARS, "meta.json"]:
            (stage / name).replace(target / name)


def collect(report):
    for kind in STAGES[:2]:
        report(kind)
        krx.collect("2014-01-01", "2024-12-31",
                    [key for key in krx.ENDPOINTS if key.endswith(kind)])
    report("accounts")
    dart.collect(2015, 2024)
    report("prepare")
    build()


def data_mode():
    # Unknown modes must never opt a local installation into API calls.
    value = os.getenv("ALPHA_DATA_MODE", "").strip()
    if not value:
        value = dotenv_values(common.ROOT / ".env", encoding="utf-8-sig").get("ALPHA_DATA_MODE")
    return (value or "auto").strip().lower()


def configured():
    values = dotenv_values(common.ROOT / ".env", encoding="utf-8-sig")
    return all((os.getenv(key) or values.get(key) or "").strip()
               for key in ("KRX_API_KEY", "DART_API_KEY"))


async def stop_tree(proc):
    """Terminate only the import worker and its preprocessing children."""
    if proc.returncode is not None:
        return
    with suppress(ProcessLookupError):
        if sys.platform == "win32":
            killer = await asyncio.create_subprocess_exec(
                "taskkill.exe", "/PID", str(proc.pid), "/T", "/F",
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )
            if await killer.wait() and proc.returncode is None:
                proc.kill()
        else:
            os.killpg(proc.pid, signal.SIGTERM)
    await proc.wait()


async def run(report):
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "ui.ingest", "--worker", cwd=common.ROOT,
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, start_new_session=sys.platform != "win32",
    )
    try:
        async for line in proc.stdout:
            stage = line.decode().strip()
            if stage in STAGES:
                report(stage)
        return await proc.wait()
    finally:
        await stop_tree(proc)


if __name__ == "__main__":
    from contextlib import redirect_stdout
    from zipfile import BadZipFile

    if not configured():
        sys.exit("KRX_API_KEY와 DART_API_KEY를 .env에 설정하세요.")
    if "--worker" not in sys.argv:
        collect(lambda name: print(name, flush=True))
        sys.exit(0)
    output = sys.stdout
    try:
        with redirect_stdout(None):
            collect(lambda name: print(name, file=output, flush=True))
    except (common.ApiError, BadZipFile):
        sys.exit(2)
    except OSError:
        sys.exit(3)
