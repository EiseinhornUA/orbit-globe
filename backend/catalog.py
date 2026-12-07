"""Merge the public space catalogues into one file for the globe.

Inputs
- SATCAT (CelesTrak ``satcat.csv``): identity of every catalogued object.
- GP element sets (CelesTrak and Space-Track, OMM JSON): the orbit of each
  object that has a public one.
- Group membership (CelesTrak named groups): used as tags.

Output: ``build_catalog`` returns ``{"fields", "objects", "stats", ...}`` where
``objects`` is a list of rows in ``FIELDS`` order. Pure functions only; all
network access lives in ``sources.py``.
"""
from __future__ import annotations

import csv
import io
import math
import re
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Iterable

MU_KM3_S2 = 398600.4418
EARTH_RADIUS_KM = 6378.137
STALE_AFTER_DAYS = 30.0

FIELDS = [
    "id", "name", "intl", "type", "status", "owner", "launch", "site", "rcs",
    "orbit", "family", "tags", "src", "epoch",
    "n", "e", "i", "raan", "argp", "ma", "bstar", "ndot", "nddot",
    "perigee", "apogee", "period", "stale",
    # When the orbit was last measured, if that is earlier than ``epoch``
    # (a measured orbit carried forward by calculation). Otherwise null.
    "observed",
]

# Name patterns for constellations and series. First match wins.
FAMILY_PATTERNS: list[tuple[str, str]] = [
    ("Starlink", r"\bSTARLINK\b"),
    ("OneWeb", r"\bONEWEB\b"),
    ("Kuiper", r"\bKUIPER\b"),
    ("Qianfan", r"\bQIANFAN\b"),
    ("Guowang", r"\b(HULIANWANG|GUOWANG)\b"),
    ("Iridium", r"\bIRIDIUM\b"),
    ("Globalstar", r"\bGLOBALSTAR\b"),
    ("Orbcomm", r"\bORBCOMM\b"),
    ("GPS", r"\b(NAVSTAR|GPS)\b"),
    ("GLONASS", r"\bGLONASS\b"),
    ("BeiDou", r"\bBEIDOU\b"),
    ("Galileo", r"\b(GALILEO|GSAT0\d{3})\b"),
    ("Planet", r"\b(FLOCK|DOVE|SKYSAT|PELICAN)\b"),
    ("Spire", r"\bLEMUR\b"),
    ("Yaogan", r"\bYAOGAN\b"),
    ("Jilin", r"\bJILIN\b"),
    ("Cosmos", r"\bCOSMOS\b"),
    ("USA", r"^USA \d+"),
    ("Intelsat", r"\bINTELSAT\b"),
    ("SES / O3b", r"\b(SES|O3B|ASTRA)\b"),
    ("Eutelsat", r"\bEUTELSAT\b"),
    ("ISS", r"^ISS\b|\bISS \("),
]
_FAMILY_RE = [(name, re.compile(rx)) for name, rx in FAMILY_PATTERNS]

# Programmes that are publicly described as military. This is a name match, not
# an authoritative flag: no public catalogue carries one. Kept conservative.
MILITARY_NAME_RE = re.compile(
    r"^USA \d+|\bNROL\b|\bDSP\b|\bSBIRS\b|\bWGS\b|\bAEHF\b|\bMUOS\b|\bMILSTAR\b"
    r"|\bDMSP\b|\bNOSS\b|\bUFO \d|\bFLTSATCOM\b|\bDSCS\b|\bGSSAP\b|\bSTSS\b"
    r"|\bYAOGAN\b|\bCOSMOS 2\d{3}\b|\bSKYNET\b|\bSICRAL\b|\bSYRACUSE\b|\bHELIOS [12]"
    r"|\bCSO-\d|\bSAR-LUPE\b|\bSARAH\b|\bOFEQ\b|\bCOSMO-SKYMED\b|\bMERIDIAN\b"
    r"|\bSPAINSAT\b|\bXTAR\b|\bSDS\b|\bTRANCHE\b|\bSDA\b"
)


