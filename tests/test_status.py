import pandas as pd
import pytest

from contracts import parse_spec
from data import prep, status
from registry import research


def test_status_import(tmp_path, monkeypatch):
    monkeypatch.setattr(prep, "OUT_DIR", tmp_path)
    m = pd.DataFrame(
        {
            "date": [pd.Timestamp("2015-01-02")],
            "code": ["000001_2"],
            "is_managed": [False],
        }
    )
    m.to_parquet(tmp_path / "2015.parquet")
    m.attrs["data_version"] = prep.data_version()
    monkeypatch.setattr(research, "load_market", lambda *args: m.copy())
    src = tmp_path / "status.csv"
    header = "date,code,is_managed,halted,liquidating\n"
    row = "2015-01-02,000001_2,,false,1\n"
    src.write_text(header + row, encoding="utf-8")
    assert status.publish(src) == 1
    loaded = research.read_market("IS", False)
    assert loaded.code.iloc[0] == "000001_2"
    assert (
        not loaded.is_managed.iloc[0]
        and not loaded.halted.iloc[0]
        and loaded.liquidating.iloc[0]
    )
    for bad in (row + row, row.replace("false", "unknown"), row.replace("_2", "")):
        src.write_text(header + bad, encoding="utf-8")
        with pytest.raises(ValueError):
            status.publish(src)
        assert research.research_version() == loaded.attrs["data_version"]


def test_kospi_without_history(monkeypatch, strategy_payload):
    m = pd.DataFrame({"market": ["KOSPI"], "is_managed": [pd.NA]})
    m.attrs["data_version"] = "test"
    monkeypatch.setattr(research, "read_market", lambda *args: m)
    result = research.evaluate(
        parse_spec(dict(strategy_payload, universe="kospi")), "IS", False, {}
    )
    assert result["status"] == "INCOMPLETE" and "status.parquet" in result["message"]


def test_recovery_inputs_versioned_and_period_limited(tmp_path, monkeypatch):
    monkeypatch.setattr(prep, "OUT_DIR", tmp_path)
    market = pd.DataFrame()
    market.attrs["data_version"] = prep.data_version()
    monkeypatch.setattr(research, "load_market", lambda *args: market.copy())
    path = tmp_path / "recoveries.parquet"
    payments = pd.DataFrame(
        dict(
            date=pd.to_datetime(["2015-01-05", "2022-01-03"]),
            code=["000001", "000002"],
            recovery_return=[-0.4, -0.8],
        )
    )
    payments.to_parquet(path)
    frame = research.read_market("IS", False)
    assert frame.attrs["recoveries"] == {pd.Timestamp("2015-01-05"): {"000001": -0.4}}
    assert frame.attrs["data_version"] != market.attrs["data_version"]
    payments.loc[0, "recovery_return"] = -1.1
    payments.to_parquet(path)
    with pytest.raises(ValueError, match="회수"):
        research.read_market("IS", False)
