"""Evaluate a checked expression over a trading-day × security matrix."""

import ast
import operator

import numpy as np
import pandas as pd

from data.market import validate_eligible, validate_market

from .parser import parse_expression


def _parts(node):
    if isinstance(node, ast.BinOp):
        return "div", [node.left, node.right]
    if isinstance(node, ast.UnaryOp):
        return "neg", [node.operand]
    return node.func.id, node.args


def normalize_expression(text):
    def serialize(node):
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, ast.Constant):
            return (
                str(int(node.value))
                if int(node.value) == node.value
                else str(node.value)
            )
        name, args = _parts(node)
        return f"{name}({','.join(map(serialize, args))})"

    return serialize(parse_expression(text).body)


def lookback(text):
    def days(node):
        if isinstance(node, (ast.Name, ast.Constant)):
            return 0
        name, args = _parts(node)
        extra = 0
        if name.startswith("ts_") or name in ("delay", "delta"):
            extra = args[-1].value - int(name.startswith("ts_"))
        return extra + max(map(days, args))

    return days(parse_expression(text).body)


def _rank(values):
    rank = values.rank(axis=1)
    n = values.count(axis=1)
    return (
        (rank - 1)
        .div((n - 1).replace(0, np.nan), axis=0)
        .fillna(0.5)
        .where(values.notna())
    )


def _resid(y, regressors, mask):
    """날짜마다 상수항을 넣은 최소제곱 회귀를 한 번 하고 잔차(실제 - 추정)를 돌려준다.

    대상 종목 중 네 값이 모두 있는 종목만 회귀에 쓴다. 나머지는 결측이다.
    """
    x = np.stack([np.ones(y.shape), *(r.to_numpy(dtype=float) for r in regressors)], axis=-1)
    actual = y.to_numpy(dtype=float)
    valid = mask.to_numpy() & np.isfinite(actual) & np.isfinite(x).all(axis=-1)
    out = np.full(y.shape, np.nan)
    for day, use in enumerate(valid):
        if use.sum() <= x.shape[-1]:  # 자유도가 없으면 잔차에 뜻이 없다.
            continue
        a, b = x[day, use], actual[day, use]
        # 열 크기를 맞추지 않으면 원 단위 값 옆의 상수항을 lstsq가 버린다.
        size = np.linalg.norm(a, axis=0)
        a = a / np.where(size > 0, size, 1)
        out[day, use] = b - a @ np.linalg.lstsq(a, b, rcond=None)[0]
    return pd.DataFrame(out, index=y.index, columns=y.columns)


def evaluate_expression(text, market, eligible, *, neutralize="none"):
    tree = parse_expression(text)
    validate_market(market)
    validate_eligible(market, eligible)
    return ScoreGrid(market, eligible).evaluate(tree, neutralize)


class ScoreGrid:
    """Shared date/security coordinates for multiple formulas on one market."""

    def __init__(self, market, eligible):
        self.market = market
        self.eligible = eligible
        keys = pd.MultiIndex.from_frame(market[["date", "code"]])
        self.mask = (
            pd.Series(eligible.to_numpy(dtype=bool), index=keys)
            .unstack()
            .fillna(False)
            .astype(bool)
        )
        self.coordinates = (
            self.mask.index.get_indexer(market.date),
            self.mask.columns.get_indexer(market.code),
        )
        self.buckets = None

    def matrix(self, values):
        data = np.full(self.mask.shape, np.nan)
        data[self.coordinates] = values.to_numpy(dtype=float)
        return pd.DataFrame(data, index=self.mask.index, columns=self.mask.columns)

    def evaluate(self, tree, neutralize):
        if neutralize not in ("none", "size"):
            raise ValueError("중립화 설정 오류")
        if neutralize == "size" and self.buckets is None:
            pct = self.market.mcap.where(self.eligible).groupby(self.market.date).rank(pct=True)
            self.buckets = np.ceil(pct * 5)
        return _score(tree, self, neutralize)


def _score(tree, grid, neutralize):
    market, mask = grid.market, grid.mask

    def wide(value):
        if isinstance(value, pd.DataFrame):
            return value
        return pd.DataFrame(float(value), index=mask.index, columns=mask.columns)

    def visit(node):
        if isinstance(node, ast.Name):
            return (
                grid.matrix(market[node.id])
                .replace([np.inf, -np.inf], np.nan)
            )
        if isinstance(node, ast.Constant):
            return node.value
        name, args = _parts(node)
        x = wide(visit(args[0]))
        if name in ("delay", "delta"):
            prev = x.shift(args[1].value)
            result = prev if name == "delay" else x - prev
        elif name.startswith("ts_"):
            n = args[-1].value
            window = x.rolling(n)
            if name == "ts_corr":
                result = window.corr(wide(visit(args[1])))
            elif name == "ts_rank":
                result = (window.rank() - 1) / (n - 1)
            elif name == "ts_std":
                result = window.std(ddof=0)
            else:
                result = {
                    "ts_mean": window.mean,
                    "ts_min": window.min,
                    "ts_max": window.max,
                }[name]()
        elif name in ("rank", "zscore"):
            x = x.where(mask)
            result = (
                _rank(x)
                if name == "rank"
                else x.sub(x.mean(axis=1), axis=0).div(
                    x.std(axis=1, ddof=0).replace(0, np.nan), axis=0
                )
            )
        elif name == "resid":
            result = _resid(x, [wide(visit(a)) for a in args[1:]], mask)
        elif name in ("neg", "abs", "log"):
            result = {
                "neg": operator.neg,
                "abs": abs,
                "log": lambda a: np.log(a.where(a > 0)),
            }[name](x)
        elif name == "where":
            result = (
                wide(visit(args[1]))
                .where(x.eq(1), wide(visit(args[2])))
                .where(x.notna())
            )
        else:
            y = wide(visit(args[1]))
            if name in ("gt", "lt"):
                return (
                    (x > y if name == "gt" else x < y)
                    .astype(float)
                    .where(x.notna() & y.notna())
                )
            result = {
                "add": operator.add,
                "sub": operator.sub,
                "mul": operator.mul,
                "div": operator.truediv,
            }[name](x, y)
        return result.replace([np.inf, -np.inf], np.nan)

    try:
        matrix = visit(tree.body).where(mask)
    finally:
        # Break the recursive closure that otherwise retains the full market.
        visit = None
    values = matrix.to_numpy()[grid.coordinates]
    score = pd.Series(values, index=market.index, dtype=float)
    if neutralize == "size":
        groups = score.groupby([market.date, grid.buckets])
        score = (
            ((groups.rank() - 1) / (groups.transform("count") - 1))
            .fillna(0.5)
            .where(score.notna() & grid.buckets.notna())
        )
    return market[["date", "code"]].assign(alpha_score=score)


def adjacent_windows(text):
    """Change only the first lookback, retaining valid operator bounds."""
    tree = parse_expression(text)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = node.func.id
        if name.startswith("ts_") or name in ("delta", "delay"):
            minimum = 2 if name.startswith("ts_") else 1
            n = node.args[-1].value
            for trial in (n - 1, n + 1):
                if minimum <= trial <= 252:
                    node.args[-1] = ast.Constant(trial)
                    yield ast.unparse(tree)
            return
