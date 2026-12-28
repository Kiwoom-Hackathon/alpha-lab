"""Import verified point-in-time trading status without assuming missing means normal."""

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd

from . import prep
from .market import KEYS, validate_market

FLAGS = ["is_managed", "halted", "liquidating"]


def publish(source):
    frame = pd.read_csv(
        source, dtype="string", encoding="utf-8-sig", keep_default_na=False
    )
    if frame.empty or set(frame) != set(KEYS + FLAGS):
        raise ValueError(
            "date,code,is_managed,halted,liquidating 열과 상태 이력이 필요합니다"
        )
    frame["date"] = pd.to_datetime(frame.date, format="%Y-%m-%d")
    validate_market(frame)
    values = {"true": True, "false": False, "1": True, "0": False, "": pd.NA}
    for key in FLAGS:
        raw = frame[key].str.strip().str.lower()
        if not raw.isin(values).all():
            raise ValueError(f"{key}에는 true/false, 1/0 또는 빈칸을 사용하세요")
        frame[key] = raw.map(values).astype("boolean")
    for year, part in frame.groupby(frame.date.dt.year):
        market = pd.read_parquet(prep.OUT_DIR / f"{year}.parquet", columns=KEYS)
        if (
            not pd.MultiIndex.from_frame(part[KEYS])
            .isin(pd.MultiIndex.from_frame(market))
            .all()
        ):
            raise ValueError(f"{year}년 시세와 날짜·내부 종목코드가 일치하지 않습니다")
    with TemporaryDirectory(dir=prep.OUT_DIR) as temp:
        out = Path(temp) / "status.parquet"
        frame[KEYS + FLAGS].sort_values(KEYS).to_parquet(out, index=False)
        out.replace(prep.OUT_DIR / out.name)
    return len(frame)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv")
    print(
        f"{publish(parser.parse_args().csv):,}행 저장. 전체 시세 대비 누락은 평가 시 검사합니다."
    )
