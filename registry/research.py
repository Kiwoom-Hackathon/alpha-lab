"""Local evaluation. Never return Test metrics across the UI boundary."""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from pathlib import Path

import numpy as np
import pandas as pd

from backtest.engine import (
    ENGINE,
    PERIODS,
    PreparedMarket,
    eligible_mask,
    simulate_path,
)
from backtest.metrics import aggregate, control_bounds, diagnostics, random_controls
from contracts import BacktestConfig
from data import prep, reports
from data.market import load_market
from expr import parse_expression, report_fields
from expr.evaluator import ScoreGrid, adjacent_windows

from .gates import CRITERIA, compare_pool, evaluate_is, evaluate_test, nw_t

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


def reports_version(expression):
    """사업보고서 필드를 쓰는 수식에만 그 자료의 버전을 붙인다. 나머지 전략의 버전은 그대로다."""
    return reports.version() if report_fields(expression) else None


def read_market(period):
    _, end = PERIODS[period]
    # Exclude unused descriptive strings and raw prices from the resident snapshot.
    extra = ["market", "sec_type", "stock_kind", "raw_open", "raw_close", "base_price", "adj_factor", "traded", "open_tradable", "is_spac", "is_managed", "adj_unverified"]
    frame = load_market("2014-01-01", end, columns=prep.FIELDS + extra)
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


def _market_key():
    files = []
    for path in sorted(prep.OUT_DIR.glob("*.parquet")) + [prep.OUT_DIR / "meta.json"]:
        if path.exists():
            st = path.stat()
            files.append((path, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns))
    return research_version(), tuple(files)


class MarketCache:
    """One IS snapshot and one universe. Owned by the serialized dashboard worker."""

    def __init__(self):
        self.clear()

    def clear(self):
        self.key = self.frame = self.universe = None
        self.prepared = self.grid = self.controls = None

    def load(self, period):
        if period != "IS":
            self.clear()
            return read_market(period)
        key = _market_key()
        if self.key != key:
            self.clear()
            frame = read_market(period)
            if key != _market_key() or frame.attrs["data_version"] != key[0]:
                raise ValueError("시세 데이터가 변경되었습니다. 다시 실행하세요.")
            self.frame, self.key = frame, key
        return self.frame

    def prepare(self, frame, universe, period):
        if self.universe != universe or self.prepared is None or self.prepared.market is not frame:
            self.prepared = self.grid = self.controls = None
            flags = eligible_mask(frame, universe)
            self.prepared = PreparedMarket(frame, flags, period)
            self.grid = ScoreGrid(frame, flags)
            self.universe = universe
        return self.prepared, self.grid

    def control_matrices(self):
        if self.controls is None:
            self.controls = (
                self.grid.matrix(self.grid.market.ret),
                self.grid.matrix(self.grid.eligible),
            )
        return self.controls


