import pytest
from expr import parse_expression


@pytest.mark.parametrize("text", ["raw_open", "delay(close,-1)", "ts_mean(close,1)", "close.x",
    "close[0]", "unknown(close)", "div(close,True)", "rank(close,x=1)", "gt(open,close)",
    "where(close,open,high)", "rank("*7+"close"+")"*7, "1", "div(close,1e999)"])
def test_rejected(text):
    with pytest.raises(ValueError):
        parse_expression(text)


def test_accepted(strategy_payload):
    parse_expression(strategy_payload["expression"])
    parse_expression("where(gt(close, 0), rank(delta(close, 1)/delay(close, 1)), -1)")
