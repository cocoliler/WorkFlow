"""Conservative check for explicit integer examples of a single affine formula."""
import json
import re
from decimal import Decimal
from fractions import Fraction

from .codes import Code, Finding

# Parse a bounded grammar, never evaluate arbitrary text. Ignore ambiguous rounding.
_FORMULA = re.compile(
    r"(?<![A-Za-z0-9_])[A-Za-z]\s*=\s*[A-Za-z]\s*[×*]\s*([0-9]{1,9})"
    r"(?:\s*/\s*([1-9][0-9]{0,8}))?\s*([+-])\s*([0-9]{1,9})"
    r"(?=\s*(?:计算|换算|显示|输出|保留|并显示|并保留|[。，；,;]|$))")
_EXAMPLE = re.compile(
    r"""(?:^|[，；。])\s*(?:输入\s*)?(?P<quote>['"‘“]?)(?P<inputs>-?[0-9]{1,9}(?:、-?[0-9]{1,9})*)(?P<end>['"’”]?)"""
    r"\s*(?:\(含?前导零\)|（含?前导零）)?\s*(?:解析为\s*(?P<parsed>-?[0-9]{1,9})\s*并)?"
    r"""(?:点击(?:按钮)?(?:后)?)?\s*显示\s*(?P<out>['"‘“]?)(?P<result>-?[0-9]{1,12}(?:\.[0-9]{1,8})?)"""
    r"""\s*(?P<unit>°?[A-Za-z])?(?P<close>['"’”]?)(?=[。，；]|$)""")
_QUOTES = {"": "", "'": "'", '"': '"', "‘": "’", "“": "”"}


# One named integer input and one named result, with an explicit reference value.
# Do not guess a rate from examples or execute expressions supplied by a model.
_OFFSET_FORMULA = re.compile(
    r"(?<![\w.])([A-Za-z_]\w{0,31})\s*=\s*(-?\d{1,9})\s*([+-])\s*(\d{1,9})\s*[*×]"
    r"\s*\(\s*([A-Za-z_]\w{0,31})\s*-\s*(\d{1,9})\s*\)(?=\s*(?:[。；，,;]|$))")


def _unique_object(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("duplicate example key")
    return dict(pairs)


def _json_example(line):
    # Parse complete examples only. Nested results are allowed; explanations and
    # partial, duplicate-key or mixed examples require independent review.
    try:
        raw, response = line.strip().removeprefix("输入").split("返回")
        source = json.loads(raw, object_pairs_hook=_unique_object)
        result = json.loads(response.rstrip("。；"), object_pairs_hook=_unique_object)
        if isinstance(source, dict) and isinstance(result, dict):
            return source, result.get("result", result)
    except (ValueError, RecursionError):
        pass
    return {}, {}


def incomplete_json_example(line):
    """Only standalone JSON-in/JSON-out examples. Skip prose and placeholder expressions."""
    if line.count("返回") != 1:
        return False
    source, raw = (part.strip() for part in line.split("返回"))
    raw = raw.removesuffix("。")
    if not raw.startswith('{"') or not re.search(r'(?:\d|true|false|null|"|\})\s*\}*$', raw):
        return False
    try:
        if not isinstance(json.loads(source.removeprefix("输入").strip()), dict):
            return False
    except (ValueError, RecursionError):
        return False
    try:
        json.loads(raw)
    except json.JSONDecodeError as exc:
        return exc.pos == len(raw) and "delimiter" in exc.msg
    except (ValueError, RecursionError):
        pass
    return False


def _offset_checks(req, groups):
    matches = _OFFSET_FORMULA.findall(req.text)
    if len(matches) != 1:
        return
    key, initial, sign, rate, arg, offset = matches[0]
    for path, criteria in groups:
        for position, line in enumerate(criteria):
            source, result = _json_example(line)
            if not isinstance(result, dict) or type(source.get(arg)) is not int or type(result.get(key)) is not int:
                continue
            expected = int(initial) + int(sign + rate) * (source[arg] - int(offset))
            if result[key] != expected:
                yield Finding(Code.INVALID_VALUE, f"{path}/{position}",
                              f"按正文公式，{arg}={source[arg]} 时 {key} 应为 {expected}，请核对验收样例",
                              requirement_id=req.requirement_id)


def numeric_findings(draft):
    sections = [("/acceptance_criteria", draft.acceptance_criteria, None)]
    sections.extend((f"/requirements/{n}/acceptance_criteria", req.acceptance_criteria, req.requirement_id)
                    for n, req in enumerate(draft.requirements))
    for path, entries, rid in sections:
        for n, line in enumerate(entries):
            if isinstance(line, str) and incomplete_json_example(line):
                yield Finding(Code.INVALID_VALUE, f"{path}/{n}", "JSON 返回示例未闭合，请核对括号", requirement_id=rid)
    formulas = [_FORMULA.findall(req.text) for req in draft.requirements]
    for index, matches in enumerate(formulas):
        req = draft.requirements[index]
        groups = [(f"/requirements/{index}/acceptance_criteria", req.acceptance_criteria)]
        if len(draft.requirements) == 1:
            groups.append(("/acceptance_criteria", draft.acceptance_criteria))
        if not matches:
            yield from _offset_checks(req, groups)
        if len(matches) != 1 or _OFFSET_FORMULA.search(req.text):
            continue
        # A single formula may be defined in one requirement and exercised
        # in another. Only share it for examples with the same explicit unit.
        shared_unit = None
        if len(draft.requirements) > 1 and sum(map(len, formulas)) == 1:
            units = set(re.findall(r"°[A-Za-z]", req.text))
            if len(units) == 1 and not any(_OFFSET_FORMULA.search(row.text) for row in draft.requirements):
                shared_unit, = units
                groups.extend((path, entries) for path, entries, owner in sections if owner != req.requirement_id)
        factor, divisor, sign, offset = matches[0]
        scale = Fraction(int(factor), int(divisor or 1))
        for path, criteria in groups:
            for position, line in enumerate(criteria):
                for example in _EXAMPLE.finditer(line):
                    if _QUOTES[example["quote"]] != example["end"] or _QUOTES[example["out"]] != example["close"]:
                        continue
                    if shared_unit and path != groups[0][0] and example["unit"] != shared_unit:
                        continue
                    inputs, result = example["inputs"], example["result"]
                    if example["parsed"] is not None:
                        if "、" in inputs:
                            continue
                        if int(inputs) != int(example["parsed"]):
                            yield Finding(Code.INVALID_VALUE, f"{path}/{position}",
                                          f"输入 {inputs} 按十进制应解析为 {int(inputs)}，请核对验收样例",
                                          requirement_id=rid)
                            continue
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
