"""Local dashboard only. MCP tools have no access to these operations."""

import asyncio
import json
import os
import secrets
from contextlib import asynccontextmanager, suppress

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    Request,
    Response,
)
from pydantic import BaseModel, ConfigDict

from contracts import parse_spec
from data import prep
from registry.gates import CRITERIA
from registry.research import evaluate, load_policy, research_version
from registry.service import Research
from ui import ingest
from ui.worker import BacktestWorker


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Draft(Input):
    spec: dict
    request_id: str
    parent_id: str | None = None


class Approval(Input):
    draft: str
    version: int


class Run(Input):
    draft: str
    request: str
    period: str


def snapshot(*, strict=False, refresh=False):
    from registry import pool

    if refresh:
        try:
            pool.refresh()
        except ValueError:
            if strict:
                raise
    return pool.current(strict=strict)


def install(app, drafts):
    research = Research(drafts)
    secret = secrets.token_hex(32)
    worker = BacktestWorker(evaluate)
    progress = {"status": "idle", "stage": None}
    run_progress = {}


    def guard(req: Request):
        origin = req.headers.get("origin")
        if (
            origin
            and origin != str(req.base_url).rstrip("/")
            and origin
            not in [
                f"http://{h}:{port}"
                for h in ("localhost", "127.0.0.1")
                for port in (int(os.getenv("ALPHA_UI_PORT") or 5173), 5174, 8000)
            ]
        ):
            raise HTTPException(403)
        if req.url.path != "/api/session":
            cookie = req.cookies.get("alpha_session", "")
            if not cookie or not secrets.compare_digest(
                req.headers.get("x-alpha-session", ""), secrets_hash(cookie)
            ):
                raise HTTPException(403, "화면을 다시 열어 주세요")

    def secrets_hash(value):
        import hmac

        return hmac.digest(secret.encode(), value.encode(), "sha256").hex()

    router = APIRouter(prefix="/api", dependencies=[Depends(guard)])

    @router.get("/session")
    def session(req: Request, res: Response):
        key = req.cookies.get("alpha_session") or secrets.token_hex(24)
        res.set_cookie("alpha_session", key, httponly=True, samesite="strict")
        res.headers["Cache-Control"] = "no-store"
        return {"token": secrets_hash(key)}

    async def prepare():
        def report(stage):
            progress.update(stage=stage)

        try:
            result = await ingest.run(report)
            message = {
                2: "API 키 또는 서비스 이용 권한을 확인하거나 팀 데이터로 교체하세요.",
                3: "데이터 폴더 쓰기 권한과 저장 공간을 확인하세요.",
            }.get(result, "수집 데이터와 전처리 환경의 메모리를 확인하세요.")
        except Exception:
            result = None
            message = "수집 프로세스를 실행할 수 없습니다."

        # A valid snapshot may have been installed while the worker was running.
        try:
            issue = await asyncio.to_thread(ingest.cache_issue, prep.OUT_DIR)
        except Exception:
            progress.update(status="error", message="수집 후 로컬 데이터를 확인하지 못했습니다.")
            return
        if issue:
            progress.update(status="error", message=issue if result == 0 else f"{message} {issue}")
        else:
            progress.update(status="done", source="api" if result == 0 else "local")

    @asynccontextmanager
    async def startup(enabled):
        mode = ingest.data_mode()
        issue = await asyncio.to_thread(ingest.cache_issue, prep.OUT_DIR)
        available = issue is None
        configured = ingest.configured()
        progress.clear()
        progress.update(
            status="done" if available else "idle",
            source="local" if available else None,
            mode=mode, configured=configured, stage=None,
        )
        task = None
        if mode not in ("auto", "local"):
            progress.update(message="ALPHA_DATA_MODE에는 auto 또는 local을 지정하세요.")
        elif enabled and mode == "auto" and configured and not available:
            progress.update(status="running")
            task = asyncio.create_task(prepare())
        elif issue:
            progress.update(message=issue)
        try:
            yield
        finally:
            await asyncio.to_thread(worker.close)
            if task:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    @router.get("/state")
    def state():
        runs = research.history()
        for run in runs:
            if run["status"] == "RUNNING":
                run["progress"] = run_progress.get(run["id"])
        return dict(
            author=research.author,
            drafts=research.drafts_list(),
            runs=runs,
            ready=progress["status"] == "done",
            ingestion={**progress, "hasStatus": (prep.OUT_DIR / "status.parquet").is_file()},
        )

    @router.get("/chart/{rid}")
    def chart(rid: str):
        return research.detail(rid)

    @router.post("/drafts")
    def save(d: Draft):
        return drafts.save(d.request_id, d.spec, d.parent_id)

    @router.post("/approve")
    def approve(a: Approval):
        research.approve(a.draft, a.version)
        return {"approved": True}

    def execute(key, spec, period, pool):
        def report(update):
            run_progress[key] = update

        try:
            result = worker.run(
                spec,
                period,
                pool,
                on_progress=report,
                artifacts=drafts.path.parent / "runs" / key,
            )
            research.finish(key, result)
        except Exception as exc:
            message = (
                str(exc)
                if period == "IS" and isinstance(exc, ValueError)
                else "실행 환경과 데이터 파일을 확인하세요"
            )
            research.finish(key, {"status": "ERROR", "message": message})
        finally:
            run_progress.pop(key, None)

    @router.post("/run")
    def submit(r: Run, tasks: BackgroundTasks):
        if progress["status"] != "done":
            raise HTTPException(409, "데이터 준비가 끝난 뒤 실행하세요.")
        with research.db() as db:
            previous = db.execute(
                "SELECT id FROM runs WHERE author=? AND request=? AND draft=? AND period=? AND demo=0",
                (research.author, r.request, r.draft, r.period),
            ).fetchone()
            if previous:
                return {"id": previous["id"]}
            spec = parse_spec(json.loads(research.draft(db, r.draft)["spec"]))
            source = research.latest_is(db, r.draft)
        if r.period not in ("IS", "Test"):
            raise ValueError("지원하지 않는 평가 구간")
        from registry.pool import comparison_pool

        pool = comparison_pool(
            research, snapshot(strict=r.period == "Test", refresh=True), r.draft
        )
        if r.period == "Test":
            if not source or source["status"] != "PASS":
                raise ValueError("먼저 IS를 통과하세요")
            result = json.loads(source["result"])
            if (
                result["criteria_version"] != CRITERIA
                or result["policy"] != load_policy()
                or result["data_version"] != research_version()
            ):
                raise ValueError("버전이 변경되어 IS 재실행이 필요합니다")
            from registry.pool import recheck

            recheck(result, pool, spec)
        key = research.reserve(
            r.draft,
            r.period,
            r.request,
            source["id"] if r.period == "Test" else None,
        )
        if key:
            tasks.add_task(execute, key, spec, r.period, pool)
        return {"id": key}

    def pool_view(pool):
        from registry.pool import pending_checks

        view = {k: v for k, v in pool.items() if k != "series"}
        view["pending_checks"] = pending_checks(research, pool)
        return view

    @router.get("/pool")
    def shared():
        pool = snapshot()
        return pool_view(pool)

    @router.post("/pool/sync")
    def sync():
        pool = snapshot(refresh=True)
        return pool_view(pool)

    @router.get("/pool/pairs")
    def pairs():
        from registry.gates import peer_correlations

        series = snapshot()["series"] or {}
        return {k: peer_correlations(s, series) for k, s in series.items()}

    @router.post("/export/{key}")
    def export(key: str):
        from registry.pool import export_candidate

        return export_candidate(research, key, snapshot(strict=True, refresh=True))

    @app.exception_handler(ValueError)
    async def invalid(req, exc):
        from fastapi.responses import JSONResponse

        return JSONResponse({"detail": str(exc)}, status_code=400)

    app.include_router(router)
    return research, startup
