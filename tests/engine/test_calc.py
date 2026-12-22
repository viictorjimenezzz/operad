"""`NumericCalcTool`: Decimal (34-digit) arithmetic over an `ast` whitelist; every rejection is a tool error."""

from __future__ import annotations

from decimal import Decimal

import pytest

from operad.tools.calc import NumericCalcTool, evaluate


@pytest.mark.parametrize("expr, want", [
    ("0.1 + 0.2", "0.3"), ("(1338 - 1015) / 1015 * 100", "31.82266009852216748768472906403941"),
    ("pct_change(100, 133.09)", "33.09"), ("pct_change(-10, -5)", "50"), ("cagr(100, 121, 2)", "10"), ("ratio(3, 4)", "0.75"),
    ("round(2.345, 2)", "2.35"), ("round(-2.5)", "-3"), ("sum([1.1, 2.2, 3.3])", "6.6"), ("max(1, -2 ** 2, 3)", "3"),
    ("min([4, 2.5])", "2.5"), ("abs(-1.5) * 2", "3"), ("10 ** 3", "1000"), ("1e3 - 1", "999"),
])  # fmt: skip
async def test_exact_results(expr, want):
    assert (await NumericCalcTool.respond({"expression": expr})) == {"result": want}


def test_precision_is_decimal_not_binary():
    assert evaluate("0.1 * 3") == Decimal("0.3") and evaluate("1 / 3") == Decimal("0." + "3" * 34)
    assert evaluate("123456789.123456789 * 1000") == Decimal("123456789123.456789")


@pytest.mark.parametrize("expr, why", [
    ("x + 1", "unsupported"), ("__import__('os')", "unsupported"), ("(1).real", "unsupported"),
    ("math.sqrt(2)", "unsupported"), ("max(x=1)", "unsupported"), ("1 % 2", "unsupported"), ("'a'", "unsupported"),
    ("True + 1", "booleans"), ("2 ** 100000", "exponent"), ("9 ** 9 ** 9", "exponent"), ("1 / 0", "division by zero"),
    ("-" * 40 + "1", "deeper"), ("1" * 501, "longer"), ("[1, 2]", "list"), ("(-8) ** 0.5", "undefined"), ("1 +", "invalid"),
    ("0 ** -1", "non-finite"), ("1e-999 * 1e-999", "Underflow"),
])  # fmt: skip
async def test_rejections_are_tool_errors(expr, why):
    out = await NumericCalcTool.respond({"expression": expr})
    assert set(out) == {"error"} and out["error"].startswith("ValueError") and why in out["error"]
