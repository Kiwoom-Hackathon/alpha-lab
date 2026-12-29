import pytest

from registry.research import evaluate, load_policy, start_offsets
from contracts import parse_spec


@pytest.mark.parametrize("days,expected", [
    (5, (0, 1, 2, 3)), (10, (0, 2, 5, 7)), (20, (0, 5, 10, 15)),
    (40, (0, 10, 20, 30)), (60, (0, 15, 30, 45)),
])
def test_start_offsets_split_the_rebalance_period(days, expected):
    assert start_offsets(days, load_policy()["start_splits"]) == expected


def test_start_offsets_do_not_repeat_when_period_is_short():
    assert start_offsets(2, 4) == (0, 1)


def test_synthetic_flow(strategy_payload):
    spec = parse_spec({**strategy_payload, "expression": "rank(op_income)"})
    pool = {"series": {}, "commit": "sample"}
    result = evaluate(spec, "IS", True, pool)
    assert result["status"] == "PASS", result["metrics"]
    assert result["config"]["start_offsets"] == (0, 5, 10, 15) and len(result["offsets"]) == 4
    assert result["chart"][-1]["date"] < "2022"
    assert evaluate(spec, "Test", True, pool)["status"] == "PASS"
