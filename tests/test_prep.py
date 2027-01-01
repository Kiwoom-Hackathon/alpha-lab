import numpy as np
import pandas as pd
import pytest

from data import prep


def price_rows(code, rows, market="KOSPI", sector="", name="가상"):
    """rows: (날짜, 시가, 종가, 전일 대비, 거래량, 주식 수)"""
    return pd.DataFrame([
        {
            "date": pd.Timestamp(d), "isu_cd": code, "name": name, "market": market,
            "sector_type": sector, "raw_open": float(o), "raw_high": float(max(o, c) if o else 0),
            "raw_low": float(min(o, c) if o else 0), "raw_close": float(c), "change": float(chg),
            "raw_volume": float(v), "value": float(c * v), "mcap": float(c * s), "shares": float(s),
        }
        for d, o, c, chg, v, s in rows
    ])


SPLIT = [  # 10:1 액면분할
    ("2018-01-02", 1000, 1000, 0, 10, 100),
    ("2018-01-03", 1000, 1100, 100, 10, 100),
    ("2018-01-04", 0, 1100, 0, 0, 100),
    ("2018-01-05", 110, 121, 11, 100, 1000),
    ("2018-01-08", 121, 121, 0, 100, 1000),
]


def test_split_has_no_fake_return():
    df = prep.adjust_prices(price_rows("A", SPLIT))
    assert df["close"].tolist() == pytest.approx([1000, 1100, 1100, 1210, 1210])
    assert df["ret"].tolist()[1:] == pytest.approx([0.1, 0, 0.1, 0])
    assert np.isnan(df["ret"].iloc[0])
    assert df["ret"].tolist()[1:] == pytest.approx(df["close"].pct_change().tolist()[1:])
    assert df["volume"].iloc[3] == pytest.approx(10)
    assert not df["adj_unverified"].any()


def test_truncating_future_keeps_past_values():
    full = prep.adjust_prices(price_rows("A", SPLIT))
    cut = prep.adjust_prices(price_rows("A", SPLIT[:3]))
    pd.testing.assert_frame_equal(full.iloc[:3], cut)


def test_no_trade_day_has_missing_prices():
    row = prep.adjust_prices(price_rows("A", SPLIT)).iloc[2]
    assert np.isnan(row["open"]) and np.isnan(row["high"]) and np.isnan(row["raw_low"])
    assert row["close"] == 1100 and row["volume"] == 0
    assert not row["traded"] and not row["open_tradable"]


def reduction_filing(before, after, listed="2018년 01월 05일"):
    return lambda stocks: {s: {"crDecsn": [{
        "cr_std": "-", "crsc_nstklstprd": listed,
        "bfcr_tisstk_ostk": f"{before:,}", "atcr_tisstk_ostk": f"{after:,}",
    }]} for s in stocks}


HALT = [("2018-01-02", 100, 100, 0, 1, 1000), ("2018-01-03", 0, 100, 0, 0, 1000)]


def test_confirmed_reduction_keeps_real_gain():
    # 10:1 감자, 이론가 1,000원인데 기준가 1,200원, 종가 1,320원
    rows = HALT + [("2018-01-05", 1200, 1320, 120, 1, 100)]
    df = prep.adjust_prices(price_rows("A0", rows), reduction_filing(1000, 100))
    assert df["adj_case"].iloc[2] == "reduction" and df["code"].nunique() == 1
    assert df["ret"].iloc[2] == pytest.approx(0.32)
    assert df["close"].iloc[2] == pytest.approx(132)
    assert df["base_price"].iloc[2] == 1200


@pytest.mark.parametrize("lookup", [
    lambda stocks: {},                                       # 공시 없음
    reduction_filing(1000, 200),                             # 공시 비율이 주식 수와 다름
    reduction_filing(1000, 100, listed="2019년 01월 05일"),  # 다른 시기의 공시
])
def test_unconfirmed_reduction_splits_code(lookup):
    rows = HALT + [("2018-01-05", 1200, 1200, 0, 1, 100), ("2018-01-08", 1200, 1320, 120, 1, 100)]
    df = prep.adjust_prices(price_rows("A0", rows), lookup)
    assert df["code"].tolist() == ["A0", "A0", "A0_2", "A0_2"]
    assert df["adj_unverified"].tolist() == [False, False, True, False]
    assert np.isnan(df["ret"].iloc[2]) and df["ret"].iloc[3] == pytest.approx(0.1)


