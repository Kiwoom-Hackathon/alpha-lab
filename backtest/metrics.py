import numpy as np
import pandas as pd


def summarize(returns):
    nav = (1 + returns).cumprod()
    windows = (returns + 1).rolling(9).apply(np.prod, raw=True) - 1
    return dict(
        net_return=float(nav.iloc[-1] - 1),
        annualized=float(nav.iloc[-1] ** (252 / len(nav)) - 1),
        mdd=float((nav / nav.cummax().clip(lower=1) - 1).min()),
        nine_day_median=float(windows.median()) if len(nav) >= 9 else None,
        nine_day_positive=float((windows.dropna() > 0).mean())
        if len(nav) >= 9
        else None,
        nine_day_p05=float(windows.quantile(0.05)) if len(nav) >= 9 else None,
    )


def aggregate(results, field="excess_ret"):
    """One observation per day, ignoring missing offsets but retaining zero returns."""
    return (
        pd.concat([r.daily.set_index("date")[field] for r in results], axis=1)
        .mean(axis=1)
        .dropna()
    )


def random_controls(market, eligible, run, repeats, seed, *, matrices=None):
    """Match actual entry dates, number of slots and replacements in a random cohort.

    Equal-weight daily basket returns, charging the reference path's daily friction.
    A comparison statistic, not simulated cash/order ledgers for these portfolios.
    """
    rng = np.random.default_rng(seed)
    if matrices is None:
        prices = market.pivot(index="date", columns="code", values="ret")
        candidates = market.assign(ok=eligible).pivot(index="date", columns="code", values="ok")
    else:
        prices, candidates = matrices
    orders = run.orders.query("filled_qty > 0")
    events = {day: trades for day, trades in orders.groupby("trade_date")}
    picks = np.empty((repeats, 0), dtype=int)
    # Rows A and B share draws, exits and costs. Frozen slots cannot lose twice.
    wealth = np.ones((2, repeats))
    frozen = np.zeros_like(picks, dtype=bool)
    daily = run.daily
    returns = prices.reindex(daily.date).to_numpy(float)
    absent = candidates.reindex(daily.date).isna().to_numpy()
    recoveries = market.attrs.get("recoveries", {})
    for i, row in enumerate(daily.itertuples()):
        trades = events.get(row.date)
        buys = int((trades.side == "buy").sum()) if trades is not None else 0
        sells = (len(trades) - buys if trades is not None else 0) + getattr(
            row, "released", 0
        )
        if sells:
            order = rng.permuted(
                np.broadcast_to(np.arange(picks.shape[1]), picks.shape), axis=1
            )[:, sells:]
            picks = np.take_along_axis(picks, order, axis=1)
            frozen = np.take_along_axis(frozen, order, axis=1)
        if buys:
            pool = np.flatnonzero(
                candidates.loc[trades.signal_date.max()].eq(True).to_numpy()
            )
            if len(pool) < picks.shape[1] + buys:
                return np.full_like(wealth, np.nan)
            for _ in range(buys):
                draw = rng.choice(pool, repeats)
                duplicate = (draw[:, None] == picks).any(axis=1)
                while duplicate.any():
                    draw[duplicate] = rng.choice(pool, int(duplicate.sum()))
                    duplicate = (draw[:, None] == picks).any(axis=1)
                picks = np.column_stack((picks, draw))
            frozen = np.pad(frozen, ((0, 0), (0, buys)))
        if picks.size:
            broken = absent[i, picks] & ~frozen
            frozen |= broken
            basket = np.where(frozen, 0.0, returns[i, picks])
            for code, recovery in recoveries.get(row.date, {}).items():
                if code in prices.columns:
                    known = broken & (picks == prices.columns.get_loc(code))
                    basket[known] = recovery
                    broken[known] = False
            base = 1 + basket.mean(axis=1) - (row.gross_ret - row.net_ret)
            wealth[0] *= np.maximum(base, 0)
            wealth[1] *= np.maximum(base - broken.mean(axis=1), 0)
    return wealth - 1


def control_bounds(controls, net_return):
    """Compare against price retention (A) and total loss (B), never drop draws."""
    retained, lost = controls
    n = len(retained)
    valid = np.isfinite(retained) & np.isfinite(lost)
    missing = int((~valid).sum())
    a = int((valid & (retained < net_return)).sum()) / n
    b = int((valid & (lost < net_return)).sum()) / n
    return dict(
        random_percentile=a if not missing and a == b else None,
        random_lower=a,
        random_upper=b,
        random_affected=int((valid & (retained != lost)).sum()),
        random_missing=missing,
        random_total=n,
    )


def trade_dependence(orders):
    """Fraction of realized positive round-trip P&L attributable to the top five exits."""
    entries = {}
    gains = []
    for t in orders.itertuples():
        if t.filled_qty <= 0:
            continue
        amount = t.filled_qty * t.fill_price
        if t.side == "buy":
            entries[t.code] = amount + t.fee
        elif t.code in entries:
            gains.append(max(0.0, amount - t.fee - t.tax - entries.pop(t.code)))
    return sum(sorted(gains, reverse=True)[:5]) / sum(gains) if sum(gains) > 0 else None


def diagnostics(market, scores, excess):
    """IS-only forward returns are used here after signals and trades are finalized."""

    def ratio(s):
        return float(s.mean() / s.std()) if len(s) > 1 and s.std() > 0 else None

    def daily_corr(x, y):
        valid = x.notna() & y.notna()
        x = x.where(valid)
        y = y.where(valid)
        dx = x.sub(x.mean(axis=1), axis=0)
        dy = y.sub(y.mean(axis=1), axis=0)
        denom = ((dx**2).sum(axis=1) * (dy**2).sum(axis=1)) ** 0.5
        return ((dx * dy).sum(axis=1) / denom.replace(0, np.nan)).dropna()

    ret = (
        market.pivot(index="date", columns="code", values="ret")
        .reindex(excess.index)
        .shift(-1)
    )
    score = scores.pivot(index="date", columns="code", values="alpha_score").reindex(
        excess.index
    )
    ic = daily_corr(score, ret)
    rank = daily_corr(score.rank(axis=1), ret.rank(axis=1))
    ir = ratio(excess)
    return dict(
        ir=ir * 252**0.5 if ir is not None else None,
        ic=float(ic.mean()) if len(ic) else None,
        icir=ratio(ic),
        rank_ic=float(rank.mean()) if len(rank) else None,
    )
