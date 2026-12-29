"""수집기 공통: 경로, 날짜 제한, 키 로딩, 재시도, 원본 저장."""

import gzip
import json
import os
import time
from datetime import date, datetime
from pathlib import Path

import requests
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = ROOT / "data" / "raw"

# DESIGN.md 8.1: 2024-12-31 이후 데이터는 읽지 않는다.
LAST_ALLOWED = date(2024, 12, 31)


class ApiError(RuntimeError):
    """API 호출 실패. 메시지에 인증키를 담지 않는다."""


def parse_day(value) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return datetime.strptime(str(value).replace("-", ""), "%Y%m%d").date()


def check_allowed(value) -> date:
    day = parse_day(value)
    if day > LAST_ALLOWED:
        raise ValueError(f"{day}: {LAST_ALLOWED} 이후 데이터는 수집하지 않는다 (DESIGN.md 8.1)")
    return day


def api_key(name: str) -> str:
    load_dotenv(ROOT / ".env", encoding="utf-8-sig")
    key = os.environ.get(name, "").strip()
    if not key:
        raise ApiError(f"{name}가 .env에 없다")
    return key


def get(url, *, params=None, headers=None, retries=3, timeout=30, pause=1.0):
    """GET 요청. 연결 오류, 429, 5xx만 재시도한다."""
    problem = ""
    for attempt in range(retries):
        if attempt:
            time.sleep(pause * 2 ** (attempt - 1))
        try:
            res = requests.get(url, params=params, headers=headers, timeout=timeout)
        except requests.RequestException as exc:
            # 예외 문자열에는 인증키가 든 URL이 들어갈 수 있어 종류만 남긴다.
            problem = type(exc).__name__
            continue
        if res.status_code == 200:
            return res
        problem = f"HTTP {res.status_code}"
        if res.status_code != 429 and res.status_code < 500:
            break
    raise ApiError(f"{url} 호출 실패: {problem}")


def save_json(path: Path, obj) -> None:
    """임시 파일에 쓴 뒤 교체해, 중단돼도 깨진 캐시가 남지 않게 한다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with gzip.open(tmp, "wt", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)


def load_json(path: Path):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return json.load(f)
