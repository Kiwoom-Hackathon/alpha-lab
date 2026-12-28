import pandas as pd
import pytest


@pytest.fixture
def strategy_payload():
    return dict(intent="하루 수익률 추세", expression="div(delta(close, 1), delay(close, 1))",
                explanation="전일 대비 상승률", horizon_type="trend", universe="all",
                universe_reason="전체 시장", neutralize="none", rebalance_days=20,
                rebalance_reason="20거래일", assumptions=[], unsupported=[])


@pytest.fixture
def market():
    return pd.DataFrame({
        "date": pd.to_datetime(["2024-01-02"] * 2 + ["2024-01-03"] * 2 + ["2024-01-04"]),
        "code": ["000001", "000002", "000001", "000002", "000001_2"],
        "close": [100., 200., 110., 190., 55.],
    })


@pytest.fixture
def eligible(market):
    return pd.Series(True, index=market.index)


@pytest.fixture
def passing_metrics():
    return dict(net_excess=.04, random_percentile=.96, nw_t_before_cost=1.65,
                positive_years=5, stress_excess=.01, mdd_gap=.10, peer_corr=.69)
