"""Conservative check for explicit integer examples of a single affine formula."""
import re
from decimal import Decimal
from fractions import Fraction

from .codes import Code, Finding

# Parse a bounded grammar, never evaluate arbitrary text. Ignore ambiguous rounding.
_FORMULA = re.compile(
    r"(?<![A-Za-z0-9_])[A-Za-z]\s*=\s*[A-Za-z]\s*[×*]\s*([0-9]{1,9})"
    r"(?:\s*/\s*([1-9][0-9]{0,8}))?\s*([+-])\s*([0-9]{1,9})"
    r"(?=\s*(?:计算|换算|[。，；,;]|$))")
_EXAMPLE = re.compile(
    r"(?:^|[，；。])\s*(?:输入\s*)?(-?[0-9]{1,9}(?:、-?[0-9]{1,9})*)\s*显示\s*"
    r"(-?[0-9]{1,12}(?:\.[0-9]{1,8})?)\s*(?:°?[A-Za-z])?(?=[。，；]|$)")


def numeric_findings(draft):
    formulas = [_FORMULA.findall(req.text) for req in draft.requirements]
    for index, matches in enumerate(formulas):
        if len(matches) != 1:
            continue
        factor, divisor, sign, offset = matches[0]
        scale = Fraction(int(factor), int(divisor or 1))
        req = draft.requirements[index]
        groups = [(f"/requirements/{index}/acceptance_criteria", req.acceptance_criteria)]
        if len(draft.requirements) == 1:
            groups.append(("/acceptance_criteria", draft.acceptance_criteria))
        for path, criteria in groups:
            for position, line in enumerate(criteria):
                for inputs, result in _EXAMPLE.findall(line):
                    precision = len(result.partition(".")[2])
                    for value in inputs.split("、"):
                        expected = int(value) * scale + int(sign + offset)
                        scaled = expected * 10**precision
                        if scaled.denominator != 1 or expected == Fraction(result):
                            continue
                        correct = Decimal(scaled.numerator).scaleb(-precision)
                        yield Finding(Code.INVALID_VALUE, f"{path}/{position}",
                                      f"输入 {value} 按公式应为 {correct}，验收写为 {result}，请同步更正明细和摘要",
                                      requirement_id=req.requirement_id)
                        break
