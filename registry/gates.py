"""Versioned rules. An unavailable measurement must never count as a pass."""

import math
import numpy as np
import pandas as pd

CRITERIA = "4"


def nw_t(series, lags):
    x = np.asarray(series, dtype=float)
    n = len(x)
    if not (0 <= lags < n and n > 1 and np.isfinite(x).all()):
        return None
    residual = x - x.mean()
    variance = residual @ residual
    for k in range(1, lags + 1):
        variance += 2 * (1 - k / (lags + 1)) * (residual[k:] @ residual[:-k])
    return float(x.mean() * n / math.sqrt(variance)) if variance > 0 else None


def peer_correlations(series, peers):
    result = {}
    for key, other in peers.items():
        pair = pd.concat([series, other], axis=1, join="inner").dropna()
        corr = None
        if len(pair) >= 252 and pair.index.is_unique and (pair.nunique() > 1).all():
            value = pair.iloc[:, 0].corr(pair.iloc[:, 1])
            if math.isfinite(value):
                corr = float(value)
        result[key] = {"days": len(pair), "corr": corr}
    return result


def compare_pool(series, peers):
    if peers is None:
        return {"peer_corr": None, "peers": {}, "pool_checked": False}
    pairs = peer_correlations(series, peers)
    valid = {k: v["corr"] for k, v in pairs.items() if v["corr"] is not None}
    best = max(valid, key=valid.get, default=None)
    return dict(peers=pairs, peer_corr=valid.get(best), closest=best, pool_checked=True)


def _check(metrics, is_run):
    years = metrics.get("years", 7)
    rules = {
        "net_excess": ("> 0", lambda x: x > 0),
        "stress_excess": ("> 0", lambda x: x > 0),
        "mdd_gap": (
            "≤ 0.10",
            lambda x: x <= 0.1 or math.isclose(x, 0.1, abs_tol=1e-12, rel_tol=0),
        ),
    }
    if is_run:
        minimum = math.ceil(2 * years / 3)
        rules.update(
            random_percentile=("> 0.95", lambda x: x > 0.95),
            nw_t_before_cost=("≥ 1.65", lambda x: x >= 1.65),
            positive_years=(
                f"≥ {minimum}/{years}",
                lambda x: x >= minimum and years > 0,
            ),
            peer_corr=("< 0.70", lambda x: x < 0.7),
        )
    checks = {}
    for key, (rule, judge) in rules.items():
        x = metrics.get(key)
        status = (
            "INCOMPLETE"
            if x is None or not math.isfinite(x)
            else ("PASS" if judge(x) else "FAIL")
        )
        if key == "random_percentile" and "random_lower" in metrics:
            if metrics.get("random_missing"):
                status = "INCOMPLETE"
            elif judge(metrics["random_lower"]):
                status = "PASS"
            elif not judge(metrics["random_upper"]):
                status = "FAIL"
            else:
                status = "INCOMPLETE"
        if key == "peer_corr" and metrics.get("pool_checked"):
            if not metrics["peers"]:
                status = "PASS"
            elif status != "FAIL" and any(
                v["corr"] is None for v in metrics["peers"].values()
            ):
                status = "INCOMPLETE"
        checks[key] = {"rule": rule, "value": x, "status": status}
    states = [v["status"] for v in checks.values()]
    status = (
        "FAIL"
        if "FAIL" in states
        else "INCOMPLETE"
        if "INCOMPLETE" in states
        else "PASS"
    )
    if metrics.get("warnings"):
        status = "INCOMPLETE"
    return dict(status=status, checks=checks)


def evaluate_is(metrics):
    return _check(metrics, True)


def evaluate_test(metrics):
    return _check(metrics, False)