def to_float(value: Any) -> float | None:
    """Parse a number that may arrive as str (Space-Track) or float (CelesTrak)."""
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


EPOCH_FORMAT = "%Y-%m-%dT%H:%M:%S.%f"


def parse_epoch(text: str) -> datetime:
    """OMM epochs are UTC, usually without a zone suffix. Raises ValueError on anything else."""
    return datetime.fromisoformat(text.strip().removesuffix("Z")).replace(tzinfo=timezone.utc)


def parse_satcat(csv_text: str) -> dict[int, dict[str, str]]:
    """All SATCAT rows keyed by NORAD id."""
    return {int(r["NORAD_CAT_ID"]): r for r in csv.DictReader(io.StringIO(csv_text))}


def in_earth_orbit(row: dict[str, str]) -> bool:
    """Catalogued as orbiting Earth and not decayed."""
    return not row["DECAY_DATE"] and row["ORBIT_CENTER"] == "EA" and row["ORBIT_TYPE"] == "ORB"


def is_docked(row: dict[str, str]) -> bool:
    """Attached to another object (for example a capsule on the ISS)."""
    return not row["DECAY_DATE"] and row["ORBIT_TYPE"] == "DOC"


def normalise_gp(record: dict[str, Any], source: str) -> dict[str, Any] | None:
    """One OMM record as floats. Returns None if it cannot be propagated."""
    norad = to_float(record.get("NORAD_CAT_ID"))
    mean_motion = to_float(record.get("MEAN_MOTION"))
    ecc = to_float(record.get("ECCENTRICITY"))
    try:
        # One spelling for every source: the browser reads this string too.
        epoch = parse_epoch(str(record.get("EPOCH") or "")).strftime(EPOCH_FORMAT)
    except ValueError:
        return None
    angles = [to_float(record.get(key)) or 0.0 for key in
              ("INCLINATION", "RA_OF_ASC_NODE", "ARG_OF_PERICENTER", "MEAN_ANOMALY", "BSTAR",
               "MEAN_MOTION_DOT", "MEAN_MOTION_DDOT")]
    numbers = [norad, mean_motion, ecc, *angles]
    # isfinite also rejects NaN, which would otherwise pass every comparison below
    # and make the whole catalogue file unreadable in a browser.
    if any(v is None or not math.isfinite(v) for v in numbers) or mean_motion <= 0 or not 0 <= ecc < 1:
        return None
    try:
        observed = parse_epoch(str(record["OBSERVED_EPOCH"])).strftime(EPOCH_FORMAT) if record.get("OBSERVED_EPOCH") else None
    except ValueError:
        observed = None
    inclination, raan, argp, mean_anomaly, bstar, ndot, nddot = angles
    return {
        "id": int(norad),
        "name": (record.get("OBJECT_NAME") or "").strip(),
        "intl": (record.get("OBJECT_ID") or "").strip(),
        "src": source,
        "epoch": epoch,
        "observed": observed,
        "n": mean_motion,
        "e": ecc,
        "i": inclination,
        "raan": raan,
        "argp": argp,
        "ma": mean_anomaly,
        "bstar": bstar,
        "ndot": ndot,
        "nddot": nddot,
    }


Batches = Iterable[tuple[str, list[dict[str, Any]]]]


def merge_gp(batches: Batches, fallback_batches: Batches = ()) -> dict[int, dict[str, Any]]:
    """Newest epoch wins per object across ``batches`` (official sources).

    ``fallback_batches`` (unofficial sources such as hobbyist observers) are
    used only for objects no official source has an orbit for, however new
    their epoch is."""
    def newest(groups: Batches) -> dict[int, dict[str, Any]]:
        best: dict[int, dict[str, Any]] = {}
        for source, records in groups:
            for record in records:
                gp = normalise_gp(record, source)
                if gp is None:
                    continue
                held = best.get(gp["id"])
                if held is None or parse_epoch(gp["epoch"]) > parse_epoch(held["epoch"]):
                    best[gp["id"]] = gp
        return best

    official = newest(batches)
    return {**newest(fallback_batches), **official}


