"""Strict data validation and a deliberately small expression interpreter.

Expressions are parsed into Python AST after token-by-token translation. Only
explicit node types and pure functions are interpreted; Python execution,
attribute access to objects, subscripting, methods and comprehensions do not run.
"""
from __future__ import annotations

import ast
import copy
import operator
import re
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from functools import lru_cache
from urllib.parse import urlsplit

from .contracts import PlatformError

NUMERIC_TYPES = frozenset({"money", "qty", "rate", "number", "percent", "int", "rating"})
DECIMAL_TYPES = NUMERIC_TYPES - {"int"}
_TOKEN = re.compile(r"\s+|'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"|\d+(?:\.\d+)?|\$?[A-Za-z_][A-Za-z_0-9]*|&&|\|\||===|!==|==|!=|>=|<=|[!<>+*/%().,\-]")
_MISSING = object()


def issue(path: str, code: str, message: str):
    raise PlatformError(422, "VALIDATION_FAILED", message,
                        fields=[{"field": path, "code": code, "message": message}])


def empty(value) -> bool:
    return value is None or value == "" or isinstance(value, list) and not value


def decimal_value(value, path: str = "value", *, internal: bool = False) -> Decimal:
    if isinstance(value, bool) or isinstance(value, float) or value is None:
        issue(path, "decimal", "精确数值必须使用十进制字符串或整数，不能使用浮点值")
    if isinstance(value, Decimal):
        number = value
    elif isinstance(value, (str, int)) and re.fullmatch(r"[+-]?\d+(?:\.\d+)?", str(value)):
        try:
            number = Decimal(str(value))
        except InvalidOperation:
            issue(path, "decimal", "不是有效十进制数值")
    else:
        issue(path, "decimal", "不是有效十进制数值")
    if not number.is_finite() or len(number.as_tuple().digits) > 38 or abs(number.as_tuple().exponent) > 12:
        issue(path, "precision", "数值超出38位有效数字或12位小数范围")
    return number


def decimal_text(value: Decimal) -> str:
    if value == 0:
        return "0"
    return format(value, "f").rstrip("0").rstrip(".") if value.as_tuple().exponent < 0 else format(value, "f")


def _numeric(value) -> Decimal:
    if value is None or value == "":
        return Decimal(0)
    if isinstance(value, bool):
        return Decimal(int(value))
    return decimal_value(value)


def expression_values(fields, row):
    """Restore numeric semantics without modifying a stored document or its codes."""
    values = dict(row)
    for field in fields:
        key = field["key"]
        if field["type"] in NUMERIC_TYPES and values.get(key) not in (None, ""):
            values[key] = decimal_value(values[key], key)
    return values


_ARITY = {"TODAY": 0, "LEN": 1, "DATEDIFF": 2, "ROUND": 2, "SUMPRODUCT": 2, "IF": 3}
_NODES = (ast.Expression, ast.Constant, ast.Name, ast.Load, ast.Attribute, ast.UnaryOp, ast.Not, ast.USub,
          ast.UAdd, ast.BoolOp, ast.And, ast.Or, ast.BinOp, ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Mod,
          ast.Compare, ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.Call)


def compile_expression(expression: str) -> ast.Expression:
    if not isinstance(expression, str) or len(expression) > 4096:
        raise PlatformError(422, "EXPRESSION_INVALID", "表达式长度无效")
    return _compile(expression)


@lru_cache(maxsize=1024)
def _compile(expression: str) -> ast.Expression:
    # Only validated syntax is shared. Values, permissions and results are
    # never cached, even when different tenants use the same formula.
    out, end = [], 0
    translations = {"&&": " and ", "||": " or ", "!": " not ", "===": "==", "!==": "!=",
                    "true": "True", "false": "False", "null": "None"}
    for match in _TOKEN.finditer(expression):
        if match.start() != end:
            raise PlatformError(422, "EXPRESSION_INVALID", "表达式含不支持的符号")
        token = match.group()
        out.append(translations.get(token, "ctx_" + token[1:] if token.startswith("$") else token))
        end = match.end()
    if end != len(expression):
        raise PlatformError(422, "EXPRESSION_INVALID", "表达式含不支持的符号")
    source = "".join(out).strip()
    try:
        tree = ast.parse(source, mode="eval")
    except (SyntaxError, RecursionError) as exc:
        raise PlatformError(422, "EXPRESSION_INVALID", "表达式语法无效") from exc
    if sum(1 for _ in ast.walk(tree)) > 512:
        raise PlatformError(422, "EXPRESSION_INVALID", "表达式过于复杂")
    for node in ast.walk(tree):
        if (not isinstance(node, _NODES)
                or isinstance(node, ast.Name) and node.id.startswith("_")
                or isinstance(node, ast.Attribute) and node.attr.startswith("_")
                or isinstance(node, ast.Constant) and not isinstance(node.value, (int, float, str, type(None)))):
            raise PlatformError(422, "EXPRESSION_UNSUPPORTED", "表达式含未许可操作")
        if isinstance(node, ast.Call):
            name = node.func.id if isinstance(node.func, ast.Name) else None
            if (node.keywords or (name not in {"SUM", "MAX", "MIN"}
                                 and _ARITY.get(name) != len(node.args))):
                raise PlatformError(422, "EXPRESSION_UNSUPPORTED", "不支持该函数或参数数量")
        if isinstance(node, ast.Constant) and type(node.value) in (int, float):
            decimal_value(ast.get_source_segment(source, node), "expression")
    tree._source = source
    return tree


def evaluate(expression: str, scope: dict, *, today: str | None = None):
    tree = compile_expression(expression)
    source = tree._source
    current_day = today or date.today().isoformat()
    operators = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
                 ast.Div: operator.truediv, ast.Mod: operator.mod}
    comparisons = {ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Lt: operator.lt,
                   ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge}

    def visit(node, depth=0):
        if depth > 64:
            raise PlatformError(422, "EXPRESSION_INVALID", "表达式嵌套过深")
        call = lambda child: visit(child, depth + 1)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
                return Decimal(ast.get_source_segment(source, node))
            if isinstance(node.value, (str, bool)) or node.value is None:
                return node.value
        elif isinstance(node, ast.Name) and not node.id.startswith("_"):
            return scope.get(node.id.removeprefix("ctx_") if node.id.startswith("ctx_") else node.id)
        elif isinstance(node, ast.Attribute) and not node.attr.startswith("_"):
            base = call(node.value)
            if isinstance(base, dict):
                return base.get(node.attr)
            if isinstance(base, list) and all(isinstance(row, dict) for row in base):
                return [row.get(node.attr) for row in base]
        elif isinstance(node, ast.UnaryOp):
            value = call(node.operand)
            if isinstance(node.op, ast.Not):
                return not bool(value)
            if isinstance(node.op, ast.USub):
                return -_numeric(value)
            if isinstance(node.op, ast.UAdd):
                return _numeric(value)
        elif isinstance(node, ast.BoolOp):
            if isinstance(node.op, ast.And):
                return all(bool(call(part)) for part in node.values)
            if isinstance(node.op, ast.Or):
                return any(bool(call(part)) for part in node.values)
        elif isinstance(node, ast.BinOp) and type(node.op) in operators:
            return operators[type(node.op)](_numeric(call(node.left)), _numeric(call(node.right)))
        elif isinstance(node, ast.Compare):
            left = call(node.left)
            for op, rhs in zip(node.ops, node.comparators):
                right = call(rhs)
                if type(op) not in comparisons:
                    break
                if isinstance(left, Decimal) or isinstance(right, Decimal):
                    if left is not None and right is not None:
                        left, right = _numeric(left), _numeric(right)
                if not comparisons[type(op)](left, right):
                    return False
                left = right
            else:
                return True
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
            name = node.func.id
            if name == "IF" and len(node.args) == 3:
                return call(node.args[1] if call(node.args[0]) else node.args[2])
            args = [call(arg) for arg in node.args]
            if name == "TODAY" and not args:
                return current_day
            if name == "LEN" and len(args) == 1 and isinstance(args[0], (list, str, dict)):
                return Decimal(len(args[0]))
            if name == "DATEDIFF" and len(args) == 2:
                return Decimal((date.fromisoformat(args[0][:10]) - date.fromisoformat(args[1][:10])).days)
            if name == "ROUND" and len(args) == 2:
                digits = int(_numeric(args[1]))
                if digits < 0 or digits > 12 or _numeric(args[1]) != digits:
                    raise ValueError("ROUND precision")
                return _numeric(args[0]).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
            if name in {"SUM", "MAX", "MIN"}:
                values = [_numeric(item) for arg in args for item in (arg if isinstance(arg, list) else [arg])]
                return sum(values, Decimal(0)) if name == "SUM" else (max(values, default=Decimal(0)) if name == "MAX" else min(values, default=Decimal(0)))
            if name == "SUMPRODUCT" and len(args) == 2 and all(isinstance(a, list) for a in args):
                if len(args[0]) != len(args[1]):
                    raise ValueError("SUMPRODUCT lengths")
                return sum((_numeric(a) * _numeric(b) for a, b in zip(*args)), Decimal(0))
        raise PlatformError(422, "EXPRESSION_UNSUPPORTED", "表达式含未许可操作")

    try:
        with localcontext() as ctx:
            ctx.prec = 60
            return visit(tree.body)
    except PlatformError:
        raise
    except (ValueError, TypeError, ArithmeticError, AttributeError) as exc:
        raise PlatformError(422, "EXPRESSION_INVALID", "表达式计算失败") from exc


