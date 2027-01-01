"""Local strategy authoring tools, shared by Codex and Claude."""

from contextlib import asynccontextmanager
from dataclasses import fields
import os
from pathlib import Path

from dotenv import dotenv_values
from fastapi import FastAPI
from mcp.server.fastmcp import FastMCP
from starlette.middleware.trustedhost import TrustedHostMiddleware

from contracts import CHOICES, PERIODS, StrategySpec
from data import common
from data.prep import FIELDS
from data.reports import REPORT_FIELDS
from expr import ExpressionError, OPERATORS, parse_expression
from translator.drafts import DraftStore


def local_author():
    # Compose injects .env; a direct uvicorn run must resolve the same author.
    value = os.getenv("ALPHA_AUTHOR", "").strip()
    if not value:
        value = dotenv_values(common.ROOT / ".env", encoding="utf-8-sig").get("ALPHA_AUTHOR")
    return (value or "").strip() or "local"


def create_app(db_path=Path("storage/research.db"), *, auto_prepare=True):
    drafts = DraftStore(db_path, local_author())
    mcp = FastMCP(
        "Alpha Lab",
        stateless_http=True,
        json_response=True,
        instructions="필드와 규격을 확인하고 수식을 검증한 뒤 초안만 저장하세요. 실행은 사람이 승인합니다. 기간이 불명확하면 질문하고, 건너뛰면 trend 20일 가정을 적으세요. 미지원 데이터는 대체하지 마세요. 오류 수정은 최대 두 번 권장합니다. 수정안은 parent_id로 연결하세요.",
    )

    @mcp.tool()
    def get_available_fields() -> dict[str, object]:
        """수식용 숫자 열 이름과 단위를 확인한다."""
        units = {"shares": "주", "volume": "주", "ret": "소수"}
        return {
            name: {"type": "number", "unit": units.get(name, "원")} for name in FIELDS
        } | {
            name: {"type": "number", "unit": "비율", "universe": "kosdaq"} for name in REPORT_FIELDS
        }

    @mcp.tool()
    def get_operators() -> dict[str, object]:
        """허용 연산자와 인자 타입, 기간 제약을 조회한다."""
        return dict(
            operators=OPERATORS,
            max_depth=6,
            window=[2, 252],
            delay_delta=[1, 252],
            conditions=["gt", "lt"],
            division_alias="/",
        )

    @mcp.tool()
    def get_strategy_schema() -> dict[str, object]:
        """저장할 spec의 필수 필드 및 유형별 허용 주기를 조회한다."""
        props = {
            f.name: {"type": "string", "minLength": 1} for f in fields(StrategySpec)
        }
        for name, choices in CHOICES.items():
            props[name]["enum"] = list(choices)
        for name in ("assumptions", "unsupported"):
            props[name] = {"type": "array", "items": {"type": "string", "minLength": 1}}
        props["rebalance_days"] = {"type": "integer"}
        return {
            "version": 1,
            "type": "object",
            "properties": props,
            "required": list(props),
            "additionalProperties": False,
            "default": {"universe": "all", "neutralize": "none"},
            "allOf": [
                {
                    "if": {"properties": {"horizon_type": {"const": k}}},
                    "then": {"properties": {"rebalance_days": {"enum": list(days)}}},
                }
                for k, days in PERIODS.items()
            ],
        }

    @mcp.tool()
    def validate_expression(expression: str) -> dict[str, object]:
        """시세를 읽지 않고 수식의 문법과 타입을 검사한다."""
        try:
            parse_expression(expression)
        except ExpressionError as exc:
            return dict(valid=False, reason=str(exc), line=exc.line, column=exc.column)
        return dict(valid=True)

    @mcp.tool()
    def save_strategy_draft(
        request_id: str, spec: dict, parent_id: str | None = None
    ) -> dict[str, object]:
        """검증된 미승인 초안을 저장한다. 재전송 시 같은 request_id를 쓴다."""
        return drafts.save(request_id, spec, parent_id)

    @mcp.tool()
    def list_strategy_drafts(page_token: int | None = None) -> dict[str, object]:
        """현재 작성자의 미승인 초안 요약만 조회한다."""
        return drafts.page(page_token)

    transport = mcp.streamable_http_app()

    @asynccontextmanager
    async def lifespan(app):
        drafts.initialize()
        research.initialize()
        async with mcp.session_manager.run(), startup(auto_prepare):
            yield

    app = FastAPI(lifespan=lifespan, title="Alpha Lab")
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])

    @app.get("/health")
    def health():
        return {"status": "ok"}

    from ui.api import install

    research, startup = install(app, drafts)
    app.mount("/", transport)
    return app