def test_reduction_with_impossible_gain_is_unverified():
    rows = HALT + [("2018-01-05", 5000, 5000, 0, 1, 100)]
    df = prep.adjust_prices(price_rows("A0", rows), reduction_filing(1000, 100))
    assert df["adj_case"].iloc[2] == "unverified"


def test_resumed_trading_keeps_real_gain():
    # 주식 수 변화 없이 기준가 100원 → 200원으로 재개
    rows = HALT + [("2018-01-05", 200, 220, 20, 1, 1000)]
    df = prep.adjust_prices(price_rows("A0", rows))
    assert df["adj_case"].iloc[2] == "resumed"
    assert df["ret"].iloc[2] == pytest.approx(1.2)
    assert df["close"].iloc[2] == pytest.approx(220)


def test_share_cancellation_with_same_base_is_normal():
    rows = [("2018-01-02", 100, 100, 0, 1, 1000), ("2018-01-03", 100, 110, 10, 1, 900)]
    df = prep.adjust_prices(price_rows("A0", rows))
    assert df["adj_case"].iloc[1] == "unchanged" and not df["adj_unverified"].any()
    assert df["ret"].iloc[1] == pytest.approx(0.1)


def test_demerger_uses_krx_base():
    lookup = lambda stocks: {s: {"cmpDvDecsn": [{"dvdt": "2018년 01월 04일"}]} for s in stocks}
    rows = HALT + [("2018-01-05", 80, 88, 8, 1, 500)]
    df = prep.adjust_prices(price_rows("A0", rows), lookup)
    assert df["adj_case"].iloc[2] == "demerger" and df["code"].nunique() == 1
    assert df["ret"].iloc[2] == pytest.approx(0.1)


def title_filing(*names):
    return lambda events: {event: [["20171201", name] for name in names] for event in events}


SPINOFF = "주요사항보고서(회사분할결정)"


def test_demerger_confirmed_by_title_keeps_code():
    rows = HALT + [("2018-01-05", 90, 99, 9, 1, 600)]
    df = prep.adjust_prices(price_rows("A0", rows), titles=title_filing(SPINOFF))
    assert df["adj_case"].iloc[2] == "demerger" and df["code"].nunique() == 1
    assert df["ret"].iloc[2] == pytest.approx(0.1)


@pytest.mark.parametrize("rows,names", [
    ((90, 600), ["주식분할결정"]),               # 액면분할은 회사분할이 아니다
    ((90, 600), []),
    ((400, 300), [SPINOFF]),                     # 기준가가 크게 오르면 감자나 병합이다
    ((120, 1000), [SPINOFF]),                    # 주식 수가 그대로다 (물적분할)
])
def test_title_alone_does_not_confirm_demerger(rows, names):
    base, shares = rows
    prices = [("2018-01-02", 100, 100, 0, 1, 1000), ("2018-01-03", base, base, 0, 1, shares)]
    df = prep.adjust_prices(price_rows("A0", prices), titles=title_filing(*names))
    assert df["adj_case"].iloc[1] == "unverified" and df["code"].nunique() == 2


@pytest.mark.parametrize("shares,names,case", [
    (200, ["주식병합결정"], "consolidation"),
    (214, ["주식병합결정"], "consolidation"),                       # 병합과 함께 신주 상장
    (200, ["주식병합결정", "주요사항보고서(감자결정)"], "unverified"),
    (300, ["주식병합결정"], "unverified"),                          # 가능한 액면 비율이 아니다
])
def test_consolidation_uses_par_ratio(shares, names, case):
    # 5:1 병합, 이론가 500원인데 기준가 400원, 종가 440원
    rows = HALT + [("2018-01-05", 400, 440, 40, 1, shares)]
    df = prep.adjust_prices(price_rows("A0", rows), titles=title_filing(*names))
    assert df["adj_case"].iloc[2] == case
    if case == "consolidation":
        assert df["code"].nunique() == 1 and df["ret"].iloc[2] == pytest.approx(440 / 500 - 1)