def orbit_shape(mean_motion_rev_day: float, ecc: float) -> tuple[float, float, float]:
    """(perigee km, apogee km, period min) above the equatorial radius."""
    n_rad_s = mean_motion_rev_day * 2 * math.pi / 86400.0
    sma = (MU_KM3_S2 / n_rad_s**2) ** (1 / 3)
    return (
        round(sma * (1 - ecc) - EARTH_RADIUS_KM, 1),
        round(sma * (1 + ecc) - EARTH_RADIUS_KM, 1),
        round(1440.0 / mean_motion_rev_day, 2),
    )


def orbit_class(perigee: float | None, apogee: float | None, period: float | None) -> str:
    """LEO / MEO / GEO / HEO / HIGH, or '' when the shape is unknown."""
    if perigee is None or apogee is None or period is None:
        return ""
    sma = (perigee + apogee) / 2 + EARTH_RADIUS_KM
    ecc = (apogee - perigee) / (2 * sma) if sma > 0 else 0.0
    if 1400 <= period <= 1470 and ecc < 0.02:
        return "GEO"
    if apogee < 2000:
        return "LEO"
    if ecc >= 0.25:
        return "HEO"
    if apogee < 35586:
        return "MEO"
    return "HIGH"


def family_of(name: str) -> str:
    upper = name.upper()
    for family, pattern in _FAMILY_RE:
        if pattern.search(upper):
            return family
    return ""


SIMULATED_TYPE = "SIM"
# Source label of orbits whose shape is real but whose position is invented.
SHAPE_ONLY_SOURCE = "gcat-shape"


