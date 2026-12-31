"""Long-only, next-open research simulation. No order routing."""

import math
from dataclasses import dataclass
import numpy as np
import pandas as pd

from contracts import BacktestResult
from data.market import validate_market, validate_eligible, validate_scores
from .metrics import summarize, trade_dependence

PERIODS = {"IS": ("2015-01-01", "2021-12-31"), "Test": ("2022-01-01", "2024-12-31")}
COSTS = {"mock": (0.0035, 0.0005), "live": (0.00015, 0.0005), "stress": (0.0035, 0.005)}
ENGINE = "4"
# 일반 기업의 주식. 리츠, 인프라·선박·투자회사와 ETF 등은 KRX 증권 종류가 다르다.
COMPANY_STOCKS = ("주권", "외국주권", "주식예탁증권")


def eligible_mask(market, universe, status_history=None):
    m = market
    if status_history is not None:
        m = market.copy()
        statuses = status_history.set_index(["date", "code"]).reindex(
            pd.MultiIndex.from_frame(m[["date", "code"]])
        )
        for c in ("is_managed", "halted", "liquidating"):
            m[c] = statuses[c].array
    m = m.copy(deep=False)
    m.attrs = {}  # pandas deep-copies attrs on every operation
    median = m.groupby("code").value.transform(lambda s: s.rolling(60).median())
    company = (
        m.stock_kind.isin(["보통주", "보통주권", "보통"])
        & m.sec_type.isin(COMPANY_STOCKS)
        & ~m.is_spac.fillna(True).astype(bool)
    )
    # 우선주와 투자회사가 200위 자리를 차지하지 않게 일반 기업의 보통주끼리 순위를 매긴다.
    rank = m.mcap.where(company).groupby(m.date).rank(method="first", ascending=False)
    selected = {
        "all": True,
        "kospi": m.market == "KOSPI",
        "kosdaq": m.market == "KOSDAQ",
        "large": rank <= 200,
        "mid_small": rank > 200,
    }[universe]
    active = ~m.halted.fillna(True) if "halted" in m else m.traded
    return (
        (
            active
            & ~m.is_managed.fillna(True)
            & company
            & selected
            & (median >= 1e9)
        )
        .fillna(False)
        .astype(bool)
    )


def select_targets(ranking, held, blocked, count, buffer):
    keep = [c for c in ranking[: int(count * buffer)] if c in held]
    new = [c for c in ranking if c not in held and c not in blocked]
    return (keep + new)[:count]


def price_limit(day):
    return 0.15 if pd.Timestamp(day) < pd.Timestamp("2015-06-15") else 0.30


def tick_size(price, day, market):
    """호가 단위. 2023-01-25에 두 시장이 같은 새 단위로 바뀌었다."""
    if pd.Timestamp(day) >= pd.Timestamp("2023-01-25"):
        steps = ((2000, 1), (5000, 5), (20000, 10), (50000, 50), (200000, 100), (500000, 500))
        top = 1000
    elif market == "KOSDAQ":
        steps, top = ((1000, 1), (5000, 5), (10000, 10), (50000, 50)), 100
    else:
        steps = ((1000, 1), (5000, 5), (10000, 10), (50000, 50), (100000, 100), (500000, 500))
        top = 1000
    return next((tick for bound, tick in steps if price < bound), top)


def limit_prices(base, day, market):
    """(하한가, 상한가). 변동폭과 가격을 호가 단위에 맞추므로 폭이 30%보다 좁을 수 있다."""
    tick = tick_size(base, day, market)
    width = math.floor(base * price_limit(day) / tick + 1e-9) * tick
    low, high = base - width, base + width
    low_tick, high_tick = (tick_size(p, day, market) for p in (low, high))
    return (
        math.ceil(low / low_tick - 1e-9) * low_tick,
        math.floor(high / high_tick + 1e-9) * high_tick,
    )


def trade(price, qty, side, costs, exempt=False):
    rate, slip = COSTS[costs]
    buy = side == "buy"
    fill = price * (1 + slip if buy else 1 - slip)
    fee = qty * fill * rate
    tax = 0 if buy or exempt else qty * fill * 0.002
    return (-1 if buy else 1) * qty * fill - fee - tax, fill, fee, tax


@dataclass
class TradingDay:
    date: pd.Timestamp
    table: pd.DataFrame
    positions: np.ndarray
    benchmark: float
    unverified: set