def test_relisted_stock_becomes_new_code():
    other = price_rows("B", [(d, 10, 10, 0, 1, 1) for d in ("2018-01-02", "2018-01-03", "2018-01-04")])
    gap = price_rows("A", [("2018-01-02", 10, 10, 0, 1, 1), ("2018-01-04", 50, 50, 0, 1, 1)])
    df = prep.adjust_prices(pd.concat([other, gap]))
    assert df.loc[df["isu_cd"] == "A", "code"].tolist() == ["A", "A_2"]
    assert df.loc[df["code"] == "A_2", "ret"].isna().all()


def test_managed_is_unknown_for_kospi():
    day = [("2018-01-02", 10, 10, 0, 1, 1)]
    df = prep.adjust_prices(pd.concat([
        price_rows("A", day),
        price_rows("B", day, "KOSDAQ", "관리종목(소속부없음)"),
        price_rows("C", day, "KOSDAQ", "SPAC(소속부없음)"),
    ]))
    assert pd.isna(df["is_managed"].iloc[0])
    assert df["is_managed"].tolist()[1:] == [True, False]
    assert df["is_spac"].tolist() == [False, False, True]


def account(report, filed, period, name, now, ytd=None, prior=None, fs="CFS", currency="KRW"):
    return {
        "corp_code": "X", "report": report, "rcept_no": filed + "000001", "fs_div": fs,
        "account_nm": name, "thstrm_dt": period, "thstrm_amount": f"{now:,}",
        "thstrm_add_amount": None if ytd is None else f"{ytd:,}",
        "frmtrm_add_amount": None if prior is None else f"{prior:,}", "currency": currency,
    }


FY17, Q1 = "2017.01.01 ~ 2017.12.31", "2018.01.01 ~ 2018.03.31"


def daily(rows, days):
    balance, flows = prep.build_fundamentals(pd.DataFrame(rows))
    prices = pd.DataFrame({"date": pd.to_datetime(days), "isu_cd": "A"})
    return prep.attach_fundamentals(prices, balance, flows, {"A": "X"})


def test_ttm_and_next_day_availability():
    df = daily([
        account("FY", "20180330", FY17, "매출액", 1000),
        account("Q1", "20180515", Q1, "매출액", 300, 300, 200),
    ], ["2018-03-30", "2018-04-02", "2018-05-15", "2018-05-16"])
    assert np.isnan(df["revenue"].iloc[0])
    assert df["revenue"].tolist()[1:] == [1000, 1000, 1100]


def test_ttm_waits_for_late_annual_correction():
    df = daily([
        account("FY", "20180629", FY17, "매출액", 1000),
        account("Q1", "20180515", Q1, "매출액", 300, 300, 200),
        account("Q1", "20180515", "2018.03.31 현재", "자산총계", 50),
        account("FY", "20180629", "2017.12.31 현재", "자산총계", 40),
    ], ["2018-05-16", "2018-06-29", "2018-07-02"])
    assert df["revenue"].isna().tolist() == [True, True, False]
    assert df["revenue"].iloc[2] == 1100
    # 늦게 접수된 옛 결산기가 최신 값을 덮지 않는다.
    assert df["assets"].tolist() == [50, 50, 50]


def test_uncomputable_quarter_keeps_previous_ttm():
    df = daily([
        account("FY", "20180330", FY17, "매출액", 1000),
        account("Q1", "20180515", Q1, "매출액", 300, 300, None),
    ], ["2018-05-16", "2018-09-27", "2018-09-28"])
    assert df["revenue"].tolist()[:2] == [1000, 1000]
    assert np.isnan(df["revenue"].iloc[2])


