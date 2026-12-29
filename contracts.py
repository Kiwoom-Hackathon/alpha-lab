"""Shared strategy inputs. Parsing does not grant approval or execute a formula."""
from dataclasses import dataclass, fields, field
from datetime import date
from math import isfinite
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    import pandas as pd

PERIODS = {"short_reaction": (5, 10), "trend": (20, 40), "fundamental_risk": (40, 60)}
UNIVERSES = ("all", "kospi", "kosdaq", "large", "mid_small")
NEUTRALIZATIONS = ("none", "size")
CHOICES = {"horizon_type": tuple(PERIODS), "universe": UNIVERSES, "neutralize": NEUTRALIZATIONS}


class ContractError(ValueError):
    def __init__(self, field, reason):
        self.field, self.reason = field, reason
        super().__init__(f"{field}: {reason}")


@dataclass(frozen=True)
class StrategySpec:
    intent: str
    expression: str
    explanation: str
    horizon_type: str
    universe: str
    universe_reason: str
    neutralize: str
    rebalance_days: int
    rebalance_reason: str
    assumptions: tuple[str, ...]
    unsupported: tuple[str, ...]


def parse_spec(payload: dict) -> StrategySpec:
    if not isinstance(payload, dict):
        raise ContractError("spec", "JSON 객체가 필요합니다")
    names = [f.name for f in fields(StrategySpec)]
    for key in payload:
        if key not in names:
            raise ContractError(key, "허용되지 않은 항목")
    values = {}
    for name in names:
        if name not in payload:
            raise ContractError(name, "필수 항목")
        value = payload[name]
        if name in ("assumptions", "unsupported"):
            if not isinstance(value, list) or not all(isinstance(x, str) and x.strip() for x in value):
                raise ContractError(name, "문자열 배열이 필요합니다")
            value = tuple(value)
        elif name == "rebalance_days":
            days = PERIODS[values["horizon_type"]]
            if type(value) is not int or value not in days:
                raise ContractError(name, f"허용 거래일 {days}")
        elif not isinstance(value, str) or not value.strip():
            raise ContractError(name, "비어 있지 않은 문자열이 필요합니다")
        elif name in CHOICES and value not in CHOICES[name]:
            raise ContractError(name, f"허용값 {CHOICES[name]}")
        values[name] = value
    return StrategySpec(**values)


@dataclass(frozen=True)
class BacktestConfig:
    """Explicit research inputs. Cost and order names refer to versioned policies."""
    period: Literal["IS", "Test"]
    initial_cash: int
    buffer_ratio: float
    start_offsets: tuple[int, ...]
    cost_version: str
    order_policy: str
    seed: int
    target_count: int = field(default=20, init=False)

    def __post_init__(self):
        if self.period not in ("IS", "Test"):
            raise ContractError("period", "IS 또는 Test만 허용합니다")
        if type(self.initial_cash) is not int or self.initial_cash <= 0:
            raise ContractError("initial_cash", "양의 정수 원 단위가 필요합니다")
        if (type(self.buffer_ratio) not in (float, int) or not isfinite(self.buffer_ratio)
                or self.buffer_ratio < 1):
            raise ContractError("buffer_ratio", "1 이상인 유한한 배수가 필요합니다")
        if (not isinstance(self.start_offsets, tuple) or not self.start_offsets
                or any(type(x) is not int or x < 0 for x in self.start_offsets)
                or len(set(self.start_offsets)) != len(self.start_offsets)):
            raise ContractError("start_offsets", "중복 없는 0 이상의 시작일 오프셋이 필요합니다")
        for name in ("cost_version", "order_policy"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ContractError(name, "정책 식별자가 필요합니다")
        if type(self.seed) is not int or self.seed < 0:
            raise ContractError("seed", "0 이상인 정수가 필요합니다")


@dataclass(frozen=True)
class BacktestResult:
    config: BacktestConfig
    data_version: str
    engine_version: str
    start_offset: int
    start: date
    end: date
    orders: "pd.DataFrame"
    daily: "pd.DataFrame"
    positions: "pd.DataFrame"
    summary: dict[str, float]
    warnings: tuple[str, ...] = ()  # blocks formal validation
    notices: tuple[str, ...] = ()


@dataclass(frozen=True)
class PublicResult:
    """UI boundary. Never serialize an internal Test run as a public result."""
    is_metrics: dict[str, float]
    is_reasons: tuple[str, ...]
    test_passed: bool | None
    candidate_id: str | None
