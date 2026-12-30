"""Open DART 주요계정과 주요사항보고서 원본 수집.

응답을 data/raw/dart/accounts/<연도>_<보고서>.json.gz에 저장한다.
정정된 보고서는 API가 최신 정정본만 주므로, 접수일이 2024-12-31을 넘는 행은
저장하지 않고 해당 기업의 고유번호만 남긴다.

사용: python -m data.dart 2015 2024   (KRX 종목정보를 먼저 받아야 한다)
"""

import argparse
import io
import re
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from xml.etree import ElementTree

from data import common, krx

BASE_URL = "https://opendart.fss.or.kr/api/"
REPORTS = {"Q1": "11013", "H1": "11012", "Q3": "11014", "FY": "11011"}
BATCH = 100  # 다중회사 API의 1회 조회 한도

# 감자, 분할, 분할합병, 합병 결정
DISCLOSURES = ("crDecsn", "cmpDvDecsn", "cmpDvmgDecsn", "cmpMgDecsn")

# 위 API에 없는 분할·병합·합병·주식교환은 공시 제목으로 확인한다. 자회사 공시는 제외한다.
TITLES = re.compile(r"분할|병합|합병|주식교환|주식이전|교환ㆍ이전|감자")
OTHER_COMPANY = re.compile(r"자회사|종속회사")
TITLE_DAYS = 400  # 사건일 전 공시를 찾는 기간


def call(endpoint: str, **params):
    return common.get(
        BASE_URL + endpoint,
        params={"crtfc_key": common.api_key("DART_API_KEY"), **params},
    )


def call_list(endpoint: str, **params) -> list[dict]:
    """목록형 API 호출. 013(자료 없음)은 빈 목록, 그 외 오류는 예외."""
    body = call(endpoint, **params).json()
    if body.get("status") == "013":
        return []
    if body.get("status") != "000":
        raise common.ApiError(f"DART {endpoint}: {body.get('status')} {body.get('message')}")
    return body["list"]


def corp_codes() -> dict[str, str]:
    """종목코드 → DART 고유번호. 상장폐지 기업도 포함된다."""
    path = common.RAW_DIR / "dart" / "corp_codes.json.gz"
    if path.exists():
        return common.load_json(path)
    archive = zipfile.ZipFile(io.BytesIO(call("corpCode.xml").content))
    root = ElementTree.fromstring(archive.read(archive.namelist()[0]))
    codes = {}
    for corp in root.iter("list"):
        stock = (corp.findtext("stock_code") or "").strip()
        if stock:
            codes[stock] = corp.findtext("corp_code").strip()
    common.save_json(path, codes)
    return codes


def _select_accounts(corps, rows, dropped_corps=()):
    """API 응답과 캐시에 같은 기업 및 접수일 제한을 적용한다."""
    requested = set(corps)
    dropped = requested.intersection(dropped_corps)
    kept = []
    for row in rows:
        if row["corp_code"] not in requested:
            continue
        if common.parse_day(row["rcept_no"][:8]) <= common.LAST_ALLOWED:
            kept.append(row)
        else:
            dropped.add(row["corp_code"])
    return {"corps": corps, "rows": kept, "dropped_corps": sorted(dropped)}


def fetch_accounts(corps, year: int, report: str, workers: int = 4) -> dict:
    """여러 기업의 주요계정. {"corps", "rows", "dropped_corps"}

    캐시에 없는 기업만 조회해 기존 캐시에 합친다.
    """
    common.check_allowed(date(year, 1, 1))
    corps = sorted(set(corps))
    path = common.RAW_DIR / "dart" / "accounts" / f"{year}_{report}.json.gz"
    cached = {"corps": [], "rows": [], "dropped_corps": []}
    if path.exists():
        cached = common.load_json(path)
    todo = sorted(set(corps) - set(cached["corps"]))
    if not todo and path.exists():
        return _select_accounts(corps, cached["rows"], cached["dropped_corps"])

    def one(batch):
        return call_list(
            "fnlttMultiAcnt.json",
            corp_code=",".join(batch),
            bsns_year=str(year),
            reprt_code=REPORTS[report],
        )

    batches = [todo[i : i + BATCH] for i in range(0, len(todo), BATCH)]
    with ThreadPoolExecutor(workers) as pool:
        new_rows = [row for batch in pool.map(one, batches) for row in batch]
    merged = _select_accounts(
        sorted({*cached["corps"], *todo}), cached["rows"] + new_rows, cached["dropped_corps"]
    )
    common.save_json(path, merged)
    return _select_accounts(corps, merged["rows"], merged["dropped_corps"])


