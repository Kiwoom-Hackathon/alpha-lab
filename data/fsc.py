"""공공데이터포털 '금융위원회_주식시세정보' 일별 원본 수집.

KRX Open API가 2027-01-29에 끝난 뒤 쓸 시세 공급처다. 2020년 이전 시세는 제공하지 않는다.
응답을 가공하지 않고 data/raw/fsc/price/<날짜>.json.gz에 저장한다. 전처리에는 아직 연결하지 않아
데이터 버전과 연구 결과에 영향을 주지 않는다. 키 발급 방법은 docs/fsc-price.md에 있다.

사용:
  python -m data.fsc 2020-01-01 2024-12-31             이미 받은 날짜는 건너뛴다
  python -m data.fsc 2020-01-01 2024-12-31 --compare   저장된 KRX 원본과 값을 대조한다
"""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from urllib.parse import unquote

import pandas as pd

from data import common, krx

URL = "https://apis.data.go.kr/1160100/GetStockSecuritiesInfoService_V2/getStockPriceInfo_V2"
FIRST_DAY = date(2020, 1, 1)
PAGE_ROWS = 5000  # 하루 약 2,900종목이 한 번에 온다

# 시가총액은 응답 값을 쓰지 않는다. 2023-01-25에 785종목이 틀려 종가와 주식 수로 계산한다.
TO_KRX = {
    "basDt": "BAS_DD", "srtnCd": "ISU_CD", "itmsNm": "ISU_NM", "mrktCtg": "MKT_NM",
    "mkp": "TDD_OPNPRC", "hipr": "TDD_HGPRC", "lopr": "TDD_LWPRC", "clpr": "TDD_CLSPRC",
    "vs": "CMPPREVDD_PRC", "trqu": "ACC_TRDVOL", "trPrc": "ACC_TRDVAL", "lstgStCnt": "LIST_SHRS",
}
TEXT = ["ISU_NM", "MKT_NM"]
NUMBERS = [name for name in TO_KRX.values() if name not in ("BAS_DD", "ISU_CD", *TEXT)] + ["MKTCAP"]


def check_range(value) -> date:
    day = common.check_allowed(value)
    if day < FIRST_DAY:
        raise ValueError(f"{day}: 공공데이터포털은 2020년부터 제공한다")
    return day


def _path(day: date):
    return common.RAW_DIR / "fsc" / "price" / f"{day:%Y%m%d}.json.gz"


def fetch_day(day) -> list[dict]:
    """하루치 전 종목. 휴장일은 빈 목록이다."""
    day = check_range(day)
    path = _path(day)
    if path.exists():
        return common.load_json(path)
    res = common.get(URL, timeout=60, params={
        # 포털은 인코딩된 키와 아닌 키를 모두 보여 준다. 어느 쪽을 넣어도 되게 한다.
        "serviceKey": unquote(common.api_key("DATA_GO_KR_API_KEY")),
        "resultType": "json", "basDt": f"{day:%Y%m%d}", "numOfRows": PAGE_ROWS, "pageNo": 1,
    })
    try:
        body = res.json()
    except ValueError:
        raise common.ApiError(f"금융위 시세 {day}: 예상하지 못한 응답 형식") from None
    try:
        rows, total = body["response"]["body"]["items"]["item"], int(body["response"]["body"]["totalCount"])
    except (KeyError, TypeError, ValueError):
        raise common.ApiError(f"금융위 시세 {day}: {_reason(body)}") from None
    if len(rows) != total:
        raise common.ApiError(f"금융위 시세 {day}: {total}건 중 {len(rows)}건만 받았다")
    common.save_json(path, rows)
    return rows


def _reason(body) -> str:
    """키나 한도 문제도 HTTP 200으로 온다."""
    try:
        header = body["OpenAPI_ServiceResponse"]["cmmMsgHeader"]
        return f"{header['returnAuthMsg']} ({header['errMsg']})"
    except (KeyError, TypeError):
        pass
    try:
        return f"{body['response']['header']['resultMsg']} ({body['response']['header']['resultCode']})"
    except (KeyError, TypeError):
        return "예상하지 못한 응답 형식"


def collect(start, end, workers: int = 4) -> None:
    days = list(krx.weekdays(check_range(start), check_range(end)))
    # 인증 오류 등이 발생하면 다음 묶음은 요청하지 않는다.
    with ThreadPoolExecutor(workers) as pool:
        for i in range(0, len(days), workers):
            for day, rows in zip(days[i : i + workers], pool.map(fetch_day, days[i : i + workers])):
                print(day, len(rows), flush=True)


def to_krx(rows: list[dict]) -> pd.DataFrame:
    """KRX 일별 시세와 같은 열 이름으로 바꾼다. KRX 수집 대상이 아닌 코넥스는 뺀다.

    코스닥 소속부(SECT_TP_NM)는 이 자료에 없다.
    """
    out = pd.DataFrame(rows, columns=list(TO_KRX)).rename(columns=TO_KRX)
    out = out[out["MKT_NM"].isin(["KOSPI", "KOSDAQ"])].reset_index(drop=True)
    for name in NUMBERS[:-1]:
        out[name] = pd.to_numeric(out[name])
    out["MKTCAP"] = out["TDD_CLSPRC"] * out["LIST_SHRS"]
    return out


def compare_day(day) -> Counter:
    """저장된 두 원본을 한 종목씩 대조한다. 값이 다른 항목은 항목 이름으로 센다."""
    day = check_range(day)
    kinds = [common.RAW_DIR / "krx" / kind / f"{day:%Y%m%d}.json.gz" for kind in ("kospi_price", "kosdaq_price")]
    if not _path(day).exists() or not all(path.exists() for path in kinds):
        return Counter({"원본 없는 날": 1})
    ours = to_krx(common.load_json(_path(day))).set_index("ISU_CD")
    theirs = pd.DataFrame([row for path in kinds for row in common.load_json(path)],
                          columns=["ISU_CD", *TEXT, *NUMBERS]).set_index("ISU_CD")
    both = ours.index.intersection(theirs.index)
    found = Counter({"거래일": int(len(both) > 0), "대조한 행": len(both),
                     "KRX에만 있는 행": len(theirs) - len(both), "금융위에만 있는 행": len(ours) - len(both)})
    ours, theirs = ours.loc[both], theirs.loc[both]
    for name in TEXT:
        found[name] = int((ours[name] != theirs[name]).sum())
    for name in NUMBERS:
        a, b = ours[name], pd.to_numeric(theirs[name])
        found[name] = int((a.ne(b) & ~(a.isna() & b.isna())).sum())
    return found


def compare(start, end) -> Counter:
    total = Counter()
    for day in krx.weekdays(check_range(start), check_range(end)):
        found = compare_day(day)
        if any(count for name, count in found.items() if name not in ("거래일", "대조한 행")):
            print(day, {name: count for name, count in found.items() if count}, flush=True)
        total.update(found)
    return total


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="금융위원회 주식시세 수집")
    parser.add_argument("start")
    parser.add_argument("end")
    parser.add_argument("--compare", action="store_true", help="받지 않고 저장된 KRX 원본과 대조한다")
    args = parser.parse_args()
    if args.compare:
        for name, count in compare(args.start, args.end).items():
            print(f"{name}: {count:,}")
    else:
        collect(args.start, args.end)
