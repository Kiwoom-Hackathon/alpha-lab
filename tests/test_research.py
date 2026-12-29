from registry.research import evaluate
from contracts import parse_spec


def test_synthetic_flow(strategy_payload):
    spec = parse_spec({**strategy_payload, "expression": "rank(op_income)"})
    pool = {"series": {}, "commit": "sample"}
    result = evaluate(spec, "IS", True, pool)
    assert result["status"] == "PASS", result["metrics"]
    assert result["chart"][-1]["date"] < "2022"
    assert evaluate(spec, "Test", True, pool)["status"] == "PASS"
