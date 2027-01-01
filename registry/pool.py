"""The host snapshots a Git commit. Neither the server nor CI executes submitted code."""

import itertools
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from datetime import datetime, timezone
from uuid import UUID, uuid4
import subprocess
import os

import jsonschema
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from contracts import parse_spec
from expr import normalize_expression
from backtest.engine import ENGINE
from .gates import CRITERIA, compare_pool, evaluate_is
from .research import load_policy, research_version

BASE = Path(__file__).resolve().parents[1]
CACHE = BASE / "storage/pool"
CALENDAR = BASE / "registry/is_sessions.json"
SCHEMA = json.loads(
    (BASE / "alpha_pool/schema/strategy.schema.json").read_text(encoding="utf-8")
)
PAIR = {"strategy.json", "excess_returns.parquet"}
TABLE = pa.schema([("date", pa.date32()), ("excess_return", pa.float64())])


def invalid(condition, reason):
    if condition:
        raise ValueError(reason)


def duplicate_key(row):
    return (
        normalize_expression(row["expression"]),
        row["universe"],
        row["neutralize"],
        row["rebalance_days"],
    )


def validate(rows):
    sessions = (
        pd.to_datetime(json.loads(CALENDAR.read_text(encoding="utf-8")))
        if CALENDAR.is_file()
        else None
    )
    ids = set()
    expressions = set()
    versions = set()
    for meta, s in rows:
        try:
            jsonschema.validate(meta, SCHEMA, format_checker=jsonschema.FormatChecker())
        except jsonschema.ValidationError as exc:
            raise ValueError("전략 JSON 규격 오류") from exc
        metrics = meta["is_metrics"]
        invalid(
            not all(map(math.isfinite, metrics.values()))
            or metrics["net_excess"] <= 0
            or not -1 <= metrics["mdd"] <= 0,
            "IS 지표 오류",
        )
        invalid(
            meta["strategy_id"] in ids or duplicate_key(meta) in expressions,
            "중복 전략",
        )
        ids.add(meta["strategy_id"])
        expressions.add(duplicate_key(meta))
        versions.add(meta["data_version"])
        invalid(len(versions) > 1, "데이터 버전 불일치")
        dates = s.index
        if sessions is not None:
            expected = sessions[(sessions >= dates.min()) & (sessions <= dates.max())]
            invalid(list(expected) != list(dates), "승인된 거래일 목록과 불일치")
        invalid(
            len(s) == 0
            or not dates.is_unique
            or not dates.is_monotonic_increasing
            or dates.hasnans
            or not np.isfinite(s).all()
            or s.nunique() < 2,
            "IS 수익률 형식 오류",
        )
        invalid(
            dates.min() < pd.Timestamp("2015-01-01")
            or dates.max() >= pd.Timestamp("2022-01-01")
            or (dates.day_of_week >= 5).any()
            or not dates.equals(dates.normalize()),
            "IS 거래일 오류",
        )
        invalid(
            meta["is_period"]
            != {"start": str(dates.min().date()), "end": str(dates.max().date())},
            "IS 날짜 불일치",
        )
    for (_, a), (_, b) in itertools.combinations(rows, 2):
        value = compare_pool(a, {"peer": b})["peer_corr"]
        invalid(
            value is None or value >= 0.7, "상관 검증 실패 또는 공통 252거래일 미달"
        )


def read_pair(folder):
    invalid(
        folder.is_symlink()
        or not folder.is_dir()
        or {p.name for p in folder.iterdir()} != PAIR,
        "전략 파일 구성 오류",
    )
    for p in folder.iterdir():
        invalid(
            p.is_symlink() or not p.is_file() or p.stat().st_size > 1024 * 1024,
            "허용하지 않는 파일",
        )
    meta = json.loads((folder / "strategy.json").read_text(encoding="utf-8"))
    invalid(
        str(UUID(folder.name)) != folder.name or folder.name != meta["strategy_id"],
        "전략 ID 불일치",
    )
    source = pq.ParquetFile(folder / "excess_returns.parquet")
    invalid(
        source.metadata.num_rows > 2000
        or not source.schema_arrow.equals(TABLE, check_metadata=True)
        or bool(set(source.metadata.metadata or {}) - {b"ARROW:schema"}),
        "Parquet 규격 오류",
    )
    table = source.read()
    return meta, pd.Series(
        table[1].to_numpy(), index=pd.to_datetime(table[0].to_pylist())
    )


