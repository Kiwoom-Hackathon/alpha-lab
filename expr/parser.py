"""Validate strategy expressions without executing Python."""
import ast
import sys

from data.prep import FIELDS

OPERATORS = {
    **dict.fromkeys("add sub mul div gt lt".split(), ("number", "number")),
    **dict.fromkeys("neg abs log rank zscore".split(), ("number",)),
    **dict.fromkeys("delay delta ts_mean ts_std ts_max ts_min ts_rank".split(), ("number", "window")),
    "ts_corr": ("number", "number", "window"),
    "resid": ("number", "number", "number", "number"),
    "where": ("condition", "number", "number"),
}


class ExpressionError(ValueError):
    def __init__(self, reason, node=None):
        self.line = getattr(node, "lineno", 1)
        self.column = getattr(node, "col_offset", 0) + 1
        super().__init__(f"{self.line}:{self.column} {reason}")


def _check(node, depth):
    if depth > 6:
        raise ExpressionError("수식 깊이 6 초과", node)
    if isinstance(node, ast.Name):
        if node.id not in FIELDS:
            raise ExpressionError(f"지원하지 않는 필드 {node.id}", node)
        return "number", True
    if isinstance(node, ast.Constant):
        if type(node.value) in (int, float) and abs(node.value) <= sys.float_info.max:
            return "number", False
        raise ExpressionError("유한한 숫자만 허용합니다", node)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        name, args = "div", [node.left, node.right]
    elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        name, args = "neg", [node.operand]
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
        name, args = node.func.id, node.args
    else:
        raise ExpressionError("허용되지 않은 구문", node)
    if name not in OPERATORS or len(args) != len(OPERATORS[name]):
        raise ExpressionError(f"연산자 또는 인자 수 오류 {name}", node)
    has_field = False
    for arg, expected in zip(args, OPERATORS[name]):
        if expected == "window":
            minimum = 1 if name in ("delay", "delta") else 2
            if not (isinstance(arg, ast.Constant) and type(arg.value) is int
                    and minimum <= arg.value <= 252):
                raise ExpressionError(f"기간은 {minimum}~252의 정수입니다", arg)
        else:
            kind, series = _check(arg, depth + 1)
            if kind != expected:
                raise ExpressionError(f"{expected} 인자가 필요합니다", arg)
            has_field |= series
    return ("condition" if name in ("gt", "lt") else "number"), has_field


def parse_expression(text: str) -> ast.Expression:
    if not isinstance(text, str) or len(text) > 8192:
        raise ExpressionError("수식은 8192자 이내의 문자열이어야 합니다")
    try:
        tree = ast.parse(text.strip(), mode="eval")
    except (SyntaxError, RecursionError, ValueError) as exc:
        raise ExpressionError("수식 문법 오류", exc) from None
    if _check(tree.body, 0) != ("number", True):
        raise ExpressionError("숫자 열을 반환하는 수식이 필요합니다")
    return tree
