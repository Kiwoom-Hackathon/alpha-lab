"""KRX Open API 일별 원본 수집.

응답을 가공하지 않고 data/raw/krx/<종류>/<날짜>.json.gz에 저장한다.
이미 받은 날짜는 다시 호출하지 않는다. 휴장일은 빈 목록으로 저장된다.

사용:
  python -m data.krx 2018-04-25 2018-05-10            시세와 종목정보를 매일
  python -m data.krx 2014-01-01 2024-12-31 --only price
  python -m data.krx 2014-01-01 2024-12-31 --only info --monthly
"""

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pandas as pd

from data import common

BASE_URL = "https://data-dbg.krx.co.kr/svc/apis/sto/"
ENDPOINTS = {
    "kospi_price": "stk_bydd_trd",
    "kosdaq_price": "ksq_bydd_trd",
    "kospi_info": "stk_isu_base_info",
    "kosdaq_info": "ksq_isu_base_info",
}


def fetch_day(kind: str, day) -> list[dict]:
    day = common.check_allowed(day)
    path = common.RAW_DIR / "krx" / kind / f"{day:%Y%m%d}.json.gz"
    if path.exists():
        return common.load_json(path)
    res = common.get(
        BASE_URL + ENDPOINTS[kind],
        params={"basDd": f"{day:%Y%m%d}"},
        headers={"AUTH_KEY": common.api_key("KRX_API_KEY")},
    )
    try:
        rows = res.json()["OutBlock_1"]
    except (ValueError, KeyError, TypeError):
        raise common.ApiError(f"KRX {kind} {day}: 예상하지 못한 응답 형식") from None
    common.save_json(path, rows)
    return rows


def weekdays(start, end):
    day, end = common.check_allowed(start), common.check_allowed(end)
    while day <= end:
        if day.weekday() < 5:
            yield day
        day += timedelta(days=1)


def month_starts(days):
    """달마다 첫 평일만 남긴다."""
    seen = set()
    for day in days:
        if (day.year, day.month) not in seen:
            seen.add((day.year, day.month))
            yield day


def collect(start, end, kinds=tuple(ENDPOINTS), workers: int = 4, monthly=False) -> None:
    """날짜별로 동시에 받는다. 서버 부담을 줄이려고 동시 요청 수를 작게 둔다."""
    days = list(weekdays(start, end))
    if monthly:
        days = list(month_starts(days))

    def one(day):
        return {kind: len(fetch_day(kind, day)) for kind in kinds}

    with ThreadPoolExecutor(workers) as pool:
        for day, counts in zip(days, pool.map(one, days)):
            print(day, counts, flush=True)


def load(kind: str, start, end) -> pd.DataFrame:
    """저장된 원본을 문자열 그대로 읽는다. API는 호출하지 않는다."""
    frames = []
    for day in weekdays(start, end):
        path = common.RAW_DIR / "krx" / kind / f"{day:%Y%m%d}.json.gz"
        if path.exists():
            rows = common.load_json(path)
            if rows:
                frames.append(pd.DataFrame(rows).assign(date=pd.Timestamp(day)))
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def load_info() -> pd.DataFrame:
    """저장된 두 시장의 종목정보 전체."""
    frames = []
    for kind in ("kospi_info", "kosdaq_info"):
        for path in sorted((common.RAW_DIR / "krx" / kind).glob("*.json.gz")):
            day = pd.Timestamp(path.name[:8])
            frames.append(pd.DataFrame(common.load_json(path)).assign(date=day))
    if not frames:
        raise FileNotFoundError("KRX 종목정보가 없다. data.krx로 먼저 수집한다")
    return pd.concat(frames, ignore_index=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="KRX 일별 원본 수집")
    parser.add_argument("start")
    parser.add_argument("end")
    parser.add_argument("--only", choices=["price", "info"])
    parser.add_argument("--monthly", action="store_true", help="달마다 첫 평일만")
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    chosen = [k for k in ENDPOINTS if not args.only or k.endswith(args.only)]
    collect(args.start, args.end, chosen, args.workers, args.monthly)
