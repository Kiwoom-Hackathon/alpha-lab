"""코스닥 기업 사업보고서의 "사업의 내용"이 전년도와 얼마나 달라졌는지 계산한다.

원문은 data/raw/reports에, 결과는 data/processed/reports.parquet에 저장한다.
원문 묶음을 그대로 보관하므로 추출 방식을 바꿔도 다시 받지 않는다.
정정본은 접수된 다음 거래일부터만 쓴다.

사용: python -m data.reports collect   (코스닥 전체. 중단하면 이어받는다)
      python -m data.reports build     (전체 수집 뒤 값 계산)
"""

import argparse
import html
import io
import math
import os
import re
import zipfile
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from functools import partial

import numpy as np
import pandas as pd

from data import common, dart, prep

# 수식에 노출하는 필드. 모두 가장 최근 사업보고서와 그 전년도를 비교한 비율이다.
REPORT_FIELDS = ["text_change", "revenue_growth", "op_income_change"]
KOSDAQ_ONLY = "사업보고서 필드는 코스닥 기업 자료만 있습니다. 대상을 코스닥으로 정하세요."
EVENT_COLUMNS = ["code", "filed", "valid_until", *REPORT_FIELDS]
MARKET = "KOSDAQ"
FIRST_FILED = "20150101"  # 재무 원본의 첫 사업보고서(2015년 결산)와 비교할 2014년 결산부터
MAX_FAILURES = 10  # 연달아 실패하면 네트워크 문제로 보고 멈춘다.
VALID_DAYS = 480  # 다음 사업보고서의 제출 기한까지. 더 늦으면 결측으로 둔다.

REPORT_NAME = re.compile(r"^(?P<tags>(?:\[[^\]]*\]\s*)*)사업보고서\s*\((?P<year>\d{4})\.(?P<month>\d{2})\)")
TITLE = re.compile(r"<TITLE\b[^>]*>(.*?)</TITLE\s*>", re.S | re.I)
SECTION_EDGE = re.compile(r"</?SECTION-1\b", re.I)
BUSINESS = re.compile(r"^(?:[IVXⅠ-Ⅻ]+|\d+)?[.\s]*사업의내용$", re.I)
CHAPTER = re.compile(r"^(?:[IVX]+\.|[Ⅰ-Ⅻ]\.?)", re.I)
EDITOR_NOTE = re.compile(r"<(COMMENT|LIBRARYLIST)\b[^>]*>.*?</\1\s*>", re.S | re.I)  # 작성 도구가 남긴 삽입 안내
TAG = re.compile(r"<[^>]*>")
WORD = re.compile(r"[가-힣]+|[A-Za-z]+")


class ServiceError(common.ApiError):
    """호출 한도 초과처럼 모든 기업에 해당하는 DART 오류."""


def _dir():
    return common.RAW_DIR / "reports"


def output_path():
    return prep.OUT_DIR / "reports.parquet"


# ---------- 수집 ----------

def kosdaq_codes() -> pd.DataFrame:
    """코스닥에 상장된 적 있는 일반 기업 보통주의 내부 코드와 DART 고유번호."""
    parts = []
    for year in range(2014, common.LAST_ALLOWED.year + 1):
        part = pd.read_parquet(
            prep.OUT_DIR / f"{year}.parquet",
            columns=["code", "isu_cd", "stock_kind", "is_spac"],
            filters=[("market", "==", MARKET)],
        )
        keep = part.stock_kind.isin(["보통주", "보통주권", "보통"]) & ~part.is_spac.fillna(True).astype(bool)
        parts.append(part.loc[keep, ["code", "isu_cd"]].drop_duplicates())
    codes = pd.concat(parts).drop_duplicates()
    codes["corp"] = codes["isu_cd"].map(dart.corp_codes())
    return codes.dropna(subset="corp").sort_values("code", ignore_index=True)


def parse_report(row) -> dict | None:
    """공시 목록 한 줄. 사업보고서가 아니거나 본문이 바뀌지 않는 첨부 공시는 None."""
    name = REPORT_NAME.match(" ".join(row["report_nm"].split()))
    filed = common.parse_day(row["rcept_dt"])
    if not name or filed > common.LAST_ALLOWED or ("첨부" in name["tags"] and "기재정정" not in name["tags"]):
        return None
    return dict(
        rcept_no=row["rcept_no"],
        filed=f"{filed:%Y%m%d}",
        period=f"{name['year']}-{name['month']}",
        corrected="정정" in name["tags"],
    )