def test_consolidated_first_and_not_mixed():
    df = daily([
        account("FY", "20180330", FY17, "매출액", 700, fs="OFS"),
        account("Q1", "20180515", Q1, "매출액", 300, 300, 200, fs="CFS"),
        account("Q1", "20180515", Q1, "매출액", 100, 100, 50, fs="OFS"),
    ], ["2018-04-02", "2018-05-16"])
    # 연결 1분기는 직전 연도 연결이 없어 합산할 수 없으므로 이전 값을 유지한다.
    assert df["revenue"].tolist() == [700, 700]


def test_expires_after_270_days_and_skips_foreign_currency():
    row = account("FY", "20180330", "2017.12.31 현재", "자산총계", 40)
    df = daily([row], ["2018-09-27", "2018-09-28"])
    assert df["assets"].iloc[0] == 40 and np.isnan(df["assets"].iloc[1])
    foreign = [row, account("FY", "20190329", "2018.12.31 현재", "자산총계", 9, currency="USD")]
    assert daily(foreign, ["2019-04-01"])["assets"].isna().all()


def test_unit_errors_drop_the_whole_report():
    def balance(filed, assets, fs="CFS"):
        return [account("Q1", filed, "2018.03.31 현재", name, amount, fs=fs)
                for name, amount in (("자산총계", assets), ("자본총계", assets // 2))]

    rows = pd.DataFrame(sum([
        balance("20180330", 40), balance("20180515", 40_000_000), balance("20180814", 41),
        balance("20181114", 41_000), balance("20190329", 0), balance("20190515", 2_000),
        balance("20180515", 30, fs="OFS"),
    ], []))
    kept = prep.drop_unit_errors(rows)
    # 오류 다음의 정상 보고서와 약 50배 늘어난 정상 보고서는 남는다. 별도 재무제표는 따로 판단한다.
    assert kept[kept.fs_div == "CFS"].rcept_no.str[:8].unique().tolist() == ["20180330", "20180814", "20190515"]
    assert len(kept) == 8
    # 첫 보고서부터 틀려도 다음 정상 보고서를 버리지 않는다.
    first = pd.DataFrame(balance("20180515", 20_000 * 10**12) + balance("20180814", 20 * 10**9))
    assert prep.drop_unit_errors(first).rcept_no.str[:8].unique().tolist() == ["20180814"]
    # 나중 공시는 앞선 판단을 바꾸지 않는다.
    early = rows[rows.rcept_no < "20180600"]
    assert prep.drop_unit_errors(early).rcept_no.tolist() == kept[kept.rcept_no < "20180600"].rcept_no.tolist()


def test_load_rejects_dates_after_cutoff():
    with pytest.raises(ValueError):
        prep.load("2024-01-01", "2025-01-02")


def test_account_file_and_filing_cutoff(tmp_path, monkeypatch):
    monkeypatch.setattr(prep.common, "RAW_DIR", tmp_path)
    root = tmp_path / "dart/accounts"
    rows = [account("FY", d, "2024.12.31 현재", "자산총계", 40) for d in ("20241231", "20250101")]
    prep.common.save_json(root / "2024_11011.json.gz", {"rows": rows})
    (root / "2025_11011.json.gz").write_bytes(b"must not read")
    assert prep.read_accounts().rcept_no.tolist() == ["20241231000001"]


def test_security_type_as_of():
    prices = pd.DataFrame({"date": pd.to_datetime(["2024-03-01", "2024-01-01", "2024-02-10"]),
                           "isu_cd": "A"}, index=[3, 7, 8])
    info = pd.DataFrame({"date": pd.to_datetime(["2024-02-01", "2024-03-01"]),
                         "ISU_SRT_CD": "A", "SECUGRP_NM": ["old", "new"],
                         "KIND_STKCERT_TP_NM": ["a", "b"]})
    result = prep.add_security_type(prices, info)
    assert result.index.tolist() == [3, 7, 8]
    assert result.sec_type.fillna("-").tolist() == ["new", "-", "old"]
    assert result.stock_kind.fillna("-").tolist() == ["b", "-", "a"]
