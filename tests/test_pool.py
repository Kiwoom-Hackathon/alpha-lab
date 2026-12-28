from uuid import uuid4
import pandas as pd
import numpy as np
import pytest
from registry.pool import write_pair, validate, read_pair


def item():
    return dict(
        strategy_id=str(uuid4()),
        author="alice",
        expression="rank(close)",
        explanation="종가 순위",
        universe="all",
        neutralize="none",
        rebalance_days=20,
        horizon_type="trend",
        portfolio_size=20,
        buffer_ratio=1.5,
        schema_version="1",
        data_version="a" * 12,
        engine_version="1",
        criteria_version="1",
        config_version="1",
        pool_commit="a" * 40,
        is_period={"start": "2019-01-01", "end": "2020-01-01"},
        is_metrics={"net_excess": 0.1, "mdd": -0.1},
        test_passed=True,
    )


def test_export(tmp_path):
    a = item()
    s = pd.Series(
        np.arange(262) * 0.001, index=pd.bdate_range("2019-01-01", "2020-01-01")
    )
    path = write_pair(tmp_path, a, s)
    b, t = read_pair(path)
    assert b == a and list(t) == list(s)
    with pytest.raises(ValueError):
        validate([(a, s), ({**item(), "expression": "rank(open)"}, s)])
    with pytest.raises(ValueError):
        validate([(a, s), ({**item(), "test_metric": 1}, -s)])
    with pytest.raises(ValueError):
        validate([(a, s), ({**item(), "expression": "rank( close )"}, -s)])
    validate([(a, s), ({**item(), "expression": "rank(open)"}, -s)])


def test_git_gate(tmp_path, monkeypatch):
    import subprocess
    from registry.check_pr import check

    monkeypatch.chdir(tmp_path)

    def git(*args):
        return (
            subprocess.check_output(
                [
                    "git",
                    "-c",
                    "user.name=alice",
                    "-c",
                    "user.email=a@example.invalid",
                    *args,
                ]
            )
            .decode()
            .strip()
        )

    git("init", "-q")
    git("commit", "-qm", "base", "--allow-empty")
    base = git("rev-parse", "HEAD")
    a = {**item(), "pool_commit": base}
    s = pd.Series(
        np.arange(262) * 0.001, index=pd.bdate_range("2019-01-01", "2020-01-01")
    )
    write_pair(tmp_path / "alpha_pool", a, s)
    git("add", "alpha_pool")
    git("commit", "-qm", "first")
    check(base, "HEAD", "alice")
    with pytest.raises(ValueError):
        check(base, "HEAD", "bob")
    write_pair(
        tmp_path / "alpha_pool",
        {**item(), "pool_commit": base, "expression": "rank(open)"},
        s,
    )
    git("add", "alpha_pool")
    git("commit", "-qm", "collision")
    with pytest.raises(ValueError, match="상관"):
        check(base, "HEAD", "alice")
