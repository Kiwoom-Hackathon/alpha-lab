import numpy as np
import pandas as pd
import pytest
from expr import (
    ExpressionError,
    evaluate_expression,
    lookback,
    normalize_expression,
    parse_expression,
)


def test_scores(market, eligible, strategy_payload):
    def run(text):
        return evaluate_expression(text, market, eligible).alpha_score

    assert run(strategy_payload["expression"]).iloc[2:4].tolist() == pytest.approx(
        [0.1, -0.05]
    )
    assert np.isnan(run("delay(close,1)").iloc[-1])
    assert normalize_expression("close / 2") == normalize_expression("div(close,2)")
    assert lookback("delay(ts_mean(close,20),1)") == 20
    assert run("div(close,0)").isna().all()
    assert run("where(gt(delay(close,1),110),close,0)").iloc[2:4].tolist() == [0, 190]
    assert np.isnan(run("where(gt(delay(close,1),110),close,0)")[0])
    eligible.iloc[1] = False
    assert run("rank(close)")[0] == 0.5 and run("rank(close)")[3] == 1
    assert run("delay(close,1)")[3] == 200
    assert np.isnan(run("delay(rank(close),1)")[3])


@pytest.mark.parametrize(
    "text,value",
    [
        ("add(close,2)", 112),
        ("sub(close,2)", 108),
        ("mul(close,2)", 220),
        ("abs(neg(close))", 110),
        ("log(close)", np.log(110)),
        ("ts_mean(close,2)", 105),
        ("ts_max(close,2)", 110),
        ("ts_min(close,2)", 100),
        ("ts_std(close,2)", 5),
        ("ts_rank(close,2)", 1),
        ("ts_corr(close,close,2)", 1),
        ("zscore(close)", -1),
        ("where(lt(close,120),1,0)", 1),
    ],
)
def test_math(market, eligible, text, value):
    assert evaluate_expression(text, market, eligible).alpha_score[2] == pytest.approx(
        value
    )


def test_sparse_universe_and_size(market, eligible):
    market["mcap"] = 100.0
    ref = evaluate_expression("close", market, eligible, neutralize="size")
    assert ref.alpha_score.tolist() == [0, 1, 0, 1, 0.5]
    older = evaluate_expression(
        "close", market.iloc[:-1], eligible.iloc[:-1], neutralize="size"
    )
    assert older.equals(ref.iloc[:-1])
    sparse = market.drop(index=2)
    assert (
        evaluate_expression(
            "delay(close,1)", sparse, eligible.drop(index=2)
        ).alpha_score[3]
        == 200
    )


def test_resid():
    rng = np.random.default_rng(0)
    codes = [f"{i:06d}" for i in range(12)]
    days = pd.to_datetime(["2024-01-02", "2024-01-03"])
    market = pd.DataFrame([(d, c) for d in days for c in codes], columns=["date", "code"])
    for name in ("mcap", "equity", "op_income", "debt"):
        market[name] = rng.uniform(1, 9, len(market))
    market.loc[0, "op_income"] = -1  # log가 결측이 되어 회귀와 점수에서 모두 빠진다
    eligible = pd.Series(True, index=market.index)
    eligible[1] = False
    text = "resid(log(mcap), log(equity), log(op_income), debt)"
    score = evaluate_expression(text, market, eligible).alpha_score

    for start in (0, 12):
        day = market.iloc[start : start + 12]
        day = day[eligible[day.index] & (day.op_income > 0)]
        x = np.column_stack(
            [np.ones(len(day)), np.log(day.equity), np.log(day.op_income), day.debt]
        )
        y = np.log(day.mcap).to_numpy()
        want = y - x @ np.linalg.solve(x.T @ x, x.T @ y)
        assert score[day.index].to_numpy() == pytest.approx(want)
    assert score.index[score.isna()].tolist() == [0, 1]

    # 빠진 종목의 값과 다음 날짜는 다른 점수를 바꾸지 않는다.
    market.loc[[0, 1], "mcap"] = 1e9
    again = evaluate_expression(text, market.iloc[:12], eligible.iloc[:12]).alpha_score
    assert again.to_numpy() == pytest.approx(score[:12].to_numpy(), nan_ok=True)

    exact = market.assign(mcap=2 + 3 * market.equity - market.op_income + 4 * market.debt)
    fit = evaluate_expression("resid(mcap, equity, op_income, debt)", exact, eligible)
    assert fit.alpha_score.dropna().to_numpy() == pytest.approx(0, abs=1e-9)
    few = evaluate_expression(text, market.iloc[12:16], eligible.iloc[12:16])
    assert few.alpha_score.isna().all()


def test_resid_needs_three_regressors():
    with pytest.raises(ExpressionError):
        parse_expression("resid(close, volume)")
