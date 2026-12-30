"""기준가 조정이 의심스러운 날을 분류하고 수정계수를 정한다 (DESIGN.md 4.2).

KRX 기준가는 거래재개 때 새로 정해진 가격이라, 그대로 쓰면 정지 전후의 실제
손익이 사라질 수 있다. 주식 수와 DART 공시로 확인되는 경우만 고친다.
"""

import re

import numpy as np
import pandas as pd

from data import dart

MISMATCH = 0.05    # 의심 사례로 볼 기준가와 주식 수 비율의 차이
AGREE = 0.02       # 공시 감자 비율과 주식 수 변화가 일치한다고 볼 차이
GAIN_RANGE = (-0.5 - AGREE, 1.0 + AGREE)  # 재개 기준가가 정지 전 가격에서 움직일 수 있는 범위
MATCH_DAYS = np.timedelta64(45, "D")
FIRST_DISCLOSURE = pd.Timestamp("2015-01-01")  # DART 주요사항보고서 API 제공 시작

UNCHANGED = "unchanged"    # 기준가가 전일 종가와 같음. 문제 없음
RESUMED = "resumed"        # 주식 수 변화 없이 거래만 재개
REDUCTION = "reduction"    # 공시로 확인된 감자
DEMERGER = "demerger"      # 인적분할. KRX 기준가 유지
CONSOLIDATION = "consolidation"  # 공시로 확인된 주식병합(액면병합)
UNVERIFIED = "unverified"  # 확인하지 못함

# 공시 제목. 주식분할(액면분할)은 회사분할이 아니다.
DEMERGER_TITLE = re.compile(r"회사분할|분할합병")
CONSOLIDATION_TITLE = re.compile(r"주식병합결정")
REDUCTION_TITLE = re.compile(r"감자결정")
PAR_RATIOS = np.array([2, 2.5, 5, 10, 20, 25, 50])  # 액면가 사이에서 가능한 병합 비율
PAR_AGREE = 0.1        # 병합과 함께 신주가 상장돼 주식 수 비율이 어긋날 수 있는 범위
DEMERGER_RISE = 1.15   # 인적분할은 주식 수가 줄어도 기준가가 크게 오르지 않는다

DEMERGER_DATES = {
    "cmpDvDecsn": ("dvdt", "abcr_nstklstprd"),
    "cmpDvmgDecsn": ("dvmgsc_dvmgdt", "dvmgsc_nstklstprd", "abcr_nstklstprd"),
}
MERGER_DATES = {"cmpMgDecsn": ("mgsc_mgdt", "mgsc_nstklstprd")}


def _day(text):
    digits = "".join(ch for ch in str(text) if ch.isdigit())
    return pd.to_datetime(digits, format="%Y%m%d", errors="coerce") if len(digits) == 8 else pd.NaT


def _number(text) -> float:
    value = pd.to_numeric(str(text).replace(",", ""), errors="coerce")
    return float(value) if pd.notna(value) else np.nan


def _matching(rows, fields, start, end):
    """날짜 필드 중 하나라도 기간 안에 있는 첫 공시."""
    for row in rows:
        days = [_day(row.get(f)) for f in fields]
        if any(pd.notna(d) and start <= d <= end for d in days):
            return row
    return None


def is_suspicious(prev_close, base, prev_shares, shares) -> pd.Series:
    """주식 수가 줄거나 기준가가 올랐는데 둘의 비율이 맞지 않는 날."""
    price_ratio, share_ratio = base / prev_close, prev_shares / shares
    return ((price_ratio / share_ratio - 1).abs() > MISMATCH) & (
        (share_ratio > 1 + MISMATCH) | (price_ratio > 1 + MISMATCH)
    )


def classify(event, disclosures: dict) -> tuple[str, float]:
    """(분류, 정지 전 몇 주가 재개 후 1주가 됐는지). 비율은 감자와 거래재개만 준다."""
    if event.base_price == event.prev_close:
        return UNCHANGED, np.nan

    halted_from = event.last_traded if pd.notna(event.last_traded) else event.date
    period = halted_from - MATCH_DAYS, event.date + MATCH_DAYS

    cut = _matching(disclosures.get("crDecsn", []), ("cr_std", "crsc_nstklstprd"), *period)
    if cut:
        kind = "ostk" if event.is_common else "estk"
        before, after = _number(cut.get(f"bfcr_tisstk_{kind}")), _number(cut.get(f"atcr_tisstk_{kind}"))
        ratio = before / after if after > 0 else np.nan
        seen = (event.prev_shares / event.shares, event.last_traded_shares / event.shares)
        gain = event.base_price / (event.prev_close * ratio) - 1
        agrees = any(abs(ratio / s - 1) < AGREE for s in seen)
        if agrees and GAIN_RANGE[0] <= gain <= GAIN_RANGE[1]:
            return REDUCTION, ratio
        return UNVERIFIED, np.nan

    for endpoint, fields in DEMERGER_DATES.items():
        if _matching(disclosures.get(endpoint, []), fields, *period):
            return DEMERGER, np.nan
    for endpoint, fields in MERGER_DATES.items():
        if _matching(disclosures.get(endpoint, []), fields, *period):
            return UNVERIFIED, np.nan

    price_ratio = event.base_price / event.prev_close
    if (
        event.date >= FIRST_DISCLOSURE
        and event.after_halt
        and abs(event.prev_shares / event.shares - 1) < 0.01
        and 1 < price_ratio <= 1 + GAIN_RANGE[1]
    ):
        return RESUMED, 1.0
    return UNVERIFIED, np.nan


def classify_by_titles(event, titles) -> tuple[str, float]:
    """API 공시로 확인하지 못한 날을 공시 제목, 주식 수, 기준가로 다시 분류한다."""
    names = [title for _, title in titles]
    kept, price_ratio = event.shares / event.prev_shares, event.base_price / event.prev_close
    if not kept < 1 - MISMATCH:
        return UNVERIFIED, np.nan
    if any(map(DEMERGER_TITLE.search, names)) and price_ratio <= DEMERGER_RISE:
        return DEMERGER, np.nan
    if any(map(CONSOLIDATION_TITLE.search, names)) and not any(map(REDUCTION_TITLE.search, names)):
        ratio = float(PAR_RATIOS[np.abs(PAR_RATIOS * kept - 1).argmin()])
        if abs(ratio * kept - 1) <= PAR_AGREE and GAIN_RANGE[0] <= price_ratio / ratio - 1 <= GAIN_RANGE[1]:
            return CONSOLIDATION, ratio
    return UNVERIFIED, np.nan


def title_lookup(events, path=None) -> dict:
    """(종목코드, 날짜) → 그 전날까지의 공시 제목."""
    codes = dart.corp_codes()
    corps = {(s, day): (corp_of_stock(s, codes), day.date()) for s, day in events}
    found = dart.fetch_titles({key for key in corps.values() if key[0]}, path=path)
    return {event: found.get(key, []) for event, key in corps.items()}


def corp_of_stock(isu_cd: str, codes: dict):
    """우선주는 DART에 없어 보통주(끝자리 0)의 기업을 찾는다."""
    return codes.get(isu_cd) or codes.get(isu_cd[:5] + "0")


def dart_lookup(stocks) -> dict:
    """종목코드 → 공시 묶음. 저장된 것은 다시 조회하지 않는다."""
    codes = dart.corp_codes()
    corps = {s: corp_of_stock(s, codes) for s in set(stocks)}
    found = dart.fetch_disclosures({c for c in corps.values() if c})
    return {s: found.get(c, {}) for s, c in corps.items()}
