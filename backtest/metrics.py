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


def random_controls(market, eligible, run, repeats, seed):
    """Match actual entry dates, number of slots and replacements in a random cohort.

    Equal-weight daily basket returns, charging the reference path's daily friction.
    A comparison statistic, not simulated cash/order ledgers for these portfolios.
    """
    rng = np.random.default_rng(seed)
    prices = market.pivot(index="date", columns="code", values="ret")
    candidates = market.assign(ok=eligible).pivot(
        index="date", columns="code", values="ok"
    )
    orders = run.orders.query("filled_qty > 0")
    events = {day: trades for day, trades in orders.groupby("trade_date")}
    picks = np.empty((repeats, 0), dtype=int)
    wealth = np.ones(repeats)
    daily = run.daily
    returns = prices.reindex(daily.date).to_numpy(float)
    for i, row in enumerate(daily.itertuples()):
        trades = events.get(row.date)
        if trades is not None:
            buys = int((trades.side == "buy").sum())
            sells = len(trades) - buys
            if sells:
                picks = rng.permuted(picks, axis=1)[:, sells:]
            if buys:
                pool = np.flatnonzero(
                    candidates.loc[trades.signal_date.max()].eq(True).to_numpy()
                )
                if len(pool) < picks.shape[1] + buys:
                    raise ValueError("무작위 비교군 종목 부족")
                for _ in range(buys):
                    draw = rng.choice(pool, repeats)
                    duplicate = (draw[:, None] == picks).any(axis=1)
                    while duplicate.any():
                        draw[duplicate] = rng.choice(pool, int(duplicate.sum()))
                        duplicate = (draw[:, None] == picks).any(axis=1)
                    picks = np.column_stack((picks, draw))
        if picks.size:
            basket = returns[i, picks]
            if not np.isfinite(basket).all():
                raise ValueError("무작위 비교군 수익률 누락")
            wealth *= 1 + basket.mean(axis=1) - (row.gross_ret - row.net_ret)
    return wealth - 1
