from uuid import uuid4
import pandas as pd
import numpy as np
import pytest
from registry.pool import write_pair, validate, read_pair


def item():
    return dict(
        strategy_id=str(uuid4()),
        author="alice",
        expression="rank(close)",
        explanation="종가 순위",
        universe="all",
        neutralize="none",
        rebalance_days=20,
        horizon_type="trend",
        portfolio_size=20,
        buffer_ratio=1.5,
        schema_version="1",
        data_version="a" * 12,
        engine_version="1",
        criteria_version="1",
        config_version="1",
        pool_commit="a" * 40,
        is_period={"start": "2019-01-01", "end": "2020-01-01"},
        is_metrics={"net_excess": 0.1, "mdd": -0.1},
        test_passed=True,
    )


def test_export(tmp_path):
    a = item()
    s = pd.Series(
        np.arange(262) * 0.001, index=pd.bdate_range("2019-01-01", "2020-01-01")
    )
    path = write_pair(tmp_path, a, s)
    b, t = read_pair(path)
    assert b == a and list(t) == list(s)
    with pytest.raises(ValueError):
        validate([(a, s), ({**item(), "expression": "rank(open)"}, s)])
    with pytest.raises(ValueError):
        validate([(a, s), ({**item(), "test_metric": 1}, -s)])
    with pytest.raises(ValueError):
        validate([(a, s), ({**item(), "expression": "rank( close )"}, -s)])
    validate([(a, s), ({**item(), "expression": "rank(open)"}, -s)])
