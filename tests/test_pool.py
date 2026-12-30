from uuid import uuid4
import pandas as pd
import numpy as np
import pytest
from backtest.engine import ENGINE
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
        engine_version=ENGINE,
        criteria_version="4",
        config_version="2",
        pool_commit="a" * 40,
        is_period={"start": "2019-01-01", "end": "2020-01-01"},
        is_metrics={"net_excess": 0.1, "mdd": -0.1},
        test_passed=True,
    )


def test_export(tmp_path, monkeypatch):
    from pathlib import Path

    read, write = Path.read_text, Path.write_text
    monkeypatch.setattr(
        Path, "read_text", lambda p, encoding="cp949": read(p, encoding=encoding)
    )
    monkeypatch.setattr(
        Path,
        "write_text",
        lambda p, data, encoding="cp949": write(p, data, encoding=encoding),
    )
    a = item()
    s = pd.Series(
        np.arange(262) * 0.001, index=pd.bdate_range("2019-01-01", "2020-01-01")
    )
    path = write_pair(tmp_path, a, s)
    assert "종가 순위" in (path / "strategy.json").read_bytes().decode("utf-8")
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


def test_candidate_output_contains_no_test_details(
    tmp_path, monkeypatch, strategy_payload, passing_metrics
):
    from registry import pool
    from registry.service import Research
    from translator.drafts import DraftStore

    store = DraftStore(tmp_path / "test.db", "alice")
    store.initialize()
    service = Research(store)
    service.initialize()
    key = store.save("s", strategy_payload, None)["draft_id"]
    service.approve(key, 1)
    meta = dict(
        status="PASS",
        criteria_version="4",
        engine_version=ENGINE,
        data_version="a" * 12,
        policy=pool.load_policy(),
    )
    s = pd.Series(
        np.arange(262) * 0.001, index=pd.bdate_range("2019-01-01", "2020-01-01")
    )
    service.finish(
        service.reserve(key, "IS", "first", False),
        {
            **meta,
            "excess": dict(zip(s.index.strftime("%Y-%m-%d"), s.tolist())),
            "metrics": {**passing_metrics, "mdd": -0.1},
        },
    )
    service.finish(
        service.reserve(key, "Test", "second", False),
        {**meta, "secret": "internal detail"},
    )
    candidate = service.history()[0]["candidate"]
    monkeypatch.setattr(pool, "BASE", tmp_path)
    monkeypatch.setattr(pool, "research_version", lambda: "a" * 12)
    snapshot = {"commit": "b" * 40, "items": [], "series": {}}
    result = pool.export_candidate(service, candidate, snapshot)
    public, returns = read_pair(tmp_path / result["path"])
    assert "secret" not in public and "intent" not in public
    assert public["test_passed"] and len(returns) == 262
    with pytest.raises(ValueError):
        pool.export_candidate(service, candidate, {**snapshot, "series": {"other": s}})
    assert service.history()[0]["used"] == 1


def test_corrupt_snapshot_cannot_exempt_first_candidate(tmp_path, monkeypatch):
    from registry import pool

    monkeypatch.setattr(pool, "CACHE", tmp_path)
    assert pool.current()["series"] is None
    (tmp_path / "current.json").write_text("{}")
    with pytest.raises(ValueError):
        pool.current(strict=True)


def test_approved_session_intersection(tmp_path, monkeypatch):
    import json
    from registry import pool

    a = item()
    s = pd.Series(
        np.arange(262) * 0.001, index=pd.bdate_range("2019-01-01", "2020-01-01")
    )
    path = tmp_path / "calendar.json"
    monkeypatch.setattr(pool, "CALENDAR", path, raising=False)
    path.write_text(json.dumps(list(s.index.strftime("%Y-%m-%d"))))
    validate([(a, s)])
    with pytest.raises(ValueError):
        validate([(a, s.drop(s.index[2]))])
