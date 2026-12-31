from dataclasses import replace
import pandas as pd
import pytest
from backtest.engine import (
    run_backtest,
    select_targets,
    eligible_mask,
    trade,
    price_limit,
    limit_prices,
)
from backtest.metrics import summarize, aggregate
from tests.sample import sample_market
from contracts import parse_spec, BacktestConfig
from expr import evaluate_expression


def test_cost_and_buffer():
    assert trade(10000, 10, "buy", "mock")[0] == pytest.approx(-100400.175)
    assert trade(10000, 10, "sell", "mock")[0] == pytest.approx(99400.275)
    assert price_limit("2015-06-12") == 0.15 and price_limit("2015-06-15") == 0.3
    assert select_targets(list(range(1, 40)), {30, 31}, {1, 30}, 20, 1.5) == [
        30,
        *range(2, 21),
    ]
    assert summarize(pd.Series([0, 0.2, -0.25, 110 / 90 - 1]))["mdd"] == pytest.approx(
        -0.25
    )


@pytest.mark.parametrize("base,day,market,expected", [
    (10000, "2015-06-12", "KOSPI", (8500, 11500)),
    (10000, "2015-06-15", "KOSPI", (7000, 13000)),
    (9990, "2020-01-02", "KOSPI", (7000, 12950)),     # 상한가가 기준가의 +29.6%
    (9990, "2023-01-25", "KOSPI", (7000, 12980)),     # 새 호가 단위
    (99900, "2020-01-02", "KOSPI", (70000, 129500)),
    (99900, "2020-01-02", "KOSDAQ", (70000, 129800)),
])
def test_limit_prices_follow_tick_size(base, day, market, expected):
    assert limit_prices(base, day, market) == expected


@pytest.mark.parametrize("side", ["buy", "sell"])
def test_open_at_rounded_limit_is_not_filled(strategy_payload, side):
    m = sample_market("IS")
    m = m[m.date < "2015-04-01"].copy()
    cfg = BacktestConfig("IS", 100000000, 1.5, (0,), "mock", "hold", 42)
    spec = parse_spec(strategy_payload)
    mask = eligible_mask(m, "all")
    scores = evaluate_expression(spec.expression, m, mask)
    first = run_backtest(spec, m, scores, mask, cfg).orders
    order = first[(first.side == side) & (first.filled_qty > 0)].iloc[0]
    row = (m.code == order.code) & (m.date == order.trade_date)
    limit = limit_prices(9990, order.trade_date, m.loc[row, "market"].iloc[0])
    m.loc[row, "base_price"] = 9990.0
    for price, reason in ((limit[side == "buy"], "가격제한폭"), (9990, "")):
        m.loc[row, "raw_open"] = float(price)
        orders = run_backtest(spec, m, scores, mask, cfg).orders
        found = orders[(orders.code == order.code) & (orders.trade_date == order.trade_date)].iloc[0]
        assert found.reason == reason and bool(found.filled_qty) == (not reason)


@pytest.mark.parametrize("kind,allowed", [
    ("주권", True), ("외국주권", True), ("주식예탁증권", True),
    ("부동산투자회사", False), ("사회간접자본투융자회사", False), ("선박투자회사", False),
    ("투자회사", False), ("ETF", False), (None, False),
])
def test_only_company_stocks_are_eligible(kind, allowed):
    m = sample_market("IS")
    m = m[m.date < "2015-01-08"].copy()
    code = m.code[eligible_mask(m, "all")].iloc[0]
    m["sec_type"] = m.sec_type.astype(object).mask(m.code == code, kind)
    mask = eligible_mask(m, "all")
    assert mask[m.code == code].any() == allowed and mask[m.code != code].any()


def test_size_rank_counts_only_company_common_stocks():
    codes = [f"S{i:03}" for i in range(206)]
    m = pd.MultiIndex.from_product(
        [pd.bdate_range("2015-01-05", periods=60), codes], names=["date", "code"]
    ).to_frame(index=False)
    size = m.code.str[1:].astype(int)
    m = m.assign(
        mcap=1e12 - size * 1e9, value=2e9, market="KOSPI", stock_kind="보통주",
        sec_type="주권", is_spac=False, is_managed=False, halted=False, traded=True,
    )
    # 시가총액 1~4위: 리츠, 우선주, 스팩은 순위에서 빠지고 관리종목은 순위에 남는다.
    m.loc[size == 0, "sec_type"] = "부동산투자회사"
    m.loc[size == 1, "stock_kind"] = "구형우선주"
    m.loc[size == 2, "is_spac"] = True
    m.loc[size == 3, "is_managed"] = True
    last = m.date == m.date.max()
    large, small = (set(m.code[eligible_mask(m, name) & last]) for name in ("large", "mid_small"))
    assert large == set(codes[4:203])
    assert small == set(codes[203:])
    assert large | small == set(m.code[eligible_mask(m, "all") & last])


