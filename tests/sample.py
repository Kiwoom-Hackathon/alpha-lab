"""Deterministic synthetic daily bars for isolated engine tests."""

import numpy as np
import pandas as pd


def sample_market(period):
    rng = np.random.default_rng(57)
    dates = pd.bdate_range(
        "2014-01-01", {"IS": "2021-12-31", "Test": "2024-12-31"}[period]
    )
    n = 36
    idx = pd.MultiIndex.from_product(
        [dates, [f"S{i:03}" for i in range(n)]], names=["date", "code"]
    )
    frame = idx.to_frame(index=False)
    quality = np.tile(np.linspace(-1, 1, n), len(dates))
    quality *= np.where(frame.date.dt.year <= 2021, 1, -1)
    r = rng.normal(0.00015, 0.009, len(frame)) + quality * 0.0015
    frame["ret"] = r
    frame["close"] = (frame.ret + 1).groupby(frame.code).cumprod() * 10000
    frame["base_price"] = frame.close / (1 + r)
    frame["open"] = frame.base_price * (1 + r * 0.2)
    frame["high"] = frame[["open", "close"]].max(axis=1) * 1.003
    frame["low"] = frame[["open", "close"]].min(axis=1) * 0.997
    frame["value"] = rng.uniform(2e9, 4e9, len(frame))
    frame["volume"] = frame.value / frame.close
    frame["market"] = "KOSPI"
    frame["stock_kind"] = "보통주"
    frame["sec_type"] = "주권"
    frame["raw_open"], frame["raw_close"] = frame.open, frame.close
    frame["shares"] = 1e7
    frame["mcap"] = frame.shares * frame.close
    frame["adj_factor"] = 1.0
    frame["assets"] = 5e11
    frame["debt"] = 1e11
    frame["equity"] = frame.assets - frame.debt
    frame["revenue"] = 2e11
    frame["op_income"] = (quality + 1) * 1e10
    frame["net_income"] = frame.op_income * 0.8
    frame["traded"] = frame["open_tradable"] = True
    frame["is_managed"] = frame["is_spac"] = frame["liquidating"] = frame["halted"] = (
        False
    )
    frame.attrs["data_version"] = "synthetic-1"
    return frame


def evaluate_sample(*args, **kwargs):
    """Child process entry for the isolated browser smoke test."""
    from registry import research
    research.read_market = sample_market
    research._market_key = lambda: ("synthetic-1", ())
    return research.evaluate(*args, **kwargs)