def fetch_list(corp: str) -> list[dict]:
    """정정 전 원본까지 포함한 사업보고서 목록."""
    rows, page = [], 1
    while True:
        body = dart.call(
            "list.json", corp_code=corp, bgn_de=FIRST_FILED, end_de=f"{common.LAST_ALLOWED:%Y%m%d}",
            last_reprt_at="N", pblntf_ty="A", pblntf_detail_ty="A001", page_no=page, page_count=100,
        ).json()
        if body.get("status") == "013":
            break
        if body.get("status") != "000":
            raise ServiceError(f"DART list.json: {body.get('status')} {body.get('message')}")
        rows += body["list"]
        if page >= int(body["total_page"]):
            break
        page += 1
    found = [parsed for row in rows if (parsed := parse_report(row))]
    return sorted(found, key=lambda r: (r["filed"], r["rcept_no"]))


def _decode(data: bytes) -> str:
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp949", errors="replace")


def _plain(markup: str) -> str:
    text = TAG.sub(" ", EDITOR_NOTE.sub(" ", markup).replace("&cr;", " "))
    return " ".join(html.unescape(text).split())


def extract_business(document: str) -> str | None:
    """원문에서 "사업의 내용" 장만 글로 뽑는다. 장이 없으면 None.

    정정 설명에도 같은 제목이 나올 수 있어 가장 긴 장을 고른다.
    """
    titles = [(m, "".join(_plain(m[1]).split())) for m in TITLE.finditer(document)]
    best = ""
    for i, (match, name) in enumerate(titles):
        if not BUSINESS.match(name):
            continue
        edge = SECTION_EDGE.search(document, match.end())
        # SECTION 표시가 없으면 로마 숫자로 시작하는 다음 장 제목까지로 본다.
        chapter = next((m.start() for m, n in titles[i + 1:] if CHAPTER.match(n)), len(document))
        end = min(edge.start() if edge else len(document), chapter)
        text = _plain(document[match.end():end])
        if len(text) > len(best):
            best = text
    return best or None


def _archive(rcept_no: str):
    return _dir() / "zip" / f"{rcept_no}.zip"


def fetch_original(rcept_no: str) -> bool:
    """원문 묶음을 그대로 저장한다. DART에 원문 파일이 없으면 False."""
    path = _archive(rcept_no)
    if path.exists():
        return True
    data = dart.call("document.xml", rcept_no=rcept_no).content
    if not data.startswith(b"PK"):
        reply = _decode(data)
        status = re.search(r"<status>\s*(\d+)\s*</status>", reply)
        if status and status[1] == "014":
            return False
        message = re.search(r"<message>(.*?)</message>", reply, re.S)
        if status:
            raise ServiceError(f"DART document.xml: {status[1]} {message[1].strip() if message else ''}")
        raise common.ApiError("DART document.xml: 알 수 없는 응답")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            broken = archive.testzip()
    except zipfile.BadZipFile:
        broken = rcept_no
    if broken:
        raise common.ApiError(f"DART document.xml: 손상된 압축 파일 {rcept_no}")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)
    return True


def read_business(path) -> str | None:
    """저장한 원문 묶음에서 "사업의 내용"을 뽑는다."""
    with zipfile.ZipFile(path) as archive:
        # 본문은 접수번호.xml이고 나머지는 감사보고서 등 첨부다.
        names = sorted(archive.namelist(), key=lambda n: (n.rsplit("/", 1)[-1] != f"{path.stem}.xml", n))
        for name in names:
            if text := extract_business(_decode(archive.read(name))):
                return text
    return None


def fetch_corp(corp: str) -> list[dict]:
    """한 기업의 사업보고서 목록과 원문. 목록은 원문을 모두 받은 뒤에 저장한다."""
    path = _dir() / f"{corp}.json.gz"
    if path.exists():
        return common.load_json(path)["reports"]
    reports = [{**r, "original": fetch_original(r["rcept_no"])} for r in fetch_list(corp)]
    common.save_json(path, {"reports": reports})
    return reports


