"""합병·주식교환으로 사라진 종목의 회수액을 만든다.

정리매매 없이 시세가 끝났고, 사라지기 전날까지 나온 합병이나 주식교환·이전 결정이 철회되지 않은
보통주는 마지막 종가를 회수한 것으로 본다. 그 밖의 종목은 넣지 않아 엔진이 전액 손실로 처리한다.
전처리와 거래 상태 이력(status.parquet)을 먼저 만든다.

사용: python -m data.recoveries
"""

import re

import numpy as np
import pandas as pd

from data import common, corp_actions, prep

FIRST_DAY = pd.Timestamp("2015-01-01")  # 평가 구간의 시작
LAST_ROWS = 15  # 시세가 끝나기 전 정리매매를 찾는 행 수
# 실제 결정이나 완료만 근거로 인정한다. 승인·안내처럼 낱말만 든 공시는 제외한다.
ABSORBED = {
    "합병": re.compile(r"합병결정|합병종료"),
    "교환": re.compile(r"(?:주식교환|주식이전|교환ㆍ이전)결정|종료보고서\(주식.*(?:교환|이전)"),
}
RELATED = {"합병": re.compile(r"합병"), "교환": re.compile(r"주식교환|주식이전|교환ㆍ이전")}
WITHDRAWN = re.compile(r"철회|취소|해제|해지|부결|무산|중단")
# 소송과 매매거래정지·해제는 결정도 철회도 아니므로 앞선 상태를 바꾸지 않는다.
NEUTRAL = re.compile(r"소송|무효|정지")
COLUMNS = ["date", "code", "is_spac", "stock_kind", "isu_cd", "adj_unverified"]


def title_path():
    """전처리 뒤에 받는 공시라 전처리 버전에 들어가는 data/raw/dart 밖에 저장한다."""
    return common.RAW_DIR / "status" / "recovery_titles.json.gz"


def is_absorbed(filings) -> bool:
    """[접수일, 제목] 목록에서 철회되지 않은 합병이나 주식교환·이전이 남아 있는가.

    둘을 따로 본다. 같은 날의 순서는 알 수 없어 철회를 나중으로 보고,
    철회 뒤에 나온 정정·첨부 공시는 새 결정으로 보지 않는다.
    """
    def withdrawn(title):
        return bool(WITHDRAWN.search(title))

    ordered = sorted((filing for filing in filings if not NEUTRAL.search(filing[1])),
                     key=lambda filing: (filing[0], withdrawn(filing[1])))
    for kind, evidence in ABSORBED.items():
        valid = cancelled = False
        for _, title in ordered:
            if withdrawn(title):
                if RELATED[kind].search(title):
                    valid, cancelled = False, True
            elif evidence.search(title) and not (cancelled and title.startswith("[")):
                valid, cancelled = True, False
        if valid:
            return True
    return False


def build(market: pd.DataFrame, status: pd.DataFrame, titles) -> pd.DataFrame:
    """date는 시세가 사라진 첫 거래일이다. titles는 (종목코드, 날짜)별 공시 제목을 돌려준다."""
    df = market.merge(status[["date", "code", "liquidating"]], on=["date", "code"], how="left")
    df = df.sort_values(["code", "date"], ignore_index=True)
    days = pd.DatetimeIndex(np.sort(df["date"].unique()))
    last = df.groupby("code").tail(1).set_index("code")
    # 미확인을 정상으로 보지 않는다.
    risky = df.groupby("code").tail(LAST_ROWS).assign(
        liquidating=lambda x: x["liquidating"].astype("boolean").fillna(True)
    ).groupby("code")["liquidating"].any()

    gone = last[(last["date"] < days[-1]) & last["stock_kind"].eq("보통주")
                & ~last["is_spac"].fillna(True).astype(bool) & ~risky.reindex(last.index)].copy()
    gone["date"] = days[days.searchsorted(gone["date"], side="right")]
    # 같은 날 다른 코드로 이어진 종목은 사라진 것이 아니라 확인하지 못한 조정이다.
    split = set(map(tuple, df.loc[df["adj_unverified"].astype(bool), ["isu_cd", "date"]].to_numpy()))
    keys = map(tuple, gone[["isu_cd", "date"]].to_numpy())
    gone = gone[np.array([key not in split for key in keys], dtype=bool)]
    gone = gone[gone["date"] >= FIRST_DAY]

    found = titles(list(zip(gone["isu_cd"], gone["date"])))
    absorbed = np.array([is_absorbed(found.get(key, []))
                         for key in zip(gone["isu_cd"], gone["date"])], dtype=bool)
    out = gone[absorbed].reset_index()[["date", "code"]].assign(recovery_return=0.0)
    return out.sort_values(["date", "code"], ignore_index=True)


def main():
    market = prep.load("2014-01-01", common.LAST_ALLOWED, COLUMNS[2:])
    status = pd.read_parquet(prep.OUT_DIR / "status.parquet")
    out = build(market, status, lambda events: corp_actions.title_lookup(events, title_path()))
    path = prep.OUT_DIR / "recoveries.parquet"
    tmp = path.with_name(path.name + ".tmp")
    out.to_parquet(tmp, index=False)
    tmp.replace(path)
    print(f"{len(out)}개 종목의 회수액 저장")
    return path


if __name__ == "__main__":
    main()