def test_engine(strategy_payload):
    m = sample_market("IS")
    spec = parse_spec(strategy_payload)
    mask = eligible_mask(m, "all")
    scores = evaluate_expression(spec.expression, m, mask)
    cfg = BacktestConfig("IS", 100000000, 1.5, (0,), "mock", "hold", 42)
    out = run_backtest(spec, m, scores, mask, cfg)
    assert (out.orders.trade_date > out.orders.signal_date).all()
    assert out.orders.filled_qty.sum() > 0 and out.daily.cash.min() >= 0
    assert out.daily.date.min().year == 2015 and out.daily.date.max().year == 2021
    assert aggregate([out, out]).iloc[-1] == pytest.approx(
        out.daily.excess_ret.iloc[-1]
    )
    assert out.daily.nav.iloc[-1] == pytest.approx(
        (1 + out.daily.net_ret).prod() * cfg.initial_cash
    )
    assert (
        run_backtest(
            spec, m, scores, mask, replace(cfg, cost_version="stress")
        ).daily.nav.iloc[-1]
        < out.daily.nav.iloc[-1]
    )


def test_split_and_market_filters(strategy_payload):
    m = sample_market("IS")
    m = m[m.date < "2015-01-08"].copy()
    cfg = BacktestConfig("IS", 100000000, 1.5, (0,), "mock", "hold", 42)
    spec = parse_spec(strategy_payload)
    mask = eligible_mask(m, "all")
    scores = evaluate_expression("close", m, mask)
    original = run_backtest(spec, m, scores, mask, cfg)
    code = original.positions.code.iloc[0]
    affected = (m.code == code) & (m.date >= "2015-01-05")
    m.loc[affected, ["base_price", "raw_close", "raw_open"]] /= 2
    m.loc[affected, "adj_factor"] = 2.0
    split = run_backtest(spec, m, scores, mask, cfg)
    assert split.daily.nav.tolist() == pytest.approx(original.daily.nav.tolist())
    m.loc[affected, "adj_factor"] = 1.000123
    m.loc[affected, ["traded", "halted"]] = [False, True]
    paused = run_backtest(spec, m, scores, mask, cfg)
    assert not paused.warnings
    assert set(paused.notices) == {"보유 종목 거래 중단", "1주 미만 단주 반올림"}
    m["adj_unverified"] = False
    m.loc[affected, "adj_unverified"] = True
    m.loc[affected, "code"] = code + "_2"
    scores.loc[affected, "code"] = code + "_2"
    missing = run_backtest(spec, m, scores, mask, cfg)
    assert not missing.warnings
    assert sum("전액 손실" in n for n in missing.notices) == 1
    prior = original.positions.query("code == @code and date < '2015-01-05'").iloc[-1]
    m.attrs["recoveries"] = {pd.Timestamp("2015-01-05"): {code: -0.6}}
    recovered = run_backtest(spec, m, scores, mask, cfg)
    assert recovered.daily.nav.iloc[-1] - missing.daily.nav.iloc[-1] == pytest.approx(
        prior.value * 0.4
    )
    m.loc[affected, "code"] = code
    scores.loc[affected, "code"] = code
    m.loc[affected, "raw_close"] = float("nan")
    invalid = run_backtest(spec, m, scores, mask, cfg)
    assert {"종가 누락", "확인되지 않은 권리 조정"} <= set(invalid.warnings)
    m["value"] = 1e9
    assert eligible_mask(m, "all").iloc[-1]
    m["value"] -= 1
    assert not eligible_mask(m, "all").any()


def test_overlapping_series():
    from types import SimpleNamespace

    def result(values):
        return SimpleNamespace(
            daily=pd.DataFrame({"date": range(len(values)), "excess_ret": values})
        )

    assert aggregate(
        [result([0.01, None, 0.02]), result([0, None, None])]
    ).to_dict() == {0: 0.005, 2: 0.02}