def write_pair(root, meta, series):
    validate([(meta, series)])
    root.mkdir(exist_ok=True, parents=True)
    dest = root / meta["strategy_id"]
    with TemporaryDirectory(dir=root) as temp:
        folder = Path(temp) / meta["strategy_id"]
        folder.mkdir()
        (folder / "strategy.json").write_text(
            json.dumps(meta, ensure_ascii=False, allow_nan=False, indent=2) + "\n",
            encoding="utf-8",
        )
        pq.write_table(
            pa.Table.from_arrays([series.index.date, series.to_numpy()], schema=TABLE),
            folder / "excess_returns.parquet",
        )
        _, stored = read_pair(folder)
        invalid(not np.array_equal(stored.values, series.values), "저장값 불일치")
        invalid(dest.exists(), "이미 내보낸 후보입니다")
        folder.rename(dest)
    return dest


def sync():
    """Run on host, writing only verified snapshots, never checking out submitted paths."""

    def git(*args):
        return subprocess.check_output(
            ["git", *args],
            cwd=BASE,
            timeout=90,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )

    CACHE.mkdir(exist_ok=True, parents=True)
    (CACHE / "stale").touch()
    git("fetch", "origin", "main")
    commit = git("rev-parse", "origin/main").decode().strip()
    files = git("ls-tree", "-rz", commit, "--", "alpha_pool/").split(b"\0")
    with TemporaryDirectory(dir=CACHE) as temp:
        stage = Path(temp) / "snapshot"
        stage.mkdir()
        for file in filter(None, files):
            attr, path = file.decode().split("\t", 1)
            if path in (
                "alpha_pool/README.md",
                "alpha_pool/schema/strategy.schema.json",
            ):
                continue
            _, key, name = path.split("/")
            invalid(
                str(UUID(key)) != key
                or name not in PAIR
                or not attr.startswith("100644 "),
                "풀 경로 오류",
            )
            invalid(
                int(git("cat-file", "-s", f"{commit}:{path}")) > 1024 * 1024,
                "풀 파일 크기 초과",
            )
            (stage / key).mkdir(exist_ok=True)
            (stage / key / name).write_bytes(git("show", f"{commit}:{path}"))
        rows = [read_pair(p) for p in stage.iterdir()]
        validate(rows)
        uid = str(uuid4())
        stage.rename(CACHE / uid)
        info = dict(
            commit=commit,
            snapshot=uid,
            count=len(rows),
            updated=datetime.now(timezone.utc).isoformat(),
        )
        index = Path(temp) / "index"
        index.write_text(json.dumps(info), encoding="utf-8")
        index.replace(CACHE / "current.json")
        (CACHE / "stale").unlink(missing_ok=True)
        return info


def refresh():
    """Only a host checkout can fetch. Containers consume the mounted snapshot."""
    if (BASE / ".git").exists():
        try:
            sync()
        except (
            subprocess.SubprocessError,
            OSError,
            ValueError,
            KeyError,
            TypeError,
        ) as exc:
            raise ValueError(
                "원격 main 동기화 실패 · 네트워크와 Git 접근 권한을 확인하세요"
            ) from exc


def current(strict=False):
    try:
        info = json.loads((CACHE / "current.json").read_text(encoding="utf-8"))
        directory = CACHE / str(UUID(info["snapshot"]))
        rows = [read_pair(p) for p in directory.iterdir()]
        validate(rows)
        invalid(len(rows) != info["count"], "스냅샷 누락")
        age = (
            datetime.now(timezone.utc) - datetime.fromisoformat(info["updated"])
        ).total_seconds()
        stale = (CACHE / "stale").exists() or not 0 <= age <= 3600
        if not stale or not strict:
            return dict(
                commit=info["commit"],
                updated=info["updated"],
                items=[x for x, _ in rows],
                series=None if stale else {x["strategy_id"]: s for x, s in rows},
                error="읽기 전용 · 호스트에서 python -m registry.pool 실행 필요"
                if stale
                else None,
            )
    except (OSError, KeyError, ValueError, TypeError):
        pass
    if strict:
        raise ValueError("공용 풀 동기화가 필요합니다")
    return dict(
        items=[],
        series=None,
        commit=None,
        error="호스트에서 python -m registry.pool 실행 필요",
    )


