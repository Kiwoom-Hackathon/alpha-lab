"""합병·주식교환으로 사라진 종목의 회수액을 만든다.

정리매매 없이 시세가 끝났고, 사라지기 전날까지 합병이나 주식교환·이전 공시가 나온 보통주는
마지막 종가를 회수한 것으로 본다. 그 밖의 종목은 넣지 않아 엔진이 전액 손실로 처리한다.
전처리와 거래 상태 이력(status.parquet)을 먼저 만든다.

사용: python -m data.recoveries
"""

import re

import numpy as np
import pandas as pd

from data import common, corp_actions, prep

FIRST_DAY = pd.Timestamp("2015-01-01")  # 평가 구간의 시작
LAST_ROWS = 15  # 시세가 끝나기 전 정리매매를 찾는 행 수
ABSORBED = re.compile(r"합병결정|합병종료|주식교환|주식이전|교환ㆍ이전")
COLUMNS = ["date", "code", "is_spac", "stock_kind", "isu_cd", "adj_unverified"]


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
    absorbed = np.array([any(ABSORBED.search(title) for _, title in found.get(key, []))
                         for key in zip(gone["isu_cd"], gone["date"])], dtype=bool)
    out = gone[absorbed].reset_index()[["date", "code"]].assign(recovery_return=0.0)
    return out.sort_values(["date", "code"], ignore_index=True)


def main():
    market = prep.load("2014-01-01", common.LAST_ALLOWED, COLUMNS[2:])
    status = pd.read_parquet(prep.OUT_DIR / "status.parquet")
    out = build(market, status, corp_actions.title_lookup)
    path = prep.OUT_DIR / "recoveries.parquet"
    tmp = path.with_name(path.name + ".tmp")
    out.to_parquet(tmp, index=False)
    tmp.replace(path)
    print(f"{len(out)}개 종목의 회수액 저장")
    return path


if __name__ == "__main__":
    main()
