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
