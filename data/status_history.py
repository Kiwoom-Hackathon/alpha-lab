"""날짜·종목별 관리종목, 거래정지, 정리매매 이력을 만든다.

KIND 상세검색 엑셀과 DART 시장조치 공시(코스닥 거래정지·정리매매)를 KRX 시세와 맞춰
data/raw/status/status.csv에 저장한다. 원본을 받는 방법은 docs/status-history.md에 있다.

사용: python -m data.status_history --collect   (DART 공시도 새로 받는다)
      python -m data.status_history             (저장된 원본으로 다시 만든다)
"""

import argparse
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from pathlib import Path

import numpy as np
import pandas as pd

from data import common, dart, prep

FLAGS = ["is_managed", "halted", "liquidating"]
KOSPI_FILER, KOSDAQ_FILER = "유가증권시장본부", "코스닥시장본부"
KIND_SOURCES = {"KOSPI": ("kind", KOSPI_FILER), "KOSDAQ": ("kind_kosdaq", KOSDAQ_FILER)}
# 시장·종류별로 받아야 하는 첫 해. 코스피는 2014년 전에 시작해 이어진 상태도 공시로 잡는다.
# 코스닥은 시세 첫날의 KRX 소속부로 시작 상태를 안다.
KIND_FROM = {("KOSPI", "managed"): 2010, ("KOSPI", "delisted"): 2014, ("KOSPI", "halt"): 2013,
             ("KOSDAQ", "managed"): 2014}

# 공시의 종목코드는 보통주로 나오지만 우선주나 ETF만 대상인 공시
OTHER_SECURITY = re.compile(r"우선주|종류주|우B|\d우|우\)|신주인수권|ETF|ETN|ELW")
LIQUIDATION_OPEN = re.compile(r"정리매매.*(?:개시|재개)")
LIQUIDATION_STOP = re.compile(r"보류|주권매매거래정지(?!해제|기간)")

# 정지를 끝내기만 하는 공시. '매매거래정지 및 정지해제'는 정지와 해제를 함께 알리므로 남긴다.
HALT_RELEASE = re.compile(r"거래정지의?\s*해제")

FILING_LEAD = 5       # 정지 공시가 무거래보다 먼저 나올 수 있는 거래일 수
LONG_NO_TRADE = 10    # 공시가 없어도 이 거래일을 넘겨 거래가 없으면 정지로 본다
LIQUIDATION_DAYS = 7
LIQUIDATION_WAIT = 10  # 코스닥 개시 공시 뒤 이 거래일 안에 거래가 시작돼야 한다


# ---------- 원본 ----------