def evaluate(spec, period, pool, *, artifacts=None, on_progress=None, cache=None, workers=2):
    settings = load_policy()
    offsets = start_offsets(spec.rebalance_days, settings["start_splits"])
    cfg = BacktestConfig(
        period, settings["initial_cash"], 1.5, offsets, "mock", "hold", settings["seed"]
    )
    uses_reports = bool(report_fields(spec.expression))
    if uses_reports and spec.universe != "kosdaq":
        return dict(
            status="INCOMPLETE",
            criteria_version=CRITERIA,
            message="사업보고서 필드는 코스닥 기업 자료만 있습니다. 대상을 코스닥으로 정하세요.",
        )
    reports_hash = reports_version(spec.expression)
    variants = list(adjacent_windows(spec.expression)) if period == "IS" else []
    count = len(offsets)
    # Count completed operations, not elapsed time. Test skips IS diagnostics.
    total = 3 + 2 * count  # load, score, two sets of runs, summary
    if period == "IS":
        total += count + 2 + len(variants) * count  # controls, diagnostics, sensitivity, final checks

    def report(done, stage):
        if on_progress is not None:
            on_progress(dict(stage=stage, done=done, total=total))

    report(0, "시장 데이터 불러오는 중")
    if cache is None:
        cache = MarketCache()
        frame = read_market(period)
    else:
        frame = cache.load(period)
        if period != "IS":
            cache = MarketCache()
    if (
        spec.universe == "kospi"
        and frame.loc[frame.market == "KOSPI", "is_managed"].isna().all()
    ):
        return dict(
            status="INCOMPLETE",
            criteria_version=CRITERIA,
            message="코스피 관리종목 이력이 없습니다. data/processed/status.parquet을 확인하세요.",
        )
    if uses_reports:
        reports.attach(frame)
        if reports_version(spec.expression) != reports_hash:
            raise ValueError("사업보고서 자료가 변경되었습니다. 다시 실행하세요.")
    report(1, "종목 선별 및 점수 계산")
    prepared, grid = cache.prepare(frame, spec.universe, period)
    flags = prepared.eligible
    scores = grid.evaluate(parse_expression(spec.expression), spec.neutralize)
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
    scored = prepared.with_scores(scores)

    def simulate(config, label, start):
        results = []
        for i, offset in enumerate(offsets):
            report(start + i, f"{label} · 시작일 {i + 1}/{count}")
            results.append(simulate_path(spec, prepared, scored, config, offset=offset))
        return results

    runs = simulate(cfg, "기본 백테스트", 2)
    stress = simulate(replace(cfg, cost_version="stress"), "거래비용 스트레스 테스트", 2 + count)
    report(2 + 2 * count, "실행 기록 저장 및 결과 집계")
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
    if (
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
    if uses_reports:
        result["reports_version"] = reports_hash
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
    matrices = cache.control_matrices()

    def control(i):
        return random_controls(frame, flags, runs[i], settings["repeats"], cfg.seed + i,
                               matrices=matrices)

    # Each path owns its RNG. Consume results in offset order for exact reductions.
    samples = []
    with ThreadPoolExecutor(max_workers=min(workers, count)) as executor:
        pending = [executor.submit(control, i) for i in range(count)]
        for i, future in enumerate(pending):
            report(3 + 2 * count + i, f"무작위 비교군 계산 · 시작일 {i + 1}/{count}")
            samples.append(future.result())
    controls = np.mean(samples, axis=0)
    report(3 + 3 * count, "성과 지표 계산")
    if not np.isfinite(controls).all():
        warnings.append("무작위 비교군 시세 또는 후보 부족")
    summary.update(diagnostics(frame, scores, excess))
    sensitivity = {}
    for j, expression in enumerate(variants):
        start = 4 + 3 * count + j * count
        label = f"기간 민감도 검사 {j + 1}/{len(variants)}"
        report(start, label)
        alternate = grid.evaluate(parse_expression(expression), spec.neutralize)
        try:
            variant = prepared.with_scores(alternate)
            returns = []
            for i, offset in enumerate(offsets):
                report(start + i, f"{label} · 시작일 {i + 1}/{count}")
                run = simulate_path(spec, prepared, variant, cfg, offset=offset)
                returns.append(run.summary["net_excess"])
            sensitivity[expression] = float(np.mean(returns))
        except ValueError:
            sensitivity[expression] = None
    report(total - 1, "알파풀 상관 분석 및 최종 판정")
    comparison = compare_pool(excess, pool["series"])
    if pool["series"] is None and pool.get("pending_series"):
        comparison = compare_pool(excess, pool["pending_series"])
        comparison["pool_checked"] = False
        warnings.append("공용 풀 동기화 필요 · 내 등록 대기 후보만 비교함")
    summary.update(
        sensitivity=sensitivity,
        years=len(annual),
        positive_years=int((annual > 0).sum()),
        nw_t_before_cost=nw_t(before, settings["lags"]),
        **control_bounds(controls, summary["net_return"]),
        **comparison,
    )
    if any(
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
