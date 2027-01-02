"""Decimal strings at the generic-record boundary, without float coercion."""

import re
from decimal import Decimal

DECIMAL_MAX_LENGTH = 80
DECIMAL_PATTERN = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?", re.ASCII)


def decimal_value(value):
    """Keep the submitted representation; reject ambiguous or noncanonical input."""
    if (not isinstance(value, str) or not 1 <= len(value) <= DECIMAL_MAX_LENGTH
            or DECIMAL_PATTERN.fullmatch(value) is None):
        raise ValueError("十进制字段须为1至80字符的严格十进制字符串，不含空白、加号或指数。")
    result = Decimal(value)
    if result.is_zero() and value.startswith("-"):
        raise ValueError("十进制字段不能使用负零。")
    return result


def numeric_signature(value, kind):
    """Unify decimal equality while preserving the meaning of historical types."""
    if kind == "decimal":
        number = decimal_value(value)
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        number = Decimal(str(value))
    else:
        return None
    text = format(number, "f")
    return "0" if number == 0 else text.rstrip("0").rstrip(".") if "." in text else text
