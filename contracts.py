"""Shared strategy inputs. Parsing does not grant approval or execute a formula."""
from dataclasses import dataclass, fields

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