class _Rows(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows, self.cell = [], None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self.rows.append([])
        elif tag in ("td", "th"):
            self.cell = ""

    def handle_data(self, data):
        if self.cell is not None:
            self.cell += data

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self.cell is not None and self.rows:
            self.rows[-1].append(" ".join(self.cell.split()))
            self.cell = None


def _kind_of(title: str) -> str | None:
    # '[정정]' 표시를 떼고, 다른 종류의 이름이 사유로 들어가는 괄호 안은 보지 않는다.
    title = re.sub(r"^\[[^]]*\]\s*", "", title).split("(")[0]
    if title.startswith("상장폐지기준"):
        return "managed"  # 보고서명 '관리종목' 검색에 함께 나온다
    if title.startswith("상장폐지"):
        return "delisted"
    if "관리종목" in title:
        return "managed"
    return "halt" if "정지" in title else None


def read_kind(folder: Path, market: str = "KOSPI") -> pd.DataFrame:
    """KIND 엑셀(실제로는 HTML 표)을 모두 읽는다. 그 시장본부가 낸 공시만 쓴다."""
    filer = KIND_SOURCES[market][1]
    frames = []
    for path in sorted(folder.glob("*.xls")):
        parser = _Rows()
        parser.feed(path.read_bytes().decode("cp949", errors="replace"))
        rows = [r for r in parser.rows if len(r) == 6 and r[0].isdigit()]
        if not rows:
            raise ValueError(f"{path.name}: KIND 상세검색 결과가 아니다")
        # 다른 시장이 섞인 파일은 번호가 달라 누락 검사를 할 수 없다.
        if {r[5] for r in rows} != {filer}:
            print(f"건너뜀 ({filer} 외 공시 포함):", path.name)
            continue
        frames.append(pd.DataFrame(rows, columns=["no", "time", "name", "isu_cd", "title", "filer"]))
    if not frames:
        raise FileNotFoundError(f"{folder}에 KIND 엑셀이 없다. docs/status-history.md 참고")
    out = pd.concat(frames, ignore_index=True)
    out["no"], out["time"] = out["no"].astype(int), pd.to_datetime(out["time"])
    out["kind"], out["market"] = out["title"].map(_kind_of), market
    out = out[out["time"].dt.date <= common.LAST_ALLOWED].drop_duplicates()
    return out.sort_values(["time", "no"], ignore_index=True)  # 같은 시각이면 접수 순서


def missing_kind(filings: pd.DataFrame) -> list[str]:
    """연도별 번호가 1부터 끝까지 있는지 본다. 1년 단위로 받은 파일을 전제로 한다."""
    problems = []
    for (market, kind), first in KIND_FROM.items():
        part = filings[(filings["market"] == market) & (filings["kind"] == kind)]
        for year in range(first, common.LAST_ALLOWED.year + 1):
            numbers = set(part.loc[part["time"].dt.year == year, "no"])
            lost = set(range(1, max(numbers, default=0) + 1)) - numbers
            if not numbers or lost:
                problems.append(f"{market} {kind} {year}: " + (f"{len(lost)}건 누락" if numbers else "파일 없음"))
    return problems


def collect_dart(workers: int = 4) -> list[dict]:
    """2013년부터의 코스닥 시장조치 공시. 회사를 지정하지 않으면 3개월씩만 조회된다."""
    def page(job):
        start, end, number = job
        body = dart.call("list.json", bgn_de=start, end_de=end, pblntf_detail_ty="I003",
                         page_no=number, page_count=100).json()
        if body.get("status") not in ("000", "013"):
            raise common.ApiError(f"DART list.json: {body.get('status')} {body.get('message')}")
        return body

    quarters = pd.period_range("2013Q1", pd.Period(common.LAST_ALLOWED, "Q"), freq="Q")
    spans = [(f"{q.start_time:%Y%m%d}", f"{q.end_time:%Y%m%d}") for q in quarters]
    with ThreadPoolExecutor(workers) as pool:
        first = list(pool.map(page, [(*span, 1) for span in spans]))
        jobs = [(*span, n) for span, body in zip(spans, first)
                for n in range(2, int(body.get("total_page", 1)) + 1)]
        bodies = first + list(pool.map(page, jobs))
    found = {r["rcept_no"]: r for body in bodies for r in body.get("list", [])}
    expected = sum(int(body.get("total_count", 0)) for body in first)
    if len(found) != expected:
        raise common.ApiError(f"DART 시장조치 공시 {expected}건 중 {len(found)}건만 받았다")
    rows = [r for r in found.values() if r["flr_nm"] == KOSDAQ_FILER]
    common.save_json(_dart_path(), rows)
    return rows


def _dart_path() -> Path:
    return common.RAW_DIR / "status" / "dart_kosdaq.json.gz"


def dart_frame(rows: list[dict], codes: dict[str, str]) -> pd.DataFrame:
    """공시를 종목코드, 날짜, 제목으로 줄인다. 빈 종목코드는 고유번호로 채운다."""
    stock_of = {corp: stock for stock, corp in codes.items()}
    return pd.DataFrame({
        "isu_cd": [r["stock_code"].strip() or stock_of.get(r["corp_code"], "") for r in rows],
        "time": pd.to_datetime([r["rcept_dt"] for r in rows], format="%Y%m%d"),
        "title": [r["report_nm"] for r in rows],
    })


# ---------- 상태 ----------

def managed_intervals(filings: pd.DataFrame, already: dict | None = None) -> list[tuple]:
    """(종목코드, 지정 공시일, 해제 공시일 또는 None).

    사유 추가·변경·일부해제는 지정이 이어지는 것으로 본다. 지정 공시 없이 나온
    사유변경은 그날부터 지정된 것으로 보고, 짝이 없는 해제는 버린다.
    already는 공시를 보기 전부터 관리종목이던 {종목코드: 시작일}이다.
    """
    already = dict(already or {})
    part = filings[(filings["kind"] == "managed") & ~filings["title"].str.contains(OTHER_SECURITY)]
    found = []
    for code, group in part.sort_values("time", kind="stable").groupby("isu_cd"):
        start = already.pop(code, None)
        for row in group.itertuples():
            # 괄호 안의 '매매거래정지 및 정지해제'는 관리종목 해제가 아니다.
            title = row.title.split("(")[0]
            if "해제" in title and "일부" not in title:
                if start is not None:
                    found.append((code, start, row.time.normalize()))
                start = None
            elif ("지정" in title or "사유변경" in title) and start is None:
                start = row.time.normalize()
        if start is not None:
            found.append((code, start, None))
    return found + [(code, start, None) for code, start in already.items()]


def split_listings(df, day, kind, dart_filings):
    """시세가 끊겼다 다시 나온 종목(재상장)은 상장 구간마다 다른 종목코드로 나눈다.

    공시는 그날까지 시작된 마지막 구간에만 붙여, 상장폐지 전의 상태가 재상장 뒤로
    넘어가지 않게 한다. 거래정지는 시세 행이 남아 있어 구간이 나뉘지 않는다.
    """
    again = (df["isu_cd"] == df["isu_cd"].shift()) & (np.diff(day, prepend=day[:1]) > 1)
    starts = df.loc[again].groupby("isu_cd")["date"].apply(list).to_dict()

    def label(codes, times):
        out = []
        for code, when in zip(codes, times):
            order = sum(start <= when for start in starts.get(code, ()))
            out.append(f"{code}#{order + 1}" if order else code)
        return out

    df, moved = df.copy(), df["isu_cd"].isin(list(starts))
    df.loc[moved, "isu_cd"] = label(df.loc[moved, "isu_cd"], df.loc[moved, "date"])
    return df, *(f.assign(isu_cd=label(f["isu_cd"], f["time"])) for f in (kind, dart_filings))


def build(prices: pd.DataFrame, kind: pd.DataFrame, dart_filings: pd.DataFrame) -> pd.DataFrame:
    """시세의 모든 (date, code)에 세 상태를 붙인다. 그날까지 나온 정보만 쓴다."""
    df = prices.sort_values(["isu_cd", "date"], ignore_index=True)
    days = pd.DatetimeIndex(np.sort(df["date"].unique()))
    day = days.get_indexer(df["date"])
    df, kind, dart_filings = split_listings(df, day, kind, dart_filings)
    rows_of = df.groupby("isu_cd").indices
    traded = df["traded"].to_numpy(dtype=bool)

    def next_day(when):
        """공시 다음 거래일. 장 마감 뒤 공시가 많아 당일에는 적용하지 않는다."""
        return days.searchsorted(when, side="right")

    def managed_by_filing(market, already=None):
        out = np.zeros(len(df), dtype=bool)
        for code, start, end in managed_intervals(kind[kind["market"] == market], already):
            rows = rows_of.get(code, np.array([], dtype=int))
            begin, stop = np.searchsorted(day[rows], [next_day(start), len(days) if end is None else next_day(end)])
            out[rows[begin:stop]] = True
        return pd.Series(out, index=df.index)

    # 관리종목: 코스피는 KIND 공시. 코스닥은 KRX 소속부에 KIND 공시를 더한다.
    # 소속부는 하나만 나와서 투자주의환기종목이나 외국기업이면 관리종목이 가려진다.
    krx = df["is_managed"].astype("boolean")
    first = df.loc[(day == 0) & df["market"].eq("KOSDAQ") & krx.fillna(False), "isu_cd"]
    managed = (krx | managed_by_filing("KOSDAQ", dict.fromkeys(first, days[0]))).mask(
        df["market"].eq("KOSPI"), managed_by_filing("KOSPI"))

    return pd.DataFrame({
        "date": df["date"], "code": df["code"], "is_managed": managed,
        "halted": _halted(df, day, days, traded, kind, dart_filings),
        "liquidating": _liquidating(rows_of, day, days, traded, kind, dart_filings),
    }).sort_values(["date", "code"], ignore_index=True)


def _halted(df, day, days, traded, kind, dart_filings) -> np.ndarray:
    """거래가 없는 구간 중 정지 공시가 확인된 날. 장중에만 멈춘 날은 거래일로 둔다."""
    halts = kind[(kind["kind"] == "halt") & ~kind["title"].str.contains(OTHER_SECURITY)]
    halts = pd.concat([halts, dart_filings[dart_filings["title"].str.contains("거래정지")]])
    halts = halts[~halts["title"].str.contains(HALT_RELEASE)]
    filed = defaultdict(list)
    for code, when in zip(halts["isu_cd"], halts["time"].dt.normalize()):
        # 시세가 시작되기 전의 공시는 -1
        filed[code].append(days.searchsorted(when) if when >= days[0] else -1)

    change = (df["isu_cd"] != df["isu_cd"].shift()) | (df["traded"] != df["traded"].shift())
    out = np.zeros(len(df), dtype=bool)
    for rows in df.groupby(change.cumsum()).indices.values():
        if traded[rows[0]]:
            continue
        first, last = day[rows[0]], day[rows[-1]]
        known = [d for d in filed[df.at[rows[0], "isu_cd"]]
                 if (d >= 0 and first - FILING_LEAD <= d <= last) or (d < 0 and first == 0)]
        if known:
            out[rows[day[rows] >= min(known)]] = True
        out[rows[LONG_NO_TRADE:]] = True
    return out


def _liquidating(rows_of, day, days, traded, kind, dart_filings) -> np.ndarray:
    out = np.zeros(len(day), dtype=bool)
    # 코스피: 상장폐지 공시 다음 거래일부터 거래된 7일. 시세가 나중에 끝났는지는 보지 않는다.
    delisted = kind[(kind["kind"] == "delisted") & ~kind["title"].str.contains(OTHER_SECURITY)]
    for row in delisted.itertuples():
        rows = rows_of.get(row.isu_cd)
        if rows is None:
            continue
        after = day[rows] >= days.searchsorted(row.time.normalize(), side="right")
        out[rows[after & traded[rows]][:LIQUIDATION_DAYS]] = True

    # 코스닥: 개시·재개 공시 다음 거래일부터 7거래일. 보류되거나 다시 정지되면 거기까지
    for code, group in dart_filings.groupby("isu_cd"):
        opened = group.loc[group["title"].str.contains(LIQUIDATION_OPEN), "time"].sort_values()
        rows = rows_of.get(code)
        if rows is None or opened.empty:
            continue
        stops = group.loc[group["title"].str.contains(LIQUIDATION_STOP), "time"]
        for when in opened:
            first = days.searchsorted(when, side="right")
            # 보류·재정지 공시일까지 포함한다. 휴일 공시면 그 전 거래일까지다.
            stop = days.searchsorted(stops[stops > when].min(), side="right") if (stops > when).any() else len(days)
            inside = rows[(day[rows] >= first) & (day[rows] < stop) & traded[rows]]
            if len(inside) and day[inside[0]] - first < LIQUIDATION_WAIT:
                out[inside[:LIQUIDATION_DAYS]] = True
    return out


def main(collect: bool = False) -> Path:
    folder = common.RAW_DIR / "status"
    kind = pd.concat([read_kind(folder / name, market) for market, (name, _) in KIND_SOURCES.items()],
                     ignore_index=True)
    problems = missing_kind(kind)
    for problem in problems:
        print("KIND 확인 필요:", problem)
    if problems:
        raise ValueError("KIND 원본이 빠져 결과를 만들지 않는다. 빠진 페이지를 받아 다시 실행한다")
    if not collect and not _dart_path().exists():
        raise FileNotFoundError("DART 시장조치 공시가 없다. --collect로 먼저 받는다")
    rows = collect_dart() if collect else common.load_json(_dart_path())
    prices = prep.load("2014-01-01", common.LAST_ALLOWED, ["isu_cd", "market", "is_managed", "traded"])
    out = build(prices, kind, dart_frame(rows, dart.corp_codes()))

    path = folder / "status.csv"
    tmp = path.with_name(path.name + ".tmp")
    out.assign(date=out["date"].dt.strftime("%Y-%m-%d")).to_csv(tmp, index=False, encoding="utf-8")
    tmp.replace(path)
    print(f"{len(out):,}행 저장", {c: int(out[c].sum()) for c in FLAGS},
          "미확인", {c: int(out[c].isna().sum()) for c in FLAGS})
    return path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="거래 상태 이력 생성")
    parser.add_argument("--collect", action="store_true", help="DART 시장조치 공시를 새로 받는다")
    main(parser.parse_args().collect)
