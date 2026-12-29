import pandas as pd
import pytest

from data import prep
from data.market import load_market, validate_market, validate_eligible, validate_scores


def test_roundtrip(tmp_path, monkeypatch, market, eligible):
    monkeypatch.setattr(prep, "OUT_DIR", tmp_path)
    market.iloc[::-1].to_parquet(tmp_path / "2024.parquet")
    (tmp_path / "meta.json").write_text('{"version":"saved"}')
    actual = load_market("20240102", "20240104", columns=["code", "date", "close"])
    pd.testing.assert_frame_equal(actual, market)
    assert actual.attrs["data_version"] == "saved"
    validate_eligible(actual, eligible)
    scores = actual[["date", "code"]].assign(alpha_score=actual.groupby("code").close.pct_change())
    validate_scores(actual, scores)
    assert scores.alpha_score.iloc[2:4].tolist() == pytest.approx([.1, -.05])
    assert pd.isna(scores.alpha_score.iloc[-1])
    with pytest.raises(ValueError):
        validate_scores(actual, scores.iloc[::-1])
    with pytest.raises(ValueError):
        validate_eligible(actual, eligible.astype(int))
    with pytest.raises(ValueError):
        load_market("20240102", "20240104", columns=["open"])


def test_market_keys(market):
    market.loc[4, "code"] = "000150_2"
    validate_market(market)
    for bad in [market.drop(columns="code"), pd.concat([market, market]), market.assign(code=1),
                market.assign(date=pd.NaT), market.assign(date=market.date + pd.Timedelta(hours=1))]:
        with pytest.raises(ValueError):
            validate_market(bad)
