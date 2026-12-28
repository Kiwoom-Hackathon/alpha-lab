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
