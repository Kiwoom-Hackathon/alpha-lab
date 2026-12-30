import pandas as pd
import pytest

from data import common, dart, prep, recoveries
from registry.research import research_version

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


EXCHANGE = "주요사항보고서(주식교환ㆍ이전결정)"


@pytest.mark.parametrize("filings,absorbed", [
    ([("0115", MERGER), ("0120", "회사합병결정 철회")], False),
    ([("0115", EXCHANGE), ("0120", "기타주요경영사항(주식교환결정 철회)")], False),
    ([("0115", MERGER), ("0120", "기타주요경영사항(합병계약해제)"), ("0125", MERGER)], True),
    ([("0115", EXCHANGE), ("0120", "주식교환결정 철회"), ("0125", EXCHANGE)], True),
    # 같은 날의 순서는 알 수 없고, 정정 공시는 새 결정이 아니다.
    ([("0115", MERGER), ("0120", "합병계약해제"), ("0120", MERGER)], False),
    ([("0115", MERGER), ("0120", "회사합병결정 철회"), ("0125", "[기재정정]" + MERGER)], False),
    # 서로 다른 거래의 철회는 남은 결정을 지우지 않는다.
    ([("0115", MERGER), ("0118", EXCHANGE), ("0120", "주식교환결정 철회")], True),
    # 소송과 매매거래정지 해제는 철회가 아니다.
    ([("0115", MERGER), ("0120", "소송등의제기ㆍ신청(자율공시:합병ㆍ분할등관련무효ㆍ취소)")], True),
    ([("0115", MERGER), ("0120", "주권매매거래정지해제(합병)")], True),
    ([("0115", EXCHANGE), ("0120", "주권매매거래정지해제(주식교환)")], True),
    # 철회 뒤의 거래정지 해제, 소송, 안내는 새 결정이 아니다.
    *[([("0115", EXCHANGE), ("0120", "주식교환결정 철회"), ("0122", title)], False) for title in (
        "주권매매거래정지해제(주식교환)", "소송등의제기ㆍ신청(주식교환무효)",
        "소송등의판결ㆍ결정(주식교환결정무효)", "투자판단관련주요경영사항(주식교환 승인)")],
    ([("0115", EXCHANGE), ("0120", "주식교환결정 철회"), ("0122", "주권매매거래정지해제(주식교환)"),
      ("0125", EXCHANGE)], True),
    ([("0115", "합병등종료보고서(주식의포괄적교환ㆍ이전)")], True),
])
def test_only_decisions_still_in_force_count(filings, absorbed):
    rows = [["2015" + day, title] for day, title in filings]
    out = recoveries.build(*frames(), lambda events: {event: rows for event in events})
    assert out.empty != absorbed


def test_new_titles_change_research_version_but_not_prep_version(tmp_path, monkeypatch):
    raw, processed = tmp_path / "raw", tmp_path / "processed"
    monkeypatch.setattr(common, "RAW_DIR", raw)
    monkeypatch.setattr(prep, "OUT_DIR", processed)
    monkeypatch.setattr(dart, "corp_codes", lambda: {"000001": "001"})
    common.save_json(raw / "dart" / "titles.json.gz", {})
    calls = []

    class Reply:
        def json(self):
            return {"status": "000", "total_page": 1, "list": [{"rcept_dt": "20150115", "report_nm": MERGER}]}

    monkeypatch.setattr(dart, "call", lambda endpoint, **params: calls.append(params) or Reply())
    market, status = frames()
    processed.mkdir()
    status.to_parquet(processed / "status.parquet", index=False)
    monkeypatch.setattr(prep, "load", lambda *args: market)
    before, research_before = prep.data_version(), research_version()

    assert len(pd.read_parquet(recoveries.main())) == 1
    assert len(calls) == 1 and recoveries.title_path().exists()
    assert prep.data_version() == before
    assert research_version() != research_before
    recoveries.main()
    assert len(calls) == 1
