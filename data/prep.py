"""원본을 DESIGN.md 4.3의 필드로 바꿔 data/processed/<연도>.parquet에 저장한다.

사용: python -m data.prep
읽기: prep.load("2015-01-01", "2021-12-31", ["close", "ret"])
"""

import hashlib
import json
import os
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

from data import common, dart, krx

OUT_DIR = common.ROOT / "data" / "processed"

# 수식에 노출하는 필드 (DESIGN.md 4.3)
PRICE_FIELDS = ["open", "high", "low", "close", "ret", "volume", "value", "mcap", "shares"]
BALANCE = ["assets", "debt", "equity"]
FLOW = ["revenue", "op_income", "net_income"]
FIELDS = PRICE_FIELDS + BALANCE + FLOW

# 엔진 전용 필드. 수식과 LLM에 노출하지 않는다.
ENGINE_FIELDS = [
    "isu_cd", "name", "market", "sector_type", "sec_type", "stock_kind",
    "raw_open", "raw_high", "raw_low", "raw_close", "base_price", "adj_factor",
    "traded", "open_tradable", "is_spac", "is_managed", "adj_unverified",
    "balance_filed", "flow_filed",
]

FIN_VALID_DAYS = 270
MISMATCH = 0.05  # 기준가와 주식 수 비율의 허용 차이

KRX_NUMERIC = {
    "TDD_OPNPRC": "raw_open", "TDD_HGPRC": "raw_high", "TDD_LWPRC": "raw_low",
    "TDD_CLSPRC": "raw_close", "CMPPREVDD_PRC": "change", "ACC_TRDVOL": "raw_volume",
    "ACC_TRDVAL": "value", "MKTCAP": "mcap", "LIST_SHRS": "shares",
}
KRX_TEXT = {"ISU_CD": "isu_cd", "ISU_NM": "name", "MKT_NM": "market", "SECT_TP_NM": "sector_type"}
ACCOUNTS = {
    "자산총계": "assets", "부채총계": "debt", "자본총계": "equity",
    "매출액": "revenue", "영업이익": "op_income", "영업이익(손실)": "op_income",
    "당기순이익": "net_income", "당기순이익(손실)": "net_income",
}


# ---------- 시세 ----------

def read_prices(year: int) -> pd.DataFrame:
    rows = []
    for kind in ("kospi_price", "kosdaq_price"):
        for path in sorted((common.RAW_DIR / "krx" / kind).glob(f"{year}*.json.gz")):
            common.check_allowed(path.name[:8])
            rows += common.load_json(path)
    raw = pd.DataFrame(rows, columns=["BAS_DD", *KRX_TEXT, *KRX_NUMERIC])
    out = raw.rename(columns={**KRX_TEXT, **KRX_NUMERIC})
    for col in KRX_NUMERIC.values():
        out[col] = pd.to_numeric(out[col], errors="coerce").astype("float64")
    out["date"] = pd.to_datetime(out.pop("BAS_DD"), format="%Y%m%d")
    return out


def adjust_prices(raw: pd.DataFrame) -> pd.DataFrame:
    """수정주가와 거래 상태를 만든다.

    수정계수는 첫 거래일을 1로 두고 앞으로 누적한다. 과거 값이 나중의 분할로
    바뀌지 않아, 뒤 날짜를 잘라내도 같은 값이 나온다.
    """
    df = raw.sort_values(["isu_cd", "date"], ignore_index=True)

    # 시장 전체 거래일 기준으로 공백이 있으면 재상장이다. 별도 종목으로 나눠
    # 이동평균이 공백을 넘지 않게 한다.
    days = pd.Index(np.sort(df["date"].unique()))
    order = pd.Series(days.get_indexer(df["date"]), index=df.index)
    relisted = order.groupby(df["isu_cd"]).diff().gt(1)
    part = relisted.groupby(df["isu_cd"]).cumsum()
    df["code"] = df["isu_cd"].where(part == 0, df["isu_cd"] + "_" + (part + 1).astype(str))

    by_code = df.groupby("code", sort=False)
    prev_close, prev_shares = by_code["raw_close"].shift(), by_code["shares"].shift()
    df["base_price"] = df["raw_close"] - df.pop("change")

    step = (prev_close / df["base_price"]).fillna(1.0)
    df["adj_factor"] = step.groupby(df["code"], sort=False).cumprod()
    # 상장 첫날 등락률은 공모가 기준이라 쓰지 않는다.
    df["ret"] = (df["raw_close"] / df["base_price"] - 1).where(prev_close.notna())

    # 주식 수가 줄거나 기준가가 올랐는데 둘의 비율이 맞지 않으면 실제 손익이
    # 기준가에 묻혔을 수 있다. 인적분할처럼 정상인 경우도 포함된다.
    price_ratio = df["base_price"] / prev_close
    share_ratio = prev_shares / df["shares"]
    df["adj_unverified"] = ((price_ratio / share_ratio - 1).abs() > MISMATCH) & (
        (share_ratio > 1 + MISMATCH) | (price_ratio > 1 + MISMATCH)
    )

    df["traded"] = df["raw_volume"] > 0
    df["open_tradable"] = df["raw_open"] > 0
    for col in ("open", "high", "low"):
        df[f"raw_{col}"] = df[f"raw_{col}"].where(df["open_tradable"])
        df[col] = df[f"raw_{col}"] * df["adj_factor"]
    df["close"] = df["raw_close"] * df["adj_factor"]
    df["volume"] = df.pop("raw_volume") / df["adj_factor"]

    df["is_spac"] = df["sector_type"].str.startswith("SPAC") | df["name"].str.contains("스팩")
    # 코스피는 KRX가 소속부를 주지 않아 관리종목 여부를 알 수 없다.
    managed = df["sector_type"].str.startswith("관리종목").astype("boolean")
    df["is_managed"] = managed.mask(df["market"] == "KOSPI")
    return df


