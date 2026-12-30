import pytest
from tests.sample import sample_market

from registry import research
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


def test_engine_flow(strategy_payload, monkeypatch):
    monkeypatch.setattr(research, "read_market", sample_market)
    spec = parse_spec({**strategy_payload, "expression": "rank(op_income)"})
    pool = {"items": [], "series": {}, "commit": "sample"}
    updates = []
    result = evaluate(spec, "IS", pool, on_progress=updates.append)
    assert [u["done"] for u in updates] == list(range(updates[0]["total"]))
    assert any("비교군" in u["stage"] for u in updates)
    assert result["status"] == "PASS", result["metrics"]
    assert result["config"]["start_offsets"] == (0, 5, 10, 15) and len(result["offsets"]) == 4
    assert result["chart"][-1]["date"] < "2022"
    updates.clear()
    assert evaluate(spec, "Test", pool, on_progress=updates.append)["status"] == "PASS"
    assert [u["done"] for u in updates] == list(range(updates[0]["total"]))
    assert all(set(u) == {"done", "total", "stage"} for u in updates)
    assert not any("비교군" in u["stage"] for u in updates)


@pytest.mark.parametrize("left,short", [
    (25, "30"),   # 마지막 경로가 시작할 수 없다
    (15, "20, 30"),
    (31, "30"),   # 마지막 경로에 신호일만 남는다
    (32, None),   # 신호일과 체결일이 모두 있다
])
def test_short_history_is_incomplete_with_reason(monkeypatch, strategy_payload, left, short):
    market = sample_market("IS")
    first = market.date.drop_duplicates().iloc[-left]
    market["op_income"] = market.op_income.where(market.date >= first)
    monkeypatch.setattr(research, "read_market", lambda period: market)
    spec = parse_spec({**strategy_payload, "expression": "rank(op_income)", "rebalance_days": 40})
    result = evaluate(spec, "IS", {"items": [], "series": {}, "commit": "sample"})
    if short is None:
        assert len(result["offsets"]) == 4
    else:
        assert result["status"] == "INCOMPLETE"
        assert f"{left}일뿐" in result["message"] and f"시작일 {short}거래일" in result["message"]
