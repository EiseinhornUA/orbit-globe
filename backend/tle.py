"""Read two-line element sets (TLE) into the same record shape as OMM JSON,
so every orbit source goes through one merge. Pure functions."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

ALPHA5_LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ"  # I and O are not used; A = 10


def catalogue_number(field: str) -> int:
    """Columns 3-7 of a TLE line. Numbers above 99999 use a leading letter ("A0178" = 100178)."""
    field = field.strip()
    if field[:1] in ALPHA5_LETTERS:
        return (ALPHA5_LETTERS.index(field[0]) + 10) * 10000 + int(field[1:])
    return int(field)


def _assumed_decimal(field: str) -> float:
    """TLE shorthand such as ' 16538-3' for 0.16538e-3."""
    field = field.strip()
    if not field or set(field) <= {"0", "+", "-"}:
        return 0.0
    mantissa, exponent = field[:-2], field[-2:]
    sign = -1.0 if mantissa.startswith("-") else 1.0
    return sign * float("0." + mantissa.lstrip("+-")) * 10 ** int(exponent)


def _designator(field: str) -> str:
    """'98067A' -> '1998-067A'. The catalogue starts in 1957, so 57-99 are 19xx."""
    field = field.strip()
    if len(field) < 6 or not field[:5].isdigit():
        return ""
    year = int(field[:2])
    return f"{1900 + year if year >= 57 else 2000 + year}-{field[2:5]}{field[5:]}"


def _epoch(field: str) -> str:
    """'04236.56031392' (year, day of year with fraction) -> ISO, UTC."""
    year = int(field[:2])
    start = datetime(1900 + year if year >= 57 else 2000 + year, 1, 1, tzinfo=timezone.utc)
    moment = start + timedelta(days=float(field[2:]) - 1)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.%f")


def parse_tle_text(text: str) -> list[dict]:
    """Every well-formed element set in a 2-line or 3-line TLE file. Malformed sets are skipped."""
    records: list[dict] = []
    lines = [line.rstrip() for line in text.splitlines() if line.strip()]
    for index, line1 in enumerate(lines[:-1]):
        line2 = lines[index + 1]
        if not (line1.startswith("1 ") and line2.startswith("2 ")):
            continue
        name = lines[index - 1].strip() if index > 0 and lines[index - 1][:2] not in ("1 ", "2 ") else ""
        try:
            records.append({
                "OBJECT_NAME": name.removeprefix("0 "),
                "OBJECT_ID": _designator(line1[9:17]),
                "NORAD_CAT_ID": catalogue_number(line1[2:7]),
                "EPOCH": _epoch(line1[18:32]),
                "MEAN_MOTION_DOT": float(line1[33:43]),
                "MEAN_MOTION_DDOT": _assumed_decimal(line1[44:52]),
                "BSTAR": _assumed_decimal(line1[53:61]),
                "INCLINATION": float(line2[8:16]),
                "RA_OF_ASC_NODE": float(line2[17:25]),
                "ECCENTRICITY": float("0." + line2[26:33].strip()),
                "ARG_OF_PERICENTER": float(line2[34:42]),
                "MEAN_ANOMALY": float(line2[43:51]),
                "MEAN_MOTION": float(line2[52:63]),
            })
        except (ValueError, IndexError):
            continue
    return records
