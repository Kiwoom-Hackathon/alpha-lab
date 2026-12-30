"""Local evaluation. Never return Test metrics across the UI boundary."""

import json
import hashlib
from dataclasses import asdict, replace
from pathlib import Path

import numpy as np
import pandas as pd

from backtest.engine import ENGINE, PERIODS, eligible_mask, run_backtest
from backtest.metrics import aggregate, random_controls, diagnostics, control_bounds
from backtest.sample import sample_market
from contracts import BacktestConfig
from data.market import load_market
from data import prep
from expr import evaluate_expression
from expr.evaluator import adjacent_windows
from .gates import CRITERIA, nw_t, compare_pool, evaluate_is, evaluate_test

POLICY_PATH = Path(__file__).with_name("policy.json")


def load_policy():
    return json.loads(POLICY_PATH.read_text(encoding="utf-8"))


def start_offsets(rebalance_days, splits):
    """재평가 주기를 균등하게 나눈 시작일. 소수는 버리고 겹치는 날은 한 번만 쓴다."""
    return tuple(sorted({i * rebalance_days // splits for i in range(splits)}))


def short_paths(frame, scores, period, offsets):
    """신호일과 다음 체결일을 확보하지 못하는 시작일. 엔진과 같이 첫 유효 점수일부터 센다."""
    dates = frame.date[frame.date.between(*PERIODS[period])]
    first = dates[scores.alpha_score.reindex(dates.index).notna()].min()
    if pd.isna(first):
        return [], 0  # 점수가 전혀 없으면 엔진이 오류로 알린다.
    left = dates[dates >= first].nunique()
    return [i for i in offsets if i + 2 > left], left


def research_version():
    """Fingerprint the status file separately from the mandatory prep cache check."""
    version = prep.data_version()
    for name in ("status.parquet", "recoveries.parquet"):
        history = prep.OUT_DIR / name
        if history.exists():
            with history.open("rb") as handle:
                checksum = hashlib.file_digest(handle, "sha256").hexdigest()
            version = hashlib.sha256((version + name + checksum).encode()).hexdigest()[
                :12
            ]
    return version


def read_market(period, demo):
    if demo:
        return sample_market(period)
    start, end = PERIODS[period]
    frame = load_market("2014-01-01", end)
    if (
        not frame.attrs.get("data_version")
        or frame.attrs["data_version"] != prep.data_version()
    ):
        raise ValueError("원본 데이터와 전처리 버전을 확인하세요")
    history = prep.OUT_DIR / "status.parquet"
    recovery_file = prep.OUT_DIR / "recoveries.parquet"
    frame.attrs["data_version"] = research_version()
    if recovery_file.exists():
        from data.market import validate_market

        payments = pd.read_parquet(
            recovery_file, filters=[("date", "<=", pd.Timestamp(end))]
        )
        validate_market(payments)
        rates = payments["recovery_return"]
        if rates.isna().any() or not np.isfinite(rates).all() or (rates < -1).any():
            raise ValueError("회수 수익률을 확인하세요")
        frame.attrs["recoveries"] = {
            date: dict(zip(rows.code, rows.recovery_return))
            for date, rows in payments.groupby("date")
        }
    if history.exists():
        status = pd.read_parquet(history, filters=[("date", "<=", pd.Timestamp(end))])
        book = status.set_index(["date", "code"]).reindex(
            pd.MultiIndex.from_frame(frame[["date", "code"]])
        )
        for key in ("is_managed", "halted", "liquidating"):
            values = book[key].astype("boolean").array
            if key in frame:
                values = pd.Series(values, index=frame.index).fillna(frame[key]).array
            frame[key] = values
        # Unconfirmed statuses cannot authorize a trade. Preserve incompleteness below.
        frame.attrs["incomplete_status"] = bool(
            frame[["is_managed", "halted", "liquidating"]].isna().any().any()
        )
    return frame


def evaluate(spec, period, demo, pool, *, artifacts=None):
    settings = load_policy()
    offsets = start_offsets(spec.rebalance_days, settings["start_splits"])
    cfg = BacktestConfig(
        period, settings["initial_cash"], 1.5, offsets, "mock", "hold", settings["seed"]
    )
    frame = read_market(period, demo)
    if (
        not demo
        and spec.universe == "kospi"
        and frame.loc[frame.market == "KOSPI", "is_managed"].isna().all()
    ):
        return dict(
            status="INCOMPLETE",
            criteria_version=CRITERIA,
            message="코스피 관리종목 이력이 없습니다. data/processed/status.parquet을 확인하세요.",
        )
    flags = eligible_mask(frame, spec.universe)
    scores = evaluate_expression(
        spec.expression, frame, flags, neutralize=spec.neutralize
    )
    short, left = short_paths(frame, scores.where(flags), period, offsets)
    if short:
        return dict(
            status="INCOMPLETE",
            criteria_version=CRITERIA,
            message=(
                f"첫 유효 점수 이후 거래일이 {left}일뿐이라 시작일 "
                f"{', '.join(map(str, short))}거래일의 신호일과 체결일을 확보할 수 없습니다."
            ),
        )
    runs = [run_backtest(spec, frame, scores, flags, cfg, offset=i) for i in offsets]
    stress = [
        run_backtest(
            spec, frame, scores, flags, replace(cfg, cost_version="stress"), offset=i
        )
        for i in offsets
    ]
    if artifacts:
        artifacts.mkdir(parents=True, exist_ok=False)
        for run in runs + stress:
            for name in ("orders", "positions", "daily"):
                getattr(run, name).to_parquet(
                    artifacts
                    / f"{run.config.cost_version}-{run.start_offset}-{name}.parquet",
                    index=False,
                )
    warnings = sorted({msg for run in runs + stress for msg in run.warnings})
    if any(r.orders.empty or not r.orders.filled_qty.sum() for r in runs):
        warnings.append("체결 자료 부족")
    if not demo and (
        frame.attrs.get("incomplete_status", False)
        or not {"halted", "liquidating"} <= set(frame)
        or frame[["halted", "liquidating"]].isna().any().any()
    ):
        warnings.append(
            "종목별 거래 상태 이력 미확인 · data/processed/status.parquet 확인 필요"
        )
    summary = pd.DataFrame([r.summary for r in runs]).mean(numeric_only=True).to_dict()
    summary.update(
        stress_excess=float(np.mean([r.summary["net_excess"] for r in stress])),
        warnings=warnings,
        notices=sorted({msg for run in runs + stress for msg in run.notices}),
    )
    result = dict(
        config=asdict(cfg),
        policy=settings,
        data_version=frame.attrs["data_version"],
        criteria_version=CRITERIA,
        engine_version=ENGINE,
        metrics=summary,
        offsets=[r.summary for r in runs],
    )
    if period == "Test":
        return {**result, **evaluate_test(summary)}
    excess = aggregate(runs)
    net = aggregate(runs, "net_ret")
    bench = aggregate(runs, "benchmark_ret").reindex(net.index)
    annual_runs = []
    for run in runs:
        daily = run.daily.set_index("date")
        annual_runs.append(
            (1 + daily.net_ret).groupby(daily.index.year).prod()
            - (1 + daily.benchmark_ret).groupby(daily.index.year).prod()
        )
    annual = pd.concat(annual_runs, axis=1).mean(axis=1)
    before = (
        pd.concat(
            [
                r.daily.set_index("date").gross_ret
                - r.daily.set_index("date").benchmark_ret
                for r in runs
            ],
            axis=1,
        )
        .mean(axis=1)
        .dropna()
    )
    controls = np.mean(
        [
            random_controls(frame, flags, r, settings["repeats"], cfg.seed + i)
            for i, r in enumerate(runs)
        ],
        axis=0,
    )
    if not np.isfinite(controls).all():
        warnings.append("무작위 비교군 시세 또는 후보 부족")
    summary.update(diagnostics(frame, scores, excess))
    sensitivity = {}
    for expression in adjacent_windows(spec.expression):
        alternate = evaluate_expression(
            expression, frame, flags, neutralize=spec.neutralize
        )
        try:
            sensitivity[expression] = float(
                np.mean(
                    [
                        run_backtest(
                            spec, frame, alternate, flags, cfg, offset=i
                        ).summary["net_excess"]
                        for i in offsets
                    ]
                )
            )
        except ValueError:
            sensitivity[expression] = None
    summary.update(
        sensitivity=sensitivity,
        years=len(annual),
        positive_years=int((annual > 0).sum()),
        nw_t_before_cost=nw_t(before, settings["lags"]),
        **control_bounds(controls, summary["net_return"]),
        **compare_pool(excess, pool["series"]),
    )
    if not demo and any(
        item["data_version"] != result["data_version"] for item in pool["items"]
    ):
        warnings.append("공용 풀 데이터 버전 불일치")
    nav = (1 + net).cumprod()
    values = pd.DataFrame(
        dict(
            net=nav - 1,
            benchmark=(1 + bench).cumprod() - 1,
            drawdown=nav / nav.cummax().clip(lower=1) - 1,
            excess=excess,
        )
    )
    values.index = values.index.strftime("%Y-%m-%d")
    values.index.name = "date"
    return {
        **result,
        **evaluate_is(summary),
        "chart": json.loads(
            values.reset_index().to_json(orient="records", double_precision=15)
        ),
        "excess": dict(zip(excess.index.strftime("%Y-%m-%d"), excess.tolist())),
        "annual": {str(y): v for y, v in annual.items()},
        "pool_commit": pool["commit"],
    }
