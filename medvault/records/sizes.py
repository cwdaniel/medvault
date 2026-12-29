"""One finding of two reports, side by side. Every report writes a size in its own order (2.1 x 1.9 x 4.1 cm, 1.9 x 1.7 x 3.1 cm), so both
are put largest first, and the difference is worked out here and not by the AI."""
import re
from decimal import Decimal

_NUM, _UNIT, _BY = r"(\d*\.\d+|\d+)", r"(?:\s*(mm|cm)\b)?", r"\s*(?:[x×*]|by)\s*"
_NUMBERS = re.compile(r"\d*\.\d+|\d+")
_SIZE = re.compile(f"{_NUM}{_UNIT}{_BY}{_NUM}{_UNIT}(?:{_BY}{_NUM}{_UNIT})?", re.I)
_ONE = re.compile(rf"(?:(?:about|approximately|up to|~)\s*)?([+-]?(?:{_NUM[1:-1]}))\s*([a-z%/]*)", re.I)


def _read(text):
    """(numbers, largest first, unit, where they are) of a size, or of a value that is only a number. None for words."""
    found = list(_SIZE.finditer(text))
    if len(found) == 1:
        parts = found[0].groups()
        units = {u.lower() for u in parts[1::2] if u}
        return (sorted((Decimal(n) for n in parts[::2] if n), reverse=True), "".join(units), found[0].span()) if len(units) < 2 else None
    one = None if found else _ONE.fullmatch(text)
    return ([Decimal(one[1])], one[2], (0, len(text))) if one else None


def _write(text, numbers, unit, where):
    return text if len(numbers) == 1 else (text[:where[0]] + f"{' × '.join(map(str, numbers))} {unit}".strip() + text[where[1]:])


def copied(value, report):
    """Whether every number in it is in the report, too."""
    return {Decimal(n) for n in _NUMBERS.findall(value)} <= {Decimal(n) for n in _NUMBERS.findall(report)}


def side_by_side(name, before, now):
    """{name, before, now, says, by}, and whether a size has changed by at least 2 mm and a fifth, which counts whatever the AI thinks."""
    row = {"name": name, "before": before, "now": now, "says": "", "by": ""}
    if not before or not now:
        return row, False
    a, b = _read(before), _read(now)
    if not a or not b or len(a[0]) != len(b[0]):
        row["says"] = "Same" if before.casefold() == now.casefold() else "Changed"
        return row, False
    (x, unit, at), (y, unit_now, at_now) = a, b
    if {unit, unit_now} == {"mm", "cm"}:
        x = [n / 10 if unit_now == "cm" else n * 10 for n in x]
        before, unit, at = f"{' × '.join(map(str, x))} {unit_now}", unit_now, None
    row.update(before=_write(before, x, unit, at) if at else before, now=_write(now, y, unit_now, at_now))
    if unit.lower() != unit_now.lower():
        row["says"] = "Changed"
        return row, False
    steps = [n - m for m, n in zip(x, y)]
    if not any(steps):
        row["says"] = "Same"
        return row, False
    size = unit in ("mm", "cm")
    up, down = ("Larger", "Smaller") if size or len(x) > 1 else ("Higher", "Lower")
    row["says"] = up if min(steps) >= 0 else down if max(steps) <= 0 else "Changed"
    row["by"] = f"{', '.join(f'{s:+}' if s else '0' for s in steps)}{'' if unit == '%' else ' '}{unit}".strip()
    least = Decimal("0.2") if unit == "cm" else 2
    return row, size and any(abs(s) >= least and abs(s) * 5 >= m for s, m in zip(steps, x))
