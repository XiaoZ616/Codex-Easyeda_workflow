"""Local deterministic helpers. No EDA process or project configuration is loaded."""
import argparse
from collections import Counter
import copy
import csv
from decimal import Decimal, DecimalException, localcontext
import io
import json
import math
from pathlib import Path
import re
import sys

from .snapshot import normalize_page


def read_json(path):
    """Read strict UTF-8 JSON, rejecting duplicate keys and non-finite numbers."""
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError(f"Duplicate JSON key: {key}")
            result[key] = value
        return result

    def invalid(value):
        raise ValueError(f"Invalid JSON number: {value}")

    def finite_float(value):
        result = float(value)
        if not math.isfinite(result):
            invalid(value)
        return result

    return json.loads(Path(path).read_text(encoding="utf-8-sig"),
                      object_pairs_hook=pairs, parse_constant=invalid, parse_float=finite_float)


def parse_bom_csv(path, encoding=None):
    """Decode with BOM precedence, then compare all successful strict candidates."""
    data = Path(path).read_bytes()
    signatures = ((b"\xff\xfe\x00\x00", "utf-32"), (b"\x00\x00\xfe\xff", "utf-32"),
                  (b"\xef\xbb\xbf", "utf-8-sig"), (b"\xff\xfe", "utf-16"),
                  (b"\xfe\xff", "utf-16"))
    marked = next((codec for mark, codec in signatures if data.startswith(mark)), None)
    codecs = [marked or encoding] if marked or encoding else ["utf-8", "cp932", "gb18030"]
    decoded = {}
    for codec in codecs:
        try:
            decoded[codec] = data.decode(codec, errors="strict")
        except UnicodeDecodeError:
            continue
        except LookupError as error:
            raise ValueError(f"Unknown encoding: {codec}") from error
    if not decoded:
        raise ValueError("BOM CSV cannot be decoded strictly with the selected encodings")
    if len(set(decoded.values())) > 1:
        raise ValueError("Ambiguous BOM CSV encoding; specify encoding explicitly: " + ", ".join(decoded))
    selected, text = next(iter(decoded.items()))
    if "\x00" in text:
        raise ValueError("NUL is invalid in BOM CSV")
    try:
        rows = list(csv.reader(io.StringIO(text, newline=""), strict=True))
    except csv.Error as error:
        raise ValueError(f"Invalid CSV: {error}") from error
    if not rows or not rows[0] or any(not name.strip() for name in rows[0]):
        raise ValueError("CSV requires non-empty column names")
    headers = rows[0]
    if len(set(headers)) != len(headers):
        raise ValueError("Duplicate CSV column names")
    records = []
    for index, row in enumerate(rows[1:], 2):
        if len(row) != len(headers):
            raise ValueError(f"CSV record {index} has {len(row)} fields, expected {len(headers)}")
        records.append(dict(zip(headers, row)))
    return {"encoding": selected, "encoding_candidates": list(decoded),
            "columns": headers, "rows": records}


def _strings(values):
    if not isinstance(values, (list, tuple)) or any(
            not isinstance(value, str) or not value.strip() for value in values):
        raise ValueError("Expected an array of non-empty strings")
    return values


def designator_diff(left, right):
    """Case-sensitive multiset subtraction with exact input spelling."""
    a, b = Counter(_strings(left)), Counter(_strings(right))
    return {"equal": a == b, "left_only": dict(sorted((a - b).items())),
            "right_only": dict(sorted((b - a).items()))}


def net_member_diff(left, right):
    """Members are [component identity, pin identity] pairs in a shared scope."""
    def members(values):
        if not isinstance(values, (list, tuple)):
            raise ValueError("Expected an array of member pairs")
        result = set()
        for value in values:
            if len(_strings(value)) != 2:
                raise ValueError("Each member requires component and pin identities")
            result.add(tuple(value))
        return result

    a, b = members(left), members(right)
    return {"equal": a == b, "left_only": [list(v) for v in sorted(a - b)],
            "right_only": [list(v) for v in sorted(b - a)]}


PREFIXES = {"": 0, "p": -12, "n": -9, "u": -6, "µ": -6, "μ": -6,
            "m": -3, "k": 3, "M": 6, "G": 9}
BASE_UNITS = {"V": "voltage", "A": "current", "Ω": "resistance",
              "ohm": "resistance", "F": "capacitance", "H": "inductance",
              "Hz": "frequency", "s": "time", "W": "power"}
NUMBER = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"


def _unit(unit):
    if not isinstance(unit, str):
        raise ValueError("Unit must be a string")
    for base, dimension in BASE_UNITS.items():
        if unit.endswith(base) and unit[:-len(base)] in PREFIXES:
            return dimension, Decimal(10) ** PREFIXES[unit[:-len(base)]]
    raise ValueError(f"Unsupported unit: {unit}")


def _quantity(value):
    if not isinstance(value, str):
        raise ValueError("Quantity must be a numeric string with a unit")
    match = re.fullmatch(rf"\s*({NUMBER})\s*([^\s]+)\s*", value)
    if not match or len(match[1]) > 128:
        raise ValueError(f"Invalid quantity: {value}")
    amount = Decimal(match[1])
    if not amount.is_finite() or abs(amount.as_tuple().exponent) > 1000:
        raise ValueError("Quantity exponent is outside the supported range")
    dimension, scale = _unit(match[2])
    return amount * scale, dimension


def convert_unit(value, target_unit):
    """Return Decimal text at 50 significant digits; require matching dimensions."""
    with localcontext() as context:
        context.prec = 50
        amount, dimension = _quantity(value)
        target_dimension, scale = _unit(target_unit)
        if dimension != target_dimension:
            raise ValueError("Incompatible unit dimensions")
        return {"value": str(amount / scale), "unit": target_unit, "dimension": dimension}


def voltage_divider(vin, r1, r2):
    """Ideal unloaded divider, R1 above output and R2 between output and ground."""
    with localcontext() as context:
        context.prec = 50
        voltage, vd = _quantity(vin)
        upper, d1 = _quantity(r1)
        lower, d2 = _quantity(r2)
        if (vd, d1, d2) != ("voltage", "resistance", "resistance"):
            raise ValueError("Expected voltage, resistance, resistance")
        if upper <= 0 or lower <= 0:
            raise ValueError("Resistances must both be positive")
        return {"value": str(voltage * lower / (upper + lower)), "unit": "V"}


def normalize_local_page(kind, document, raw):
    """Reuse existing multipart mapping without mutating caller-owned input."""
    if kind not in ("schematic", "pcb"):
        raise ValueError("kind must be schematic or pcb")
    return normalize_page(kind, copy.deepcopy(document), copy.deepcopy(raw))


OPERATIONS = {"bom-csv": parse_bom_csv, "designator-diff": designator_diff,
              "net-member-diff": net_member_diff, "convert-unit": convert_unit,
              "voltage-divider": voltage_divider, "normalize-page": normalize_local_page}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=OPERATIONS)
    parser.add_argument("request", type=Path, help="UTF-8 JSON object containing function keyword arguments")
    args = parser.parse_args(argv)
    try:
        request = read_json(args.request)
        if not isinstance(request, dict):
            raise ValueError("Request must be a JSON object")
        result = OPERATIONS[args.operation](**request)
        print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
        return 0
    except (OSError, ValueError, TypeError, KeyError, DecimalException) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure") and not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