def test_is_with_delisted_random_member(monkeypatch, strategy_payload):
    import json
    from registry import research

    market = sample_market("IS")
    market = market[~((market.code == "S000") & (market.date >= "2016-01-15"))]
    monkeypatch.setattr(research, "read_market", lambda *args: market)
    spec = parse_spec(
        dict(strategy_payload, expression="rank(op_income)", rebalance_days=40)
    )
    result = research.evaluate(
        spec, "IS", dict(series={}, items=[], commit="a" * 40)
    )
    json.dumps(result, allow_nan=False)
    assert len(result["annual"]) == 7
    assert result["metrics"]["random_missing"] == 0
    assert 500 < result["metrics"]["random_affected"] <= 1000
    assert result["checks"]["random_percentile"]["status"] == "PASS"


@pytest.mark.parametrize("value", [True, pd.NA])
def test_does_not_buy_stock_designated_after_signal(strategy_payload, value):
    m = sample_market("IS")
    m = m[m.date < "2015-03-10"].copy()
    cfg = BacktestConfig("IS", 100000000, 1.5, (0,), "mock", "hold", 42)
    spec = parse_spec(strategy_payload)
    mask = eligible_mask(m, "all")
    scores = evaluate_expression("close", m, mask)
    before = run_backtest(spec, m, scores, mask, cfg)
    first = before.orders.iloc[0]
    assert first.side == "buy" and first.filled_qty > 0

    # 신호일에는 정상이고 체결일부터 관리종목이다. 후보 선정은 신호일 값 그대로다.
    m["is_managed"] = m.is_managed.astype("boolean")
    m.loc[(m.code == first.code) & (m.date == first.trade_date), "is_managed"] = value
    after = run_backtest(spec, m, scores, mask, cfg)
    blocked = after.orders[(after.orders.code == first.code) & (after.orders.trade_date == first.trade_date)]
    assert blocked.filled_qty.tolist() == [0] and blocked.reason.tolist() == ["관리종목"]
    bought = [set(run.orders.code[(run.orders.trade_date == first.trade_date) & (run.orders.filled_qty > 0)])
              for run in (before, after)]
    assert bought[1] == bought[0] - {first.code}


def test_can_sell_stock_that_became_managed(strategy_payload):
    m = sample_market("IS")
    m = m[m.date < "2015-06-10"].copy()
    cfg = BacktestConfig("IS", 100000000, 1.5, (0,), "mock", "hold", 42)
    spec = parse_spec(strategy_payload)
    first = run_backtest(spec, m, evaluate_expression("close", m, eligible_mask(m, "all")),
                         eligible_mask(m, "all"), cfg).orders.iloc[0]
    m.loc[(m.code == first.code) & (m.date > first.trade_date), "is_managed"] = True
    mask = eligible_mask(m, "all")
    orders = run_backtest(spec, m, evaluate_expression("close", m, mask), mask, cfg).orders
    sold = orders[(orders.code == first.code) & (orders.side == "sell")]
    assert sold.filled_qty.tolist() == [first.filled_qty]


def test_prepared_market_keeps_score_alignment_and_independent_paths(strategy_payload):
    from backtest.engine import PreparedMarket, simulate_path

    market = sample_market("IS")
    market = market[market.date < "2015-05-01"].copy()
    spec = parse_spec(strategy_payload)
    cfg = BacktestConfig("IS", 100000000, 1.5, (0, 5), "mock", "hold", 42)
    mask = eligible_mask(market, "all")
    scores = evaluate_expression("rank(op_income)", market, mask)
    expected = run_backtest(spec, market, scores, mask, cfg, offset=5)
    shuffled = market.sample(frac=1, random_state=42)
    prepared = PreparedMarket(shuffled, mask.loc[shuffled.index], "IS")
    original = prepared.with_scores(scores.loc[shuffled.index])
    alternate = scores.loc[shuffled.index].copy()
    alternate["alpha_score"] *= -1
    alternate.loc[alternate.date < "2015-02-01", "alpha_score"] = float("nan")
    other = simulate_path(spec, prepared, prepared.with_scores(alternate), cfg)
    assert other.daily.date.min() >= pd.Timestamp("2015-02-01")
    actual = simulate_path(spec, prepared, original, cfg, offset=5)
    for field in ("orders", "positions", "daily"):
        pd.testing.assert_frame_equal(getattr(actual, field), getattr(expected, field), check_exact=True)