class PreparedMarket:
    """Read-only daily inputs shared within one evaluation, never across requests."""

    def __init__(self, market, eligible, period):
        validate_market(market)
        validate_eligible(market, eligible)
        self.market, self.eligible, self.period = market, eligible, period
        columns = "date code value adj_factor ret raw_open raw_close base_price market sec_type open_tradable traded halted liquidating is_managed adj_unverified".split()
        m = market[[c for c in columns if c in market]].copy(deep=False)
        m.attrs = {}
        m["allowed"] = eligible
        m["position"] = np.arange(len(m))
        m = m.sort_values(["date", "code"])
        groups = m.groupby("code")
        m["heat"] = m.value / groups.value.transform(
            lambda s: s.shift().rolling(20).mean()
        )
        m["factor"] = m.adj_factor / groups.adj_factor.shift()
        m["bench"] = m.ret.where(groups.allowed.shift().eq(True))
        m = m[m.date.between(*PERIODS[period])]
        self.unknown = m.reindex(columns=["halted", "liquidating", "is_managed"]).isna().any().any()
        self.days = []
        for date, rows in m.groupby("date", sort=True):
            table = rows.set_index("code")
            unverified = set()
            if "adj_unverified" in table:
                unverified = {
                    code.split("_")[0]
                    for code in table.index[table.adj_unverified.fillna(False)]
                }
            positions = table.pop("position").to_numpy()
            benchmark = table.pop("bench").mean()
            self.days.append(TradingDay(date, table, positions, benchmark, unverified))

    def with_scores(self, scores):
        validate_scores(self.market, scores)
        values = scores.alpha_score.where(self.eligible).to_numpy()
        valid = pd.notna(values)
        for i, day in enumerate(self.days):
            if valid[day.positions].any():
                return self.days[i:], values
        raise ValueError("평가 구간에 유효한 점수가 없습니다")


def run_backtest(spec, market, scores, eligible, config, *, offset=None):
    prepared = PreparedMarket(market, eligible, config.period)
    return simulate_path(spec, prepared, prepared.with_scores(scores), config, offset=offset)