def collect(workers: int = 4) -> dict:
    """코스닥 전체를 받는다. 실패한 기업은 건너뛰고, 다시 실행하면 그 기업만 받는다."""
    corps = sorted(set(kosdaq_codes()["corp"]))
    counts = dict(corps=0, without_reports=0, reports=0, corrections=0)
    failed, streak = {}, 0
    pool = ThreadPoolExecutor(workers)
    try:
        jobs = {pool.submit(fetch_corp, corp): corp for corp in corps}
        for done, job in enumerate(as_completed(jobs), 1):
            try:
                found = job.result()
            except ServiceError:
                raise
            except common.ApiError as exc:
                failed[jobs[job]] = str(exc)
                streak += 1
                if streak >= MAX_FAILURES:
                    raise
                continue
            streak = 0
            counts["corps"] += 1
            counts["without_reports"] += not found
            counts["reports"] += len(found)
            counts["corrections"] += sum(r["corrected"] for r in found)
            if done % 50 == 0:
                print("사업보고서 기업", done, "/", len(corps), flush=True)
    finally:
        # 호출 한도에 걸리면 남은 기업을 더 조회하지 않는다.
        pool.shutdown(wait=True, cancel_futures=True)
    print(counts, "실패", failed, flush=True)
    return {**counts, "failed": failed}


# ---------- 계산 ----------

def word_counts(text: str) -> Counter:
    """숫자와 기호를 뺀 단어 빈도. 해마다 바뀌는 금액과 날짜는 글의 변화로 보지 않는다."""
    return Counter(WORD.findall(text))


def text_change(now: Counter, before: Counter) -> float:
    """1 - 코사인 유사도. 같은 글이면 0, 겹치는 단어가 없으면 1이다."""
    norm = math.sqrt(sum(v * v for v in now.values()) * sum(v * v for v in before.values()))
    if not norm:
        return math.nan
    dot = sum(v * before[word] for word, v in now.items() if word in before)
    return min(1.0, max(0.0, 1 - dot / norm))


def annual_results(rows: pd.DataFrame) -> dict:
    """{고유번호: {결산월: (접수일, 매출 증가율, 영업이익 변화÷자산)}}

    재무 원본에는 최신 정정본만 있어, 정정된 실적은 정정본 접수일부터 쓴다.
    """
    df = rows[(rows["report"] == "FY") & (rows["currency"] == "KRW")].copy()
    df["field"] = df["account_nm"].str.strip().map(prep.ACCOUNTS)
    df = df[df["field"].isin(["revenue", "op_income", "assets"])]
    for col in ("thstrm_amount", "frmtrm_amount"):
        text = df[col].astype("string").str.replace(",", "").str.strip()
        df[col] = pd.to_numeric(text, errors="coerce").astype("float64")
    full = {}
    for col in ("thstrm_dt", "frmtrm_dt"):
        dates = df[col].str.findall(r"\d{4}\.\d{2}\.\d{2}")
        first = pd.to_datetime(dates.str[0], format="%Y.%m.%d")
        last = pd.to_datetime(dates.str[-1], format="%Y.%m.%d")
        full[col] = (last - first).dt.days.between(350, 380)
        if col == "thstrm_dt":
            df["period"] = last.dt.strftime("%Y-%m")
    # 12개월이 아닌 사업연도의 손익은 비교하지 않는다.
    df = df[df["field"].eq("assets") | (full["thstrm_dt"] & full["frmtrm_dt"])]
    df = df.sort_values("rcept_no").drop_duplicates(["corp_code", "fs_div", "period", "field"], keep="last")
    has_cfs = (df["fs_div"] == "CFS").groupby([df["corp_code"], df["period"]]).transform("any")
    df = df[(df["fs_div"] == "CFS") | ~has_cfs]

    out = {}
    for (corp, period), part in df.groupby(["corp_code", "period"]):
        now, before = (part.set_index("field")[c].to_dict() for c in ("thstrm_amount", "frmtrm_amount"))
        sales, base, assets = now.get("revenue", math.nan), before.get("revenue", math.nan), now.get("assets", math.nan)
        profit = now.get("op_income", math.nan) - before.get("op_income", math.nan)
        out.setdefault(corp, {})[period] = (
            part["rcept_no"].max()[:8],
            sales / base - 1 if base > 0 else math.nan,
            profit / assets if assets > 0 else math.nan,
        )
    return out