def normalize(field: dict, value, path: str | None = None):
    path = path or field["key"]
    if value is None or value == "":
        return None
    kind = field["type"]
    if kind in NUMERIC_TYPES:
        number = decimal_value(value, path)
        if kind == "int":
            if number != number.to_integral_value():
                issue(path, "integer", "必须为整数")
            result = int(number)
        else:
            result = decimal_text(number)
        if "min" in field and number < Decimal(str(field["min"])):
            issue(path, "min", f"不能小于 {field['min']}")
        if "max" in field and number > Decimal(str(field["max"])):
            issue(path, "max", f"不能大于 {field['max']}")
        return result
    if kind == "bool":
        if not isinstance(value, bool):
            issue(path, "boolean", "必须为布尔值")
        return value
    if kind in {"tags", "multi", "file"}:
        if not isinstance(value, list) or len(value) > 100:
            issue(path, "array", "必须为最多100项的数组")
        if any(not isinstance(item, str) or not item or len(item) > 500 for item in value):
            issue(path, "array", "数组各项必须为非空字符串")
        if kind == "multi" and any(item not in {opt["value"] for opt in field.get("options", [])} for item in value):
            issue(path, "option", "包含无效选项")
        return list(dict.fromkeys(value))
    if kind == "json":
        if not isinstance(value, (dict, list)):
            issue(path, "json", "必须为JSON对象或数组")
        _validate_json(value, path)
        return copy.deepcopy(value)
    if kind == "geo":
        if not isinstance(value, dict) or set(value) - {"lat", "lng", "accuracy", "label"} or not {"lat", "lng"}.issubset(value):
            issue(path, "geo", "坐标须包含lat和lng")
        try:
            lat, lng = Decimal(str(value["lat"])), Decimal(str(value["lng"]))
            if not lat.is_finite() or not lng.is_finite() or abs(lat) > 90 or abs(lng) > 180:
                raise ValueError()
        except (ValueError, InvalidOperation):
            issue(path, "geo", "经纬度超出范围")
        return copy.deepcopy(value)
    if not isinstance(value, str):
        issue(path, "string", "必须为字符串")
    value = value.strip()
    if len(value) > field.get("maxLength", 20000 if kind == "textarea" else 500):
        issue(path, "length", "字段超过长度上限")
    if field.get("pattern") and not re.search(field["pattern"], value):
        issue(path, "pattern", field.get("patternMsg", "字段格式无效"))
    if kind == "enum" and value not in {opt["value"] for opt in field.get("options", [])}:
        issue(path, "option", "不是有效选项")
    try:
        if kind == "date":
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
                raise ValueError()
            date.fromisoformat(value)
        elif kind == "datetime":
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                raise ValueError()
        elif kind == "time":
            if not re.fullmatch(r"\d{2}:\d{2}", value):
                raise ValueError()
            time.fromisoformat(value)
        elif kind == "url":
            parts = urlsplit(value)
            if parts.scheme not in {"http", "https"} or not parts.hostname:
                raise ValueError()
        elif kind == "color" and not re.fullmatch(r"#[0-9A-Fa-f]{6}(?:[0-9A-Fa-f]{2})?", value):
            raise ValueError()
    except ValueError:
        issue(path, kind, "日期、时间或链接格式无效")
    return value