def simulate_path(spec, prepared, scored, config, *, offset=None):
    if spec.unsupported or config.order_policy != "hold" or prepared.period != config.period:
        raise ValueError("미지원 전략 또는 주문 정책")
    offset = config.start_offsets[0] if offset is None else offset
    if offset not in config.start_offsets or offset >= spec.rebalance_days:
        raise ValueError("시작일 설정 오류")
    market = prepared.market
    days, values = scored
    cash = prior = float(config.initial_cash)
    held, marks, pending = {}, {}, set()
    target, signal = None, None
    warnings, orders, positions, daily = set(), [], [], []
    notices = set()
    written_off = set()
    recoveries = market.attrs.get("recoveries", {})
    if prepared.unknown:
        warnings.add("거래정지·정리매매·관리종목 이력 미확인")
    for i, day in enumerate(days):
        if i < offset:
            continue
        date, table, unverified = day.date, day.table, day.unverified
        factor = table.factor.to_numpy()
        traded = table.traded.to_numpy()
        halted = table.halted.to_numpy() if "halted" in table else None
        closes = table.raw_close.to_numpy()
        released = 0
        if target is not None:
            released = len(written_off)
            written_off.clear()
        for c in list(held):
            if c not in table.index:
                # The old internal code ended. Never join a replacement code or fake a sale.
                recovery = recoveries.get(date, {}).get(c)
                quantity = held.pop(c)
                pending.discard(c)
                if recovery is not None and c in marks:
                    cash += quantity * marks[c] * (1 + recovery)
                    treatment = "확인 회수액 반영"
                else:
                    treatment = "전액 손실"
                notices.add(f"{date:%Y-%m-%d} {c} 이력 단절 · {treatment}")
                marks.pop(c, None)
                written_off.add(c)
                continue
            if c.split("_")[0] in unverified:
                warnings.add("확인되지 않은 권리 조정")
            pos = table.index.get_loc(c)
            ratio = factor[pos]
            if pd.isna(ratio) or not np.isfinite(ratio) or ratio <= 0:
                warnings.add("확인되지 않은 권리 조정")
            elif ratio != 1 and not np.isclose(ratio, 1):
                adjusted = held[c] * ratio
                if not math.isclose(adjusted, round(adjusted), abs_tol=1e-6):
                    notices.add("1주 미만 단주 반올림")
                held[c] = int(round(adjusted))
                if not held[c]:
                    del held[c]
                    pending.discard(c)
            if not traded[pos] or (
                halted is not None and pd.notna(halted[pos]) and halted[pos]
            ):
                notices.add("보유 종목 거래 중단")
        turnover = friction = 0.0
        buys = []
        if target is not None:
            pending = set(held) - set(target)
            buys = [c for c in target if c not in held]
        budget = 0
        for side, codes in (("sell", sorted(pending)), ("buy", buys)):
            if side == "buy" and codes:
                budget = cash / max(len(codes), config.target_count - len(held), 1)
            for c in codes:
                row = table.loc[c] if c in table.index else None
                reason = ""
                if (
                    row is None
                    or not row.open_tradable
                    or not row.raw_open > 0
                    or pd.isna(row.get("halted", False))
                    or row.get("halted", False)
                ):
                    reason = "시가 없음 또는 거래정지"
                elif side == "buy" and (
                    pd.isna(row.get("liquidating", False))
                    or row.get("liquidating", False)
                ):
                    reason = "정리매매"
                # 신호일 장 마감 뒤 지정된 종목. 체결일 값은 개장 전에 알 수 있다.
                elif side == "buy" and (
                    pd.isna(row.get("is_managed", False))
                    or row.get("is_managed", False)
                ):
                    reason = "관리종목"
                elif not row.base_price > 0:
                    reason = "기준가 누락"
                else:
                    low, high = limit_prices(row.base_price, date, row.market)
                    if row.raw_open >= high if side == "buy" else row.raw_open <= low:
                        reason = "가격제한폭"
                qty = held[c] if side == "sell" else 0
                if not reason and side == "buy":
                    unit = -trade(row.raw_open, 1, side, config.cost_version)[0]
                    qty = (
                        int(min(budget, cash) / unit)
                        if len(held) < config.target_count
                        else 0
                    )
                    if not qty:
                        reason = "현금 또는 편입 여유 부족"
                filled = 0 if reason else qty
                price = fee = tax = 0.0
                if filled:
                    delta, price, fee, tax = trade(
                        row.raw_open,
                        qty,
                        side,
                        config.cost_version,
                        row.sec_type in ("ETF", "ETN"),
                    )
                    cash += delta
                    friction += abs(price - row.raw_open) * qty + fee + tax
                    turnover += qty * price
                    if side == "sell":
                        del held[c]
                        pending.discard(c)
                    else:
                        held[c] = qty
                orders.append(
                    (signal, date, c, side, qty, filled, price, fee, tax, reason)
                )
        total = 0.0
        for c, q in held.items():
            close = closes[table.index.get_loc(c)] if c in table.index else 0
            if close > 0:
                marks[c] = close
            else:
                warnings.add("종가 누락")
            mark = marks.get(c, 0.0)
            total += mark * q
            positions.append((date, c, q, mark, mark * q))
        nav = cash + total
        if nav <= 0:
            raise ValueError("순자산 손실")
        net = nav / prior - 1
        benchmark = day.benchmark
        if pd.isna(benchmark):
            warnings.add("벤치마크 자료 부족")
        daily.append(
            (
                date,
                cash,
                total,
                nav,
                net + friction / prior,
                net,
                benchmark,
                net - benchmark,
                turnover / prior,
                released,
            )
        )
        prior = nav
        target = None
        if (i - offset) % spec.rebalance_days == 0:
            score = pd.Series(values[day.positions], index=table.index)
            ranked = score.dropna().sort_values(ascending=False, kind="stable")
            hot = table.loc[table.allowed, "heat"].dropna()
            blocked = set(hot.nlargest(math.ceil(0.1 * len(hot))).index)
            if "liquidating" in table:
                blocked.update(table.index[table.liquidating.fillna(True)])
            target = select_targets(
                list(ranked.index),
                held,
                blocked,
                config.target_count,
                config.buffer_ratio,
            )
            # Vacated slots are replaced at this rebalance, not on the loss day.
            signal = date
    if not daily:
        raise ValueError("시작일 이후 시세 없음")
    d = pd.DataFrame(
        daily,
        columns="date cash holdings_value nav gross_ret net_ret benchmark_ret excess_ret turnover released".split(),
    )
    o = pd.DataFrame(
        orders,
        columns="signal_date trade_date code side requested_qty filled_qty fill_price fee tax reason".split(),
    )
    p = pd.DataFrame(positions, columns="date code qty mark_price value".split())
    stats = summarize(d.net_ret)
    stats.update(
        net_excess=stats["net_return"] - ((1 + d.benchmark_ret).prod() - 1),
        turnover=d.turnover.mean(),
        top5_gain_share=trade_dependence(o),
        mdd_gap=abs(stats["mdd"]) - abs(summarize(d.benchmark_ret)["mdd"]),
    )
    return BacktestResult(
        config,
        market.attrs.get("data_version"),
        ENGINE,
        offset,
        d.date.iloc[0].date(),
        d.date.iloc[-1].date(),
        o,
        d,
        p,
        stats,
        tuple(sorted(warnings)),
        tuple(sorted(notices)),
    )