def build_catalog(
    satcat: dict[int, dict[str, str]],
    gp: dict[int, dict[str, Any]],
    group_members: dict[str, set[int]],
    now: datetime,
    simulated: list[dict[str, Any]] | None = None,
    shape_only: dict[int, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Join identity, orbit and tags. See module docstring for the shape.

    ``shape_only`` element sets (real orbit size and tilt, invented position;
    see ``simulate.py``) are used for catalogued objects no source has an
    orbit for. ``simulated`` element sets are appended as rows of type
    ``SIM``. Neither is ever counted as drawn."""
    shape_only = shape_only or {}
    objects: list[list[Any]] = []
    in_orbit_ids = {i for i, row in satcat.items() if in_earth_orbit(row)}
    decayed_ids = {i for i, row in satcat.items() if row["DECAY_DATE"]}
    docked = sum(1 for row in satcat.values() if is_docked(row))

    # Objects with an orbit that the catalogue says are gone are dropped;
    # objects with an orbit that the catalogue does not list yet are kept.
    drawable_ids = {i for i in gp if i not in decayed_ids and (i in in_orbit_ids or i not in satcat)}

    for norad in sorted(in_orbit_ids | drawable_ids):
        row = satcat.get(norad, {})
        elements = gp.get(norad) if norad in drawable_ids else shape_only.get(norad)
        name = (row.get("OBJECT_NAME") or (elements or {}).get("name") or f"OBJECT {norad}").strip()

        if elements:
            perigee, apogee, period = orbit_shape(elements["n"], elements["e"])
            incl = elements["i"]
            # Age counts from the measurement, not from a date it was carried forward to.
            # Shape-only orbits make no claim about position, so they are never "stale".
            measured = elements.get("observed") or elements["epoch"]
            age_days = (now - parse_epoch(measured)).total_seconds() / 86400.0
            stale = 1 if age_days > STALE_AFTER_DAYS and elements["src"] != SHAPE_ONLY_SOURCE else 0
        else:
            perigee, apogee, period = (to_float(row.get(k)) for k in ("PERIGEE", "APOGEE", "PERIOD"))
            incl = to_float(row.get("INCLINATION"))
            stale = 0

        tags = sorted(tag for tag, members in group_members.items() if norad in members)
        is_payload = row.get("OBJECT_TYPE") == "PAY"
        if is_payload and MILITARY_NAME_RE.search(name.upper()) and "military" not in tags:
            tags.append("military-name")

        e = elements or {}
        objects.append([
            norad, name, row.get("OBJECT_ID") or e.get("intl", ""),
            row.get("OBJECT_TYPE") or "UNK", row.get("OPS_STATUS_CODE", ""),
            row.get("OWNER", ""), row.get("LAUNCH_DATE", ""), row.get("LAUNCH_SITE", ""),
            to_float(row.get("RCS")),
            orbit_class(perigee, apogee, period), family_of(name), tags,
            e.get("src", ""), e.get("epoch"),
            e.get("n"), e.get("e"), incl, e.get("raan"), e.get("argp"), e.get("ma"),
            e.get("bstar"), e.get("ndot"), e.get("nddot"),
            perigee, apogee, period, stale, e.get("observed"),
        ])

    for e in simulated or []:
        perigee, apogee, period = orbit_shape(e["n"], e["e"])
        objects.append([
            e["id"], e["name"], "", SIMULATED_TYPE, "", "", "", "", None,
            orbit_class(perigee, apogee, period), "", [], e["src"], e["epoch"],
            e["n"], e["e"], e["i"], e["raan"], e["argp"], e["ma"], e["bstar"], e["ndot"], e["nddot"],
            perigee, apogee, period, 0, None,
        ])

    return {
        "generated": now.isoformat(timespec="seconds"),
        "fields": FIELDS,
        "objects": objects,
        "stats": build_stats(objects, in_orbit_ids, docked, now),
    }


def build_stats(objects: list[list[Any]], in_orbit_ids: set[int], docked: int, now: datetime) -> dict[str, Any]:
    """Counts shown in the app. ``drawn_catalogued + no_orbit == catalogued``."""
    f = {name: idx for idx, name in enumerate(FIELDS)}
    simulated = sum(1 for o in objects if o[f["type"]] == SIMULATED_TYPE)
    objects = [o for o in objects if o[f["type"]] != SIMULATED_TYPE]
    position_unknown = sum(1 for o in objects if o[f["src"]] == SHAPE_ONLY_SOURCE)
    drawn = [o for o in objects if o[f["epoch"]] and o[f["src"]] != SHAPE_ONLY_SOURCE]
    drawn_catalogued = sum(1 for o in drawn if o[f["id"]] in in_orbit_ids)
    catalogued_rows = [o for o in objects if o[f["id"]] in in_orbit_ids]

    def top(rows: list[list[Any]], field: str, limit: int = 40) -> dict[str, int]:
        counts = Counter(o[f[field]] or "" for o in rows)
        counts.pop("", None)
        return dict(counts.most_common(limit))

    payloads = [o for o in catalogued_rows if o[f["type"]] == "PAY"]
    tag_counts: Counter[str] = Counter()
    for o in objects:
        tag_counts.update(o[f["tags"]])
    return {
        "generated": now.isoformat(timespec="seconds"),
        "catalogued": len(in_orbit_ids),
        "drawn": len(drawn),
        "drawn_catalogued": drawn_catalogued,
        "drawn_uncatalogued": len(drawn) - drawn_catalogued,
        "no_orbit": len(in_orbit_ids) - drawn_catalogued,
        # Part of no_orbit: the orbit's size and tilt are known, the position on it is not.
        "position_unknown": position_unknown,
        "not_drawn": len(in_orbit_ids) - drawn_catalogued - position_unknown,
        "simulated": simulated,
        "docked": docked,
        "stale": sum(1 for o in drawn if o[f["stale"]]),
        "catalogued_by_type": dict(Counter(o[f["type"]] for o in catalogued_rows)),
        "drawn_by_type": dict(Counter(o[f["type"]] for o in drawn)),
        "payloads_operational": sum(1 for o in payloads if o[f["status"]] in ("+", "P", "B", "S", "X")),
        "by_orbit": top(drawn, "orbit"),
        "by_family": top(objects, "family"),
        "by_owner": top(catalogued_rows, "owner"),
        "by_source": top(drawn, "src"),
        "by_tag": dict(tag_counts.most_common()),
    }
