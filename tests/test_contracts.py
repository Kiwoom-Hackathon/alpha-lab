import pytest
from contracts import ContractError, parse_spec


def test_spec(strategy_payload):
    spec = parse_spec(strategy_payload)
    assert spec.assumptions == () and not spec.unsupported
    strategy_payload["unsupported"].append("수급")
    assert parse_spec(strategy_payload).unsupported == ("수급",)


@pytest.mark.parametrize("field,value", [
    ("rebalance_days", 10), ("rebalance_days", True), ("rebalance_days", 20.0),
    ("assumptions", "x"), ("unsupported", [1]), ("universe", "invalid"),
    ("neutralize", "industry"), ("expression", " "), ("approved", True),
])
def test_invalid(strategy_payload, field, value):
    with pytest.raises(ContractError) as error:
        parse_spec({**strategy_payload, field: value})
    assert error.value.field == field and error.value.reason


def test_missing(strategy_payload):
    del strategy_payload["intent"]
    with pytest.raises(ContractError, match="intent"):
        parse_spec(strategy_payload)


def test_execution_boundary():
    from contracts import BacktestConfig, PublicResult
    from dataclasses import asdict
    args = dict(period="IS", initial_cash=100_000_000, buffer_ratio=1.5, start_offsets=(0, 1),
                cost_version="mock", order_policy="fixture", seed=42)
    assert BacktestConfig(**args).target_count == 20
    for patch in ({"period": "OOS"}, {"initial_cash": -1}, {"start_offsets": (0, 0)}):
        with pytest.raises(ContractError):
            BacktestConfig(**{**args, **patch})
    assert set(asdict(PublicResult({}, (), None, None))) == {
        "is_metrics", "is_reasons", "test_passed", "candidate_id"}