def fetch_disclosures(corps, workers: int = 8) -> dict:
    """기업별 주요사항보고서. {고유번호: {API 이름: 행 목록}}

    없는 기업만 조회하고, 중단돼도 이어받도록 100개사마다 저장한다.
    """
    path = common.RAW_DIR / "dart" / "disclosures.json.gz"
    saved = common.load_json(path) if path.exists() else {}
    todo = sorted(set(corps) - set(saved))

    def one(corp):
        found = {}
        for endpoint in DISCLOSURES:
            rows = call_list(
                f"{endpoint}.json",
                corp_code=corp,
                bgn_de="20150101",
                end_de=f"{common.LAST_ALLOWED:%Y%m%d}",
            )
            rows = [r for r in rows if common.parse_day(r["rcept_no"][:8]) <= common.LAST_ALLOWED]
            if rows:
                found[endpoint] = rows
        return found

    with ThreadPoolExecutor(workers) as pool:
        for i in range(0, len(todo), BATCH):
            batch = todo[i : i + BATCH]
            saved.update(zip(batch, pool.map(one, batch)))
            common.save_json(path, saved)
            print("공시", i + len(batch), "/", len(todo), flush=True)
    return {c: saved[c] for c in corps}


def fetch_titles(events, workers: int = 4, path=None) -> dict:
    """사건일 전날까지 나온 기업행위 공시. {(고유번호, 사건일): [[접수일, 제목], ...]}

    접수 시각을 알 수 없으므로 사건 당일 공시도 담지 않는다. 저장된 사건은 다시 조회하지 않는다.
    기본 저장 위치는 전처리 버전에 들어간다. 전처리 뒤에 조회하는 쪽은 path를 따로 준다.
    """
    path = path or common.RAW_DIR / "dart" / "titles.json.gz"
    saved = common.load_json(path) if path.exists() else {}
    keys = {(corp, common.check_allowed(day)): f"{corp}:{common.parse_day(day):%Y%m%d}" for corp, day in events}
    todo = sorted((key, corp, day) for (corp, day), key in keys.items() if key not in saved)

    def one(item):
        _, corp, day = item
        rows, page = [], 1
        while True:
            body = call("list.json", corp_code=corp, bgn_de=f"{day - timedelta(days=TITLE_DAYS):%Y%m%d}",
                        end_de=f"{day - timedelta(days=1):%Y%m%d}", page_no=page, page_count=100).json()
            if body.get("status") == "013":
                break
            if body.get("status") != "000":
                raise common.ApiError(f"DART list.json: {body.get('status')} {body.get('message')}")
            rows += body["list"]
            if page >= body["total_page"]:
                break
            page += 1
        return select_titles(rows, day)

    with ThreadPoolExecutor(workers) as pool:
        for i in range(0, len(todo), BATCH):
            batch = todo[i : i + BATCH]
            saved.update(zip([key for key, *_ in batch], pool.map(one, batch)))
            common.save_json(path, saved)
    return {event: saved[key] for event, key in keys.items()}


def select_titles(rows, day) -> list:
    """사건일 전날까지 나온 그 회사 자신의 기업행위 공시만 남긴다."""
    found = []
    for row in rows:
        title = " ".join(row["report_nm"].split())
        if common.parse_day(row["rcept_dt"]) < day and TITLES.search(title) and not OTHER_COMPANY.search(title):
            found.append([row["rcept_dt"], title])
    return sorted(found)


def target_corps() -> list[str]:
    """2014~2024년에 상장된 적 있는 보통주 기업. 스팩, 리츠, 펀드는 뺀다."""
    info = krx.load_info()
    keep = (
        (info["KIND_STKCERT_TP_NM"] == "보통주")
        & info["SECUGRP_NM"].isin(["주권", "외국주권"])
        & ~info["SECT_TP_NM"].str.startswith("SPAC")
    )
    codes = corp_codes()
    stocks = sorted(set(info.loc[keep, "ISU_SRT_CD"]))
    missing = [s for s in stocks if s not in codes]
    if missing:
        print("DART 고유번호 없음:", missing, flush=True)
    return sorted({codes[s] for s in stocks if s in codes})


def collect(first: int, last: int) -> None:
    common.check_allowed(date(first, 1, 1))
    common.check_allowed(date(last, 1, 1))
    corps = target_corps()
    print("대상 기업", len(corps), flush=True)
    for year in range(first, last + 1):
        for report in REPORTS:
            got = fetch_accounts(corps, year, report)
            found = len({r["corp_code"] for r in got["rows"]})
            print(year, report, "기업", found, "제외", len(got["dropped_corps"]), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="DART 주요계정 원본 수집")
    parser.add_argument("first", type=int)
    parser.add_argument("last", type=int)
    args = parser.parse_args()
    collect(args.first, args.last)
