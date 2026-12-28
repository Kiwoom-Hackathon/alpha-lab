"""Local dashboard only. MCP tools have no access to these operations."""

import json
import secrets
from threading import Lock

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    Request,
    Response,
)
from pydantic import BaseModel, ConfigDict

from registry.gates import CRITERIA
from registry.research import evaluate, load_policy, research_version
from registry.service import Research
from data import prep
from contracts import parse_spec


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
    demo: bool


def snapshot(demo=False, *, strict=False, refresh=False):
    if demo:
        return {"items": [], "series": {}, "commit": "synthetic"}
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
    worker = Lock()

    def guard(req: Request):
        origin = req.headers.get("origin")
        if (
            origin
            and origin != str(req.base_url).rstrip("/")
            and origin
            not in [
                f"http://{h}:{port}"
                for h in ("localhost", "127.0.0.1")
                for port in (5173, 8000)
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

    @router.get("/state")
    def state():
        return dict(
            author=research.author,
            drafts=research.drafts_list(),
            runs=research.history(),
            ready=(prep.OUT_DIR / "meta.json").is_file(),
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

    def execute(key, spec, period, demo, pool):
        with worker:
            try:
                result = evaluate(
                    spec,
                    period,
                    demo,
                    pool,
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

    @router.post("/run")
    def submit(r: Run, tasks: BackgroundTasks):
        with research.db() as db:
            previous = db.execute(
                "SELECT id FROM runs WHERE author=? AND request=? AND draft=? AND period=? AND demo=?",
                (research.author, r.request, r.draft, r.period, r.demo),
            ).fetchone()
            if previous:
                return {"id": previous["id"]}
            spec = parse_spec(json.loads(research.draft(db, r.draft)["spec"]))
            source = research.latest_is(db, r.draft, r.demo)
        if r.period not in ("IS", "Test"):
            raise ValueError("지원하지 않는 평가 구간")
        pool = snapshot(r.demo, strict=r.period == "Test", refresh=True)
        if r.period == "Test":
            if not source or source["status"] != "PASS":
                raise ValueError("먼저 IS를 통과하세요")
            result = json.loads(source["result"])
            if not r.demo:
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
            r.demo,
            source["id"] if r.period == "Test" else None,
        )
        if key:
            tasks.add_task(execute, key, spec, r.period, r.demo, pool)
        return {"id": key}

    @router.get("/pool")
    def shared():
        pool = snapshot()
        return {k: v for k, v in pool.items() if k != "series"}

    @router.post("/pool/sync")
    def sync():
        pool = snapshot(refresh=True)
        return {k: v for k, v in pool.items() if k != "series"}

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
    return research