def add_security_type(df: pd.DataFrame, info: pd.DataFrame) -> pd.DataFrame:
    """증권 종류를 붙인다. 종목코드마다 고정된 속성이라 최근 값을 쓴다."""
    last = info.sort_values("date").drop_duplicates("ISU_SRT_CD", keep="last")
    last = last.set_index("ISU_SRT_CD")
    df["sec_type"] = df["isu_cd"].map(last["SECUGRP_NM"])
    df["stock_kind"] = df["isu_cd"].map(last["KIND_STKCERT_TP_NM"])
    return df


# ---------- 재무 ----------

def read_accounts() -> pd.DataFrame:
    rows = []
    for path in sorted((common.RAW_DIR / "dart" / "accounts").glob("*.json.gz")):
        report = path.name.split(".")[0].split("_")[1]
        rows += [{**r, "report": report} for r in common.load_json(path)["rows"]
                 if r["account_nm"].strip() in ACCOUNTS]
    return pd.DataFrame(rows)


def _latest_periods(df: pd.DataFrame, filed: str) -> pd.DataFrame:
    """접수 순서로 보며, 이미 나온 결산기보다 오래된 보고서의 늦은 접수는 버린다."""
    df = df.sort_values(["corp_code", filed, "period_end"])
    newest = df.groupby("corp_code")["period_end"].cummax()
    return df[df["period_end"] == newest].drop_duplicates(["corp_code", filed], keep="last")