def corp_events(reports: list[dict], annual: dict) -> list[dict]:
    """접수일마다 그날까지 나온 공시만으로 계산한 값.

    정정 전날까지는 원본을 쓰고, 정정본이 접수되면 그때부터 바꾼다.
    """
    # 본문이 없는 정정은 원래 글을 바꾸지 않는다.
    versions = sorted(
        (r for r in reports if r["text"] or not r["corrected"]), key=lambda r: (r["filed"], r["rcept_no"])
    )
    counts, compared, events = {}, {}, []
    for day in sorted({r["filed"] for r in versions} | {filed for filed, *_ in annual.values()}):
        known = {r["period"]: r for r in versions if r["filed"] <= day}
        if not known:
            continue
        period = max(known)
        now, before = known[period], known.get(f"{int(period[:4]) - 1}{period[4:]}")
        change = math.nan
        if before and now["text"] and before["text"]:
            key = now["rcept_no"], before["rcept_no"]
            if key not in compared:
                for r in (now, before):
                    counts.setdefault(r["rcept_no"], word_counts(r["text"]))
                compared[key] = text_change(*(counts[k] for k in key))
            change = compared[key]
        filed, growth, profit = annual.get(period, ("99999999", math.nan, math.nan))
        known_results = filed <= day
        events.append(dict(
            filed=pd.Timestamp(day),
            valid_until=pd.Period(period, "M").end_time.normalize() + pd.Timedelta(days=VALID_DAYS),
            text_change=change,
            revenue_growth=growth if known_results else math.nan,
            op_income_change=profit if known_results else math.nan,
        ))
    return events


def _with_texts(folder, corp: str) -> list[dict]:
    reports = common.load_json(folder / f"{corp}.json.gz")["reports"]
    return [
        {**r, "text": read_business(folder / "zip" / f"{r['rcept_no']}.zip") if r.get("original", True) else None}
        for r in reports
    ]


def _corp_result(folder, item) -> tuple[list[dict], int]:
    corp, annual = item
    reports = _with_texts(folder, corp)
    return corp_events(reports, annual), sum(not r["text"] for r in reports)


def build(workers: int = 6) -> pd.DataFrame:
    """전체 기업을 받은 뒤에만 저장한다. 일부 기업만 든 파일로 백테스트하지 않기 위해서다."""
    codes = kosdaq_codes()
    corps = sorted(set(codes["corp"]))
    missing = [corp for corp in corps if not (_dir() / f"{corp}.json.gz").exists()]
    if missing:
        raise ValueError(f"사업보고서를 아직 받지 않은 기업이 {len(missing)}개 있습니다. collect를 먼저 끝내세요")
    annual = annual_results(prep.read_accounts())
    work = partial(_corp_result, _dir())
    items = [(corp, annual.get(corp, {})) for corp in corps]
    if workers > 1:
        with ProcessPoolExecutor(workers) as pool:
            results = dict(zip(corps, pool.map(work, items, chunksize=10)))
    else:
        results = dict(zip(corps, map(work, items)))
    rows = [{"code": code, **event} for code, corp in zip(codes["code"], codes["corp"]) for event in results[corp][0]]
    table = pd.DataFrame(rows, columns=EVENT_COLUMNS).sort_values(["filed", "code"], ignore_index=True)
    path = output_path()
    tmp = path.with_name(path.name + ".tmp")
    table.to_parquet(tmp, index=False)
    os.replace(tmp, path)
    print("저장", len(table), "행", table[REPORT_FIELDS].notna().mean().round(3).to_dict(),
          "본문이 빈 보고서", sum(empty for _, empty in results.values()))
    return table


# ---------- 읽기 ----------

def attach(frame: pd.DataFrame) -> None:
    """시세 표에 접수일 다음 거래일부터 유효기간까지의 값을 붙인다."""
    events = pd.read_parquet(output_path(), filters=[("filed", "<", frame["date"].max())])
    events["filed"] = events["filed"].astype(frame["date"].dtype)
    left = pd.DataFrame({"date": frame["date"].to_numpy(), "code": frame["code"].astype(object).to_numpy()})
    left["row"] = np.arange(len(left))
    joined = pd.merge_asof(
        left.sort_values("date", kind="stable"), events.sort_values("filed", kind="stable"),
        left_on="date", right_on="filed", by="code", allow_exact_matches=False,
    ).sort_values("row")
    valid = (joined["date"] <= joined["valid_until"]).to_numpy()
    for name in REPORT_FIELDS:
        frame[name] = np.where(valid, joined[name].to_numpy(dtype=float), np.nan)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="사업보고서 글 변화량")
    parser.add_argument("step", choices=["collect", "build"])
    collect() if parser.parse_args().step == "collect" else build()