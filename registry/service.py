"""Transactions are short. Backtesting always runs outside the SQLite write lock."""

import json
import sqlite3
from contextlib import contextmanager
from uuid import uuid4

from backtest.engine import ENGINE
from contracts import parse_spec
from expr import parse_expression
from .gates import CRITERIA


class Research:
    def __init__(self, drafts):
        self.drafts = drafts
        self.author = drafts.author

    @contextmanager
    def db(self, write=False):
        db = sqlite3.connect(self.drafts.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        finally:
            db.close()

    def initialize(self):
        with self.db(True) as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS approvals(
              draft TEXT PRIMARY KEY REFERENCES drafts(id), version INTEGER NOT NULL,
              approved_at TEXT DEFAULT CURRENT_TIMESTAMP);
            CREATE TABLE IF NOT EXISTS runs(
              id TEXT PRIMARY KEY, author TEXT NOT NULL, draft TEXT REFERENCES drafts(id),
              idea TEXT NOT NULL, period TEXT NOT NULL CHECK(period IN ('IS','Test')),
              demo INTEGER NOT NULL, slot INTEGER CHECK(slot BETWEEN 1 AND 3),
              request TEXT NOT NULL, status TEXT NOT NULL, result TEXT, source TEXT REFERENCES runs(id),
              created TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(author,request), UNIQUE(author,idea,demo,slot));
            CREATE UNIQUE INDEX IF NOT EXISTS one_active ON runs(draft,demo) WHERE status='RUNNING';
            CREATE TABLE IF NOT EXISTS candidates(
              id TEXT PRIMARY KEY, test_run TEXT UNIQUE REFERENCES runs(id), created TEXT DEFAULT CURRENT_TIMESTAMP);
            """)
            db.execute("UPDATE runs SET status='INTERRUPTED' WHERE status='RUNNING'")
            # A run that ended without a verdict does not use up a Test attempt.
            db.execute(
                "UPDATE runs SET slot=NULL WHERE slot IS NOT NULL AND status IN ('INTERRUPTED','ERROR')"
            )

    def draft(self, db, key):
        row = db.execute(
            "SELECT * FROM drafts WHERE id=? AND author=?", (key, self.author)
        ).fetchone()
        if not row:
            raise ValueError("초안을 찾을 수 없습니다")
        return row

    def approve(self, key, version):
        with self.db(True) as db:
            row = self.draft(db, key)
            spec = parse_spec(json.loads(row["spec"]))
            parse_expression(spec.expression)
            if row["version"] != version or spec.unsupported:
                raise ValueError("승인할 수 없는 버전입니다")
            db.execute(
                "INSERT OR IGNORE INTO approvals(draft,version) VALUES(?,?)",
                (key, version),
            )
            db.execute("UPDATE drafts SET status='approved' WHERE id=?", (key,))

    def reserve(self, key, period, request, source=None):
        with self.db(True) as db:
            old = db.execute(
                "SELECT * FROM runs WHERE author=? AND request=?",
                (self.author, request),
            ).fetchone()
            if old:
                if (old["draft"], old["period"], old["demo"]) != (key, period, 0):
                    raise ValueError("요청 ID 충돌")
                return None
            row = self.draft(db, key)
            if row["status"] != "approved" or period not in ("IS", "Test"):
                raise ValueError("승인된 전략만 실행할 수 있습니다")
            if db.execute(
                "SELECT 1 FROM runs WHERE draft=? AND demo=0 AND status='RUNNING'",
                (key,),
            ).fetchone():
                raise ValueError("이미 실행 중입니다")
            slot = None
            if period == "Test":
                run = self.latest_is(db, key)
                if (
                    not run
                    or run["status"] != "PASS"
                    or (source and source != run["id"])
                ):
                    raise ValueError("동일 버전의 IS 통과가 필요합니다")
                source = run["id"]
                used = {
                    r["slot"]
                    for r in db.execute(
                        "SELECT slot FROM runs WHERE idea=? AND author=? AND demo=0",
                        (row["idea_id"], self.author),
                    )
                }
                # A released slot can sit below one still in use.
                slot = next((n for n in (1, 2, 3) if n not in used), None)
                if slot is None:
                    raise ValueError("동일 아이디어의 Test 한도 3회 소진")
            rid = str(uuid4())
            db.execute(
                """INSERT INTO runs(id,author,draft,idea,period,demo,slot,request,status,source)
                        VALUES(?,?,?,?,?,0,?,?,'RUNNING',?)""",
                (
                    rid,
                    self.author,
                    key,
                    row["idea_id"],
                    period,
                    slot,
                    request,
                    source,
                ),
            )
            return rid

    def latest_is(self, db, key):
        return db.execute(
            """SELECT * FROM runs WHERE draft=? AND author=? AND demo=0
                             AND period='IS' ORDER BY rowid DESC LIMIT 1""",
            (key, self.author),
        ).fetchone()

    def finish(self, rid, result):
        with self.db(True) as db:
            run = db.execute(
                "SELECT * FROM runs WHERE id=? AND author=? AND status='RUNNING'",
                (rid, self.author),
            ).fetchone()
            if not run:
                raise ValueError("실행 상태를 확인하세요")
            db.execute(
                "UPDATE runs SET status=?,result=?,slot=? WHERE id=?",
                (
                    result["status"],
                    json.dumps(result, ensure_ascii=False, allow_nan=False),
                    None if result["status"] == "ERROR" else run["slot"],
                    rid,
                ),
            )
            if (
                run["period"] == "Test"
                and result["status"] == "PASS"
                and not run["demo"]
            ):
                db.execute(
                    "INSERT INTO candidates(id,test_run) VALUES(?,?)",
                    (str(uuid4()), rid),
                )

    def drafts_list(self):
        with self.db() as db:
            return [
                {**dict(r), "spec": json.loads(r["spec"])}
                for r in db.execute(
                    "SELECT * FROM drafts WHERE author=? ORDER BY rowid DESC",
                    (self.author,),
                )
            ]

    def history(self):
        with self.db() as db:
            rows = db.execute(
                """SELECT r.id,r.period,r.created,r.draft,r.status,r.source,
              d.version,d.spec,d.author,c.id candidate,c.created passed_at,
              CASE WHEN r.period='IS' THEN r.result END public_result,
              (SELECT count(slot) FROM runs t WHERE t.author=r.author AND t.idea=r.idea AND t.demo=r.demo) used
              FROM runs r JOIN drafts d ON d.id=r.draft LEFT JOIN candidates c ON c.test_run=r.id
              WHERE r.author=? AND r.demo=0 ORDER BY r.rowid DESC""",
                (self.author,),
            )
            output = []
            for row in rows:
                item = dict(row)
                result = json.loads(item.pop("public_result") or "{}")
                item["spec"] = json.loads(item["spec"])
                item["result"] = {
                    k: result[k]
                    for k in (
                        "metrics",
                        "checks",
                        "annual",
                        "pool_commit",
                        "message",
                        "criteria_version",
                    )
                    if k in result
                }
                item["current"] = (
                    result.get("criteria_version") == CRITERIA
                    and result.get("engine_version") == ENGINE
                )
                output.append(item)
            return output

    def detail(self, rid):
        with self.db() as db:
            row = db.execute(
                "SELECT result FROM runs WHERE id=? AND author=? AND demo=0 AND period='IS'",
                (rid, self.author),
            ).fetchone()
            if not row:
                raise ValueError("IS 기록이 없습니다")
            return json.loads(row[0] or "{}").get("chart", [])
