"""Validated input boundary shared by expressions and backtests."""
import json

import numpy as np
import pandas as pd

from contracts import ContractError
from data import common, prep

KEYS = ["date", "code"]


def validate_market(frame: pd.DataFrame) -> None:
    if not frame.columns.is_unique:
        raise ContractError("market", "중복 열")
    for key in KEYS:
        if key not in frame or frame[key].isna().any():
            raise ContractError(key, "키 누락")
    dates = frame["date"]
    if (not pd.api.types.is_datetime64_dtype(dates.dtype)
            or not dates.eq(dates.dt.normalize()).all()):
        raise ContractError("date", "시간대와 시각이 없는 거래일이 필요합니다")
    if not dates.empty:
        common.check_allowed(dates.max())
    if not all(isinstance(x, str) and x.strip() for x in frame.code.unique()):
        raise ContractError("code", "종목코드는 문자열이어야 합니다")
    if frame.duplicated(KEYS).any():
        raise ContractError("market", "중복 거래일·종목")


def load_market(start, end, *, columns=None) -> pd.DataFrame:
    if common.check_allowed(start) > common.check_allowed(end):
        raise ContractError("date", "시작일이 종료일보다 늦습니다")
    requested = prep.FIELDS + prep.ENGINE_FIELDS if columns is None else list(columns)
    names = [c for c in dict.fromkeys(requested) if c not in KEYS]
    for col in names:
        if col not in prep.FIELDS + prep.ENGINE_FIELDS:
            raise ContractError(col, "지원하지 않는 시세 열")
    frame = prep.load(start, end, columns=names)
    validate_market(frame)
    for col in names:
        if col not in frame:
            raise ContractError(col, "시세 열 누락")
    frame = frame.sort_values(KEYS, ignore_index=True)
    meta = prep.OUT_DIR / "meta.json"
    frame.attrs["data_version"] = json.loads(meta.read_text(encoding="utf-8"))["version"] if meta.exists() else None
    return frame


def validate_eligible(market: pd.DataFrame, eligible: pd.Series) -> None:
    if (not isinstance(eligible, pd.Series) or not eligible.index.equals(market.index)
            or not pd.api.types.is_bool_dtype(eligible.dtype) or eligible.isna().any()):
        raise ContractError("eligible", "market과 같은 인덱스의 결측 없는 bool 열이 필요합니다")


def validate_scores(market: pd.DataFrame, scores: pd.DataFrame) -> None:
    if list(scores.columns) != KEYS + ["alpha_score"] or not scores[KEYS].equals(market[KEYS]):
        raise ContractError("scores", "시세와 점수 키 또는 순서 불일치")
    values = scores["alpha_score"]
    if not pd.api.types.is_float_dtype(values.dtype) or np.isinf(values).any():
        raise ContractError("alpha_score", "실수 또는 NaN만 허용합니다")