def build_fundamentals(rows: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """재무상태표 값과 최근 4분기 합산 손익을 접수일과 함께 돌려준다."""
    df = rows[rows["currency"] == "KRW"].copy()
    df["field"] = df["account_nm"].str.strip().map(ACCOUNTS)
    for col in ("thstrm_amount", "thstrm_add_amount", "frmtrm_add_amount"):
        text = df[col].astype("string").str.replace(",", "").str.strip()
        df[col] = pd.to_numeric(text, errors="coerce").astype("float64")
    dates = df["thstrm_dt"].str.findall(r"\d{4}\.\d{2}\.\d{2}")
    df["period_start"] = pd.to_datetime(dates.str[0], format="%Y.%m.%d")
    df["period_end"] = pd.to_datetime(dates.str[-1], format="%Y.%m.%d")
    df["filed"] = pd.to_datetime(df["rcept_no"].str[:8], format="%Y%m%d")

    # 같은 결산기의 보고서가 겹치면 늦게 접수된 것을 쓴다.
    df = df.sort_values("rcept_no").drop_duplicates(
        ["corp_code", "fs_div", "period_end", "field"], keep="last"
    )
    # 보고서마다 연결이 있으면 연결만 남긴다.
    has_cfs = (df["fs_div"] == "CFS").groupby([df["corp_code"], df["period_end"]]).transform("any")
    chosen = (df["fs_div"] == "CFS") | ~has_cfs

    keys = ["corp_code", "period_end"]
    bal = df[chosen & df["field"].isin(BALANCE)]
    balance = bal.pivot(index=keys, columns="field", values="thstrm_amount").reindex(columns=BALANCE)
    balance["balance_filed"] = bal.groupby(keys)["filed"].max()

    flow = df[df["field"].isin(FLOW)]
    span = (flow["period_end"] - flow["period_start"]).dt.days
    annual = flow[(flow["report"] == "FY") & span.between(350, 380)]
    annual = annual[["corp_code", "fs_div", "field", "period_end", "thstrm_amount", "filed"]]
    annual = annual.rename(
        columns={"period_end": "prior_end", "thstrm_amount": "prior_year", "filed": "prior_filed"}
    )
    part = flow[chosen.loc[flow.index]].copy()
    part["prior_end"] = part["period_start"] - np.timedelta64(1, "D")
    part = part.merge(annual, on=["corp_code", "fs_div", "field", "prior_end"], how="left")

    # 최근 4분기 = 직전 사업연도 + 올해 누적 - 전년 동기 누적
    is_fy = part["report"] == "FY"
    full_year = (part["period_end"] - part["period_start"]).dt.days.between(350, 380)
    quarterly = part["prior_year"] + part["thstrm_add_amount"] - part["frmtrm_add_amount"]
    part["ttm"] = np.where(is_fy, part["thstrm_amount"].where(full_year), quarterly)
    late = part[["filed", "prior_filed"]].max(axis=1)
    part["flow_filed"] = part["filed"].where(is_fy, late)
    flows = part.pivot(index=keys, columns="field", values="ttm").reindex(columns=FLOW)
    # 합산이 전혀 안 되는 분기는 빼서, 유효기간 안의 직전 합산값을 가리지 않게 한다.
    flows = flows.dropna(how="all")
    flows["flow_filed"] = part.groupby(keys)["flow_filed"].max()

    return (
        _latest_periods(balance.reset_index(), "balance_filed"),
        _latest_periods(flows.reset_index(), "flow_filed"),
    )


def attach_fundamentals(prices, balance, flows, corp_of: dict) -> pd.DataFrame:
    """접수일 다음 거래일부터, 결산일 후 270일까지 재무 값을 붙인다."""
    df = prices.copy()
    df["corp_code"] = df["isu_cd"].map(corp_of)
    df = df.sort_values("date", ignore_index=True)
    for table, filed, cols in ((balance, "balance_filed", BALANCE), (flows, "flow_filed", FLOW)):
        df = pd.merge_asof(
            df, table.sort_values(filed),
            left_on="date", right_on=filed, by="corp_code", allow_exact_matches=False,
        )
        valid = df["date"] <= df.pop("period_end") + np.timedelta64(FIN_VALID_DAYS, "D")
        df[cols] = df[cols].where(valid)
        df[filed] = df[filed].where(valid)
    return df.drop(columns="corp_code")


# ---------- 저장과 읽기 ----------

def data_version() -> str:
    """원본 파일과 전처리 코드가 같으면 같은 값. 시도 로그의 데이터 버전으로 쓴다."""
    digest = hashlib.sha256(Path(__file__).read_text(encoding="utf-8").encode())
    for folder in ("krx", "dart"):
        for path in sorted((common.RAW_DIR / folder).rglob("*.json.gz")):
            digest.update(f"{path.relative_to(common.RAW_DIR).as_posix()}:{path.stat().st_size}".encode())
    return digest.hexdigest()[:12]


def build(workers: int | None = None) -> None:
    workers = workers or min(8, max(2, (os.cpu_count() or 4) - 2))
    years = range(2014, common.LAST_ALLOWED.year + 1)
    with ProcessPoolExecutor(workers) as pool:
        accounts = pool.submit(read_accounts)
        info = pool.submit(krx.load_info)
        raw = pd.concat(pool.map(read_prices, years), ignore_index=True)
        accounts, info = accounts.result(), info.result()
    prices = add_security_type(adjust_prices(raw), info)
    balance, flows = build_fundamentals(accounts)
    df = attach_fundamentals(prices, balance, flows, dart.corp_codes())
    df = df[["date", "code", *FIELDS, *ENGINE_FIELDS]].sort_values(["date", "code"])

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(4) as pool:
        for job in [pool.submit(part.to_parquet, OUT_DIR / f"{year}.parquet", index=False)
                    for year, part in df.groupby(df["date"].dt.year)]:
            job.result()
    meta = {"version": data_version(), "rows": len(df), "last_date": f"{df['date'].max():%Y-%m-%d}"}
    (OUT_DIR / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    print(meta)


def load(start, end, columns=None) -> pd.DataFrame:
    """전처리된 데이터를 (date, code) 순서의 긴 표로 읽는다."""
    first, last = common.check_allowed(start), common.check_allowed(end)
    wanted = ["date", "code", *(columns if columns is not None else FIELDS + ENGINE_FIELDS)]
    parts = [
        pd.read_parquet(OUT_DIR / f"{year}.parquet", columns=wanted)
        for year in range(first.year, last.year + 1)
    ]
    df = pd.concat(parts, ignore_index=True)
    return df[df["date"].between(pd.Timestamp(first), pd.Timestamp(last))].reset_index(drop=True)


if __name__ == "__main__":
    build()