def _validate_json(value, path, depth=0):
    if depth > 20:
        issue(path, "json", "JSON嵌套层数过深")
    if isinstance(value, dict):
        if len(value) > 200 or any(not isinstance(k, str) for k in value):
            issue(path, "json", "JSON对象结构无效")
        for item in value.values():
            _validate_json(item, path, depth + 1)
    elif isinstance(value, list):
        if len(value) > 1000:
            issue(path, "json", "JSON数组过大")
        for item in value:
            _validate_json(item, path, depth + 1)
    elif not isinstance(value, (str, int, bool, type(None))):
        issue(path, "json", "JSON值类型无效；精确数值请使用字符串")


def compute_formulas(defn: dict, record: dict, *, today: str):
    def apply(fields, holder, parent=None):
        formulas = {f["key"]: f for f in fields if f.get("formula")}
        done, visiting = set(), set()

        def compute(key):
            if key in done:
                return
            if key in visiting:
                raise PlatformError(422, "FORMULA_CYCLE", "公式存在循环依赖")
            visiting.add(key)
            f = formulas[key]
            tree = compile_expression(f["formula"])
            for name in {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} & formulas.keys():
                compute(name)
            scope = expression_values(fields, holder)
            scope["parent"] = expression_values(defn["fields"], parent) if parent is not None else None
            value = evaluate(f["formula"], scope, today=today)
            holder[key] = normalize(f, value)
            visiting.remove(key)
            done.add(key)

        for key in formulas:
            compute(key)

    if defn.get("lines"):
        for row in record.get("lines", []):
            apply(defn["lines"]["fields"], row, record)
    apply(defn["fields"], record)


def validate_required(defn: dict, record: dict, *, today: str):
    def check(fields, holder, prefix=""):
        scope = expression_values(defn["fields"], record)
        if holder is not record:
            scope.update(expression_values(fields, holder))
        for field in fields:
            if field.get("system") or field.get("formula"):
                continue
            if field.get("showIf") and not evaluate(field["showIf"], scope, today=today):
                holder.pop(field["key"], None)
                continue
            required = field.get("required") or (field.get("requiredIf") and evaluate(field["requiredIf"], scope, today=today))
            if required and empty(holder.get(field["key"])):
                issue(prefix + field["key"], "required", f"请填写{field['label']}")

    check(defn["fields"], record)
    if defn.get("lines"):
        lines = record.get("lines", [])
        if len(lines) < defn["lines"].get("min", 0):
            issue("lines", "min_lines", "明细行数不足")
        for index, row in enumerate(lines):
            check(defn["lines"]["fields"], row, f"lines.{index}.")
