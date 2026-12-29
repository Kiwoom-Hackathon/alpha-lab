from dataclasses import replace
import pandas as pd
import pytest
from backtest.engine import (
    run_backtest,
    select_targets,
    eligible_mask,
    trade,
    price_limit,
)
from backtest.metrics import summarize, aggregate
from backtest.sample import sample_market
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
        spec, "IS", False, dict(series={}, items=[], commit="a" * 40)
    )
    json.dumps(result, allow_nan=False)
    assert len(result["annual"]) == 7
    assert result["metrics"]["random_missing"] == 0
    assert 500 < result["metrics"]["random_affected"] <= 1000
    assert result["checks"]["random_percentile"]["status"] == "PASS"
