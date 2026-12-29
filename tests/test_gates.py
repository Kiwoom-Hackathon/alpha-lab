import numpy as np
import pandas as pd
import pytest
from registry.gates import evaluate_is, evaluate_test, peer_correlations, nw_t


@pytest.mark.parametrize(
    "key,bad",
    [
        ("net_excess", 0),
        ("random_percentile", 0.95),
        ("positive_years", 4),
        ("stress_excess", 0),
        ("mdd_gap", 0.10001),
        ("nw_t_before_cost", 1.6499),
        ("peer_corr", 0.7),
    ],
)
def test_boundary(passing_metrics, key, bad):
    assert evaluate_is(passing_metrics)["status"] == "PASS"
    assert evaluate_is({**passing_metrics, key: bad})["status"] == "FAIL"
    assert evaluate_is({**passing_metrics, key: None})["status"] == "INCOMPLETE"
    assert len(evaluate_test(passing_metrics)["checks"]) == 3


def test_corr():
    s = pd.Series(np.arange(252, dtype=float))
    result = peer_correlations(s, {"a": -s, "b": s[:-1], "c": s * 0})
    assert result["a"]["corr"] == pytest.approx(-1)
    assert result["b"]["corr"] is None and result["c"]["corr"] is None
    assert nw_t(s, 3) > 1 and nw_t(s * 0, 3) is None


@pytest.mark.parametrize(
    "wins,missing,status",
    [(96, 4, "PASS"), (95, 5, "INCOMPLETE"), (94, 1, "FAIL"), (0, 100, "INCOMPLETE")],
)
def test_control_bounds(passing_metrics, wins, missing, status):
    from backtest.metrics import control_bounds

    paths = np.array([0.0] * wins + [np.nan] * missing + [1.0] * (100 - wins - missing))
    bounds = control_bounds((np.nan_to_num(paths, nan=1.0), np.nan_to_num(paths)), 1.0)
    assert bounds["random_percentile"] is None
    assert evaluate_is({**passing_metrics, **bounds})["status"] == status


@pytest.mark.parametrize("split", [False, True])
def test_delisted_control_is_not_redrawn(split):
    from types import SimpleNamespace
    from backtest.metrics import random_controls

    a, b = pd.date_range("2015-01-01", periods=2)
    market = pd.DataFrame(
        [(a, "A", 0), (a, "B", 0), (b, "B", 0.1)]
        + ([(b, "A_2", 0.3)] if split else []),
        columns=["date", "code", "ret"],
    )
    run = SimpleNamespace(
        orders=pd.DataFrame(
            [dict(filled_qty=1, trade_date=b, signal_date=a, side="buy")]
        ),
        daily=pd.DataFrame([dict(date=b, gross_ret=0, net_ret=0)]),
    )
    paths = random_controls(market, market.ret.notna(), run, 1000, 42)
    retained, lost = paths
    assert 0 < (lost == -1).sum() < 1000
    assert (retained[lost == -1] == 0).all()
    np.testing.assert_allclose(paths[:, lost != -1], 0.1)
    market.attrs["recoveries"] = {b: {"A": -0.4}}
    paid = random_controls(market, market.ret.notna(), run, 1000, 42)
    np.testing.assert_allclose(paid[:, lost == -1], -0.4)


def test_only_warnings_block(passing_metrics):
    for gate in (evaluate_is, evaluate_test):
        assert gate(dict(passing_metrics, notices=["거래 중단"]))["status"] == "PASS"
        assert (
            gate(dict(passing_metrics, warnings=["종가 누락"]))["status"]
            == "INCOMPLETE"
        )


def test_broken_slots_are_charged_once_and_can_still_pass_or_fail(passing_metrics):
    from types import SimpleNamespace
    from backtest.metrics import random_controls, control_bounds

    days = pd.bdate_range("2015-01-02", periods=5)
    market = pd.DataFrame(
        [
            (day, code, 0.0)
            for day in days
            for code in "AB"
            if code == "B" or day <= days[1]
        ],
        columns=["date", "code", "ret"],
    )
    run = SimpleNamespace(
        orders=pd.DataFrame(
            [dict(filled_qty=1, trade_date=days[1], signal_date=days[0], side="buy")]
            * 2
        ),
        daily=pd.DataFrame(dict(date=days, gross_ret=0, net_ret=0)),
    )
    paths = random_controls(market, market.ret.notna(), run, 1000, 42)
    np.testing.assert_allclose(paths[0], 0)
    np.testing.assert_allclose(paths[1], -0.5)
    for value, status in [(0.1, "PASS"), (-0.6, "FAIL"), (-0.1, "INCOMPLETE")]:
        bounds = control_bounds(paths, value)
        assert bounds["random_affected"] == 1000
        assert evaluate_is({**passing_metrics, **bounds})["status"] == status
    market.loc[market.date == days[-1], "ret"] = np.nan
    bad = random_controls(market, market.code.notna(), run, 1000, 42)
    assert control_bounds(bad, 0.1)["random_missing"] == 1000
