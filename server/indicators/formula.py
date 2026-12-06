"""Compile a closed subset of Tongdaxin and Tonghuashun expressions to Prism DSL."""

from __future__ import annotations

import ast
import re
from functools import reduce

_PUNCTUATION = str.maketrans("：；，（）＞＜＝", ":;,()><=")
_ASSIGN = re.compile(r"^([^\W\d]\w*)\s*(:=|:)\s*(.+)$", re.DOTALL)
_FORMULA_START = re.compile(
    r"^\s*(?:(?:MA|EMA|REF|CROSS|CROSSDOWN|HHV|LLV|COUNT|EXIST|BETWEEN)\s*\("
    r"|(?:C|O|H|L|V|CLOSE|OPEN|HIGH|LOW|VOL|VOLUME|AMOUNT)\s*[<>=+*/!-])",
    re.I,
)
_FIELDS = {
    "C": {"price": "close"},
    "CLOSE": {"price": "close"},
    "O": {"price": "open"},
    "OPEN": {"price": "open"},
    "H": {"price": "high"},
    "HIGH": {"price": "high"},
    "L": {"price": "low"},
    "LOW": {"price": "low"},
    "V": {"vol": 0},
    "VOL": {"vol": 0},
    "VOLUME": {"vol": 0},
    "AMOUNT": {"amount": 0},
}
_ARITHMETIC = {ast.Add: "add", ast.Sub: "sub", ast.Mult: "mul", ast.Div: "div"}
_COMPARISONS = {ast.Gt: "gt", ast.Lt: "lt", ast.GtE: "ge", ast.LtE: "le", ast.Eq: "eq", ast.NotEq: "eq"}
_WINDOW_OPERATIONS = {"REF": "ref", "HHV": "highest", "LLV": "lowest", "COUNT": "count", "EXIST": "within"}
_SIGNAL_OPERATIONS = {*_COMPARISONS.values(), "cross_up", "cross_down", "and", "or", "not", "within"}


def _source(text: str) -> str:
    return re.sub(r"\{[^{}]*\}", "", text.translate(_PUNCTUATION)).strip()


def looks_like_formula(text: str) -> bool:
    source = _source(text)
    if definition := _ASSIGN.match(source.split(";", 1)[0]):
        _, assignment, expression = definition.groups()
        return assignment == ":=" or not re.search(r"[\u3400-\u9fff]", expression)
    return bool(_FORMULA_START.match(source)) and not re.search(r"[\u3400-\u9fff]", source)


def _logic(operation: str, nodes: list[dict]) -> dict:
    return reduce(lambda a, b: {operation: [a, b]}, nodes)


def _window(node: dict, *, allow_zero: bool = False) -> int:
    value = node.get("const")
    minimum = 0 if allow_zero else 1
    if type(value) not in (int, float) or not minimum <= value <= 500 or value != int(value):
        raise ValueError("invalid formula window")
    return int(value)


def _call(name: str, args: list[dict]) -> dict:
    if len(args) == 2:
        if name in {"CROSS", "CROSSDOWN"}:
            return {"cross_up" if name == "CROSS" else "cross_down": args}
        if name in _WINDOW_OPERATIONS:
            return {_WINDOW_OPERATIONS[name]: [args[0], _window(args[1], allow_zero=name == "REF")]}
        if name in {"MA", "EMA"}:
            series, period = args[0], _window(args[1])
            if series == _FIELDS["C"]:
                return {name.lower(): period}
            if name == "MA" and series == _FIELDS["VOL"]:
                return {"ma_vol": period}
            return {"series_" + name.lower(): [series, period]}
    if name == "BETWEEN" and len(args) == 3:
        value, lower, upper = args
        return {"and": [{"ge": [value, lower]}, {"le": [value, upper]}]}
    raise ValueError("unsupported formula function")


def _compile(node: ast.AST, variables: dict[str, dict]) -> dict:
    match node:
        case ast.Constant(value=value) if type(value) in (int, float) and abs(value) < 1e30:
            return {"const": value}
        case ast.Name(id=name):
            return variables[name.upper()]
        case ast.Call(func=ast.Name(id=name), args=args, keywords=[]):
            return _call(name.upper(), [_compile(arg, variables) for arg in args])
        case ast.BinOp(left=left, op=operation, right=right):
            return {_ARITHMETIC[type(operation)]: [_compile(left, variables), _compile(right, variables)]}
        case ast.BoolOp(op=operation, values=values):
            return _logic(
                "and" if isinstance(operation, ast.And) else "or", [_compile(n, variables) for n in values]
            )
        case ast.UnaryOp(op=ast.Not(), operand=arg):
            return {"not": [_compile(arg, variables)]}
        case ast.UnaryOp(op=ast.USub(), operand=arg):
            value = _compile(arg, variables)
            return {"const": -value["const"]} if "const" in value else {"sub": [0, value]}
        case ast.Compare(left=left, ops=operations, comparators=comparators):
            items = [_compile(arg, variables) for arg in [left, *comparators]]
            conditions = []
            for op, a, b in zip(operations, items[:-1], items[1:], strict=True):
                comparison = {_COMPARISONS[type(op)]: [a, b]}
                conditions.append({"not": [comparison]} if isinstance(op, ast.NotEq) else comparison)
            return _logic("and", conditions)
    raise ValueError("unsupported formula expression")


def _check_size(node: dict) -> None:
    """Bound the expanded expression, including repeated references to assigned variables."""
    pending = [(node, 0)]
    remaining = 350
    while pending:
        current, depth = pending.pop()
        remaining -= 1
        if remaining < 0 or depth > 50:
            raise ValueError("formula too large")
        if isinstance(current, dict):
            pending.extend((value, depth + 1) for value in current.values())
        elif isinstance(current, list):
            pending.extend((value, depth + 1) for value in current)


def compile_formula(text: str) -> tuple[str, str, dict] | None:
    try:
        variables = dict(_FIELDS)
        last = None
        output = None
        for clause in re.split(r";|\n(?=[ \t]*[^\W\d]\w*\s*:)", _source(text)):
            if not (clause := clause.strip()):
                continue
            definition = _ASSIGN.fullmatch(clause)
            name, assignment, expression = definition.groups() if definition else ("", "", clause)
            expression = re.sub(r"\b(?:AND|OR|NOT)\b", lambda m: m[0].lower(), expression, flags=re.I)
            expression = re.sub(r"(?<![<!=>])=(?!=)", "==", expression.replace("<>", "!="))
            node = _compile(ast.parse(expression.strip(), mode="eval").body, variables)
            _check_size(node)
            if name:
                variables[name.upper()] = node
            last = (name, node)
            if assignment != ":=":
                output = last
        if output or last:
            name, node = output or last
            return name or "公式指标", "signal" if next(iter(node)) in _SIGNAL_OPERATIONS else "plot", node
    except (KeyError, SyntaxError, ValueError, RecursionError, OverflowError):
        return None
    return None


def formula_history(node: dict) -> int:
    """Count the initial bars needed for a valid value of a compiled expression."""
    operation, value = next(iter(node.items()))
    if operation in {"ma", "ma_vol"}:
        return value
    if not isinstance(value, list):
        return 1
    history = max(formula_history(child) for child in value if isinstance(child, dict))
    if operation in {"cross_up", "cross_down"}:
        return history + 1
    if operation == "ref":
        return history + value[1]
    if operation in {"series_ma", "highest", "lowest", "count", "within"}:
        return history + value[1] - 1
    return history
