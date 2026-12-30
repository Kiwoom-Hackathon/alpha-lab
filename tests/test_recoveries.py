import pandas as pd
import pytest

from data import recoveries

DAYS = pd.bdate_range("2015-01-05", periods=40)
MERGER = "주요사항보고서(회사합병결정)"


def frames(last=20, liquidating=(), **extra):
    def one(code, days):
        return pd.DataFrame({"date": days, "code": code, "isu_cd": code[:6], "stock_kind": "보통주",
                             "is_spac": False, "adj_unverified": False})
    market = pd.concat([one("000001", DAYS[:last]).assign(**extra), one("999999", DAYS)], ignore_index=True)
    status = market[["date", "code"]].assign(liquidating=False)
    status["liquidating"] = status["liquidating"].astype("boolean")
    status.loc[(status["code"] == "000001") & status["date"].isin(DAYS[list(liquidating)]), "liquidating"] = True
    return market, status


def titles(*names):
    return lambda events: {event: [["20141201", name] for name in names] for event in events}


@pytest.mark.parametrize("name", [MERGER, "주식교환ㆍ이전결정", "주요사항보고서(주식교환ㆍ이전결정)"])
def test_absorbed_stock_returns_last_close_on_first_missing_day(name):
    out = recoveries.build(*frames(), titles(name))
    assert out.to_dict("records") == [{"date": DAYS[20], "code": "000001", "recovery_return": 0.0}]


@pytest.mark.parametrize("case,name", [
    ({"liquidating": (15,)}, MERGER),       # 정리매매를 거친 폐지
    ({}, "주요사항보고서(감자결정)"),
    ({"last": 40}, MERGER),                 # 아직 상장 중
    ({"stock_kind": "구형우선주"}, MERGER),
    ({"is_spac": True}, MERGER),
])
def test_other_exits_are_left_as_total_loss(case, name):
    assert recoveries.build(*frames(**case), titles(name)).empty


def test_unknown_status_and_unverified_split_are_left_as_total_loss():
    market, status = frames()
    unknown = status.assign(liquidating=status["liquidating"].mask(status["date"] == DAYS[19]))
    assert recoveries.build(market, unknown, titles(MERGER)).empty

    after = market[market["code"] == "999999"].iloc[20:].assign(code="000001_2", isu_cd="000001")
    after["adj_unverified"] = after["date"] == DAYS[20]
    joined = pd.concat([market, after], ignore_index=True)
    assert recoveries.build(joined, joined[["date", "code"]].assign(liquidating=False), titles(MERGER)).empty


def test_later_data_does_not_change_earlier_recovery():
    market, status = frames()
    full = recoveries.build(market, status, titles(MERGER))
    cut = market["date"] <= DAYS[25]
    assert recoveries.build(market[cut], status[cut], titles(MERGER)).equals(full)