def pending_peers(service, pool, *, exclude_draft=None):
    """Only this author's unregistered candidates, using their exact passing IS."""
    registered = {item["strategy_id"] for item in pool.get("items", [])}
    with service.db() as db:
        rows = db.execute(
            """SELECT c.id, i.draft, d.spec, json_extract(i.result,'$.data_version'),
                      json_extract(i.result,'$.excess')
               FROM candidates c JOIN runs t ON t.id=c.test_run
               JOIN runs i ON i.id=t.source JOIN drafts d ON d.id=i.draft
               WHERE t.author=? AND i.author=t.author AND d.author=t.author
                 AND i.draft=t.draft AND i.period='IS' AND t.period='Test'
                 AND i.demo=0 AND t.demo=0 AND i.status='PASS' AND t.status='PASS'""",
            (service.author,),
        ).fetchall()
    peers = {}
    current_version = research_version() if rows else None
    for key, draft, spec, version, raw in rows:
        # A candidate from older data cannot be registered, so it must not hold new results.
        if key in registered or draft == exclude_draft or version != current_version:
            continue
        series = pd.Series(json.loads(raw or "{}"), dtype=float)
        series.index = pd.to_datetime(series.index)
        meta = {**json.loads(spec), "strategy_id": key, "data_version": version}
        peers[key] = (meta, series)
    return peers


def comparison_pool(service, pool, draft):
    # A stale shared snapshot must still block a complete assessment.
    pending = pending_peers(service, pool, exclude_draft=draft)
    if pool.get("series") is None:
        return {**pool, "pending_series": {k: s for k, (_, s) in pending.items()}}
    return {
        **pool,
        "items": pool["items"] + [meta for meta, _ in pending.values()],
        "series": {**pool["series"], **{k: s for k, (_, s) in pending.items()}},
    }


def pending_checks(service, pool):
    pending = pending_peers(service, pool)
    checks = {}
    for key, (_, series) in pending.items():
        others = {k: s for k, (_, s) in pending.items() if k != key}
        metrics = compare_pool(series, others)
        checks[key] = {
            "count": len(others),
            "max_corr": metrics["peer_corr"],
            "incomplete": any(v["corr"] is None for v in metrics["peers"].values()),
        }
    return checks


def recheck(result, pool, spec):
    invalid(
        result["status"] != "PASS"
        or result["policy"] != load_policy()
        or result["data_version"] != research_version()
        or result["criteria_version"] != CRITERIA
        or result["engine_version"] != ENGINE,
        "다시 판정해야 하는 IS 결과입니다",
    )
    for item in pool["items"]:
        invalid(item["data_version"] != result["data_version"], "데이터 버전 불일치")
        invalid(duplicate_key(vars(spec)) == duplicate_key(item), "이미 등록된 전략")
    s = pd.Series(result["excess"], dtype=float)
    s.index = pd.to_datetime(s.index)
    metrics = {**result["metrics"], **compare_pool(s, pool["series"])}
    invalid(evaluate_is(metrics)["status"] != "PASS", "공용 풀 및 내 등록 대기 후보 재검증 미통과")
    return s


def export_candidate(service, key, pool):
    with service.db() as db:
        row = db.execute(
            """SELECT d.spec, d.id AS draft_id, i.result AS original, t.result AS sealed FROM candidates c
            JOIN runs t ON t.id=c.test_run JOIN runs i ON i.id=t.source JOIN drafts d ON d.id=i.draft
            JOIN approvals a ON a.draft=d.id AND a.version=d.version
            WHERE c.id=? AND t.author=? AND i.author=t.author AND t.draft=i.draft
            AND t.status='PASS' AND i.status='PASS' AND t.demo=0 AND i.demo=0
            AND i.period='IS' AND t.period='Test'""",
            (key, service.author),
        ).fetchone()
        invalid(not row, "등록 가능한 실제 후보가 아닙니다")
        spec = parse_spec(json.loads(row["spec"]))
        original = json.loads(row["original"])
        sealed = json.loads(row["sealed"])
    invalid(
        any(
            original[k] != sealed[k]
            for k in ["data_version", "criteria_version", "engine_version", "policy"]
        ),
        "IS와 Test의 설정이 다릅니다",
    )
    series = recheck(original, comparison_pool(service, pool, row["draft_id"]), spec)
    meta = dict(
        strategy_id=key,
        author=service.author,
        expression=spec.expression,
        explanation=spec.explanation,
        universe=spec.universe,
        neutralize=spec.neutralize,
        horizon_type=spec.horizon_type,
        rebalance_days=spec.rebalance_days,
        portfolio_size=20,
        buffer_ratio=1.5,
        schema_version="1",
        pool_commit=pool["commit"],
        config_version=original["policy"]["version"],
        is_period=dict(
            start=str(series.index.min().date()), end=str(series.index.max().date())
        ),
        is_metrics={k: original["metrics"][k] for k in ("net_excess", "mdd")},
        test_passed=True,
        **{
            k: original[k]
            for k in ("engine_version", "criteria_version", "data_version")
        },
    )
    path = write_pair(BASE / "storage/exports" / pool["commit"], meta, series)
    return {"path": str(path.relative_to(BASE))}


if __name__ == "__main__":
    print(sync())
