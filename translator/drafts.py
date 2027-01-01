"""One local SQLite database per researcher. No approval or run access."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from contracts import ContractError, parse_spec
from data.reports import KOSDAQ_ONLY
from expr import normalize_expression, report_fields


class DraftStore:
    def __init__(self, path: Path, author: str):
        self.path = path
        self.author = author

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS drafts (
                id TEXT PRIMARY KEY, author TEXT NOT NULL, request_id TEXT NOT NULL,
                parent_id TEXT, idea_id TEXT NOT NULL, spec TEXT NOT NULL,
                status TEXT NOT NULL, version INTEGER NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(author, request_id))""")

    def save(self, request_id, spec, parent_id):
        parsed = parse_spec(spec)
        canonical = normalize_expression(parsed.expression)
        if report_fields(parsed.expression) and parsed.universe != "kosdaq":
            raise ContractError("universe", KOSDAQ_ONLY)
        if not request_id.strip():
            raise ValueError("request_id가 필요합니다")
        raw = json.dumps(spec, ensure_ascii=False, sort_keys=True)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT id, version, status, spec, parent_id FROM drafts "
                "WHERE author=? AND request_id=?",
                (self.author, request_id),
            ).fetchone()
            if row:
                draft_id, version, status, previous, parent = row
                if (previous, parent) != (raw, parent_id):
                    raise ValueError("같은 요청 ID에 다른 내용이 있습니다")
            else:
                draft_id = str(uuid4())
                idea_id, version = draft_id, 1
                if parent_id is not None:
                    parent = db.execute(
                        "SELECT idea_id, version FROM drafts WHERE author=? AND id=?",
                        (self.author, parent_id),
                    ).fetchone()
                    if not parent:
                        raise ValueError("부모 초안을 찾을 수 없습니다")
                    idea_id, version = parent[0], parent[1] + 1
                # A parent may carry a budget forward, never switch an existing formula to another.
                for idea, previous in db.execute(
                    "SELECT idea_id, spec FROM drafts WHERE author=? ORDER BY rowid",
                    (self.author,),
                ):
                    if (
                        normalize_expression(json.loads(previous)["expression"])
                        == canonical
                    ):
                        if parent_id is not None and idea != idea_id:
                            raise ValueError("다른 아이디어에 등록된 동일 수식입니다")
                        idea_id = idea
                        if parent_id is None:
                            break
                status = "unsupported" if spec["unsupported"] else "pending"
                db.execute(
                    "INSERT INTO drafts(id, author, request_id, parent_id, idea_id, spec, status, version) "
                    "VALUES(?,?,?,?,?,?,?,?)",
                    (
                        draft_id,
                        self.author,
                        request_id,
                        parent_id,
                        idea_id,
                        raw,
                        status,
                        version,
                    ),
                )
        return dict(draft_id=draft_id, version=version, status=status)

    def page(self, before=None):
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute(
                """SELECT rowid, id, version, status, spec FROM drafts WHERE author=?
                AND status IN ('pending','unsupported') AND (? IS NULL OR rowid < ?)
                ORDER BY rowid DESC LIMIT 21""",
                (self.author, before, before),
            ).fetchall()
        items = [
            dict(draft_id=i, version=v, status=s, intent=json.loads(raw)["intent"])
            for _, i, v, s, raw in rows[:20]
        ]
        return dict(items=items, next_token=rows[19][0] if len(rows) > 20 else None)
