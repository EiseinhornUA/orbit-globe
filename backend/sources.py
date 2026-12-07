"""Download the catalogue sources, with an on-disk cache that respects each
provider's download limits.

CelesTrak: element sets change about every 2 hours; repeat downloads inside
that window are refused. Space-Track: the full GP query is allowed once per
hour (its documentation, "API Query Limits"), with ``decay_date/null-val`` and
``epoch/>now-10``.
"""
from __future__ import annotations

import io
import json
import os
import time
import zipfile
from pathlib import Path
from typing import Any

import httpx

from . import tle

USER_AGENT = "orbit-globe/1.0"
CELESTRAK = "https://celestrak.org"
SATCAT_URL = f"{CELESTRAK}/pub/satcat.csv"
GP_URL = f"{CELESTRAK}/NORAD/elements/gp.php"

# (cache name, query). CelesTrak has no "everything" query. These cover working
# satellites and the debris and rocket bodies whose names say so; dead
# satellites and oddly named fragments come only from Space-Track.
CELESTRAK_GP_QUERIES = [
    ("active", {"GROUP": "active"}),
    ("debris", {"NAME": "DEB"}),
    ("rocket-bodies", {"NAME": "R/B"}),
    # Well-tracked objects of unknown origin: tracked, not yet in the catalogue.
    ("analyst", {"GROUP": "analyst"}),
]

# CelesTrak groups used as tags on each object.
TAG_GROUPS = [
    "military", "stations", "weather", "gnss", "science", "resource",
    "amateur", "cubesat", "radar", "sarsat", "geodetic", "engineering",
]

# Orbits for classified satellites worked out by hobbyist observers and
# published by Mike McCants. Used only where no official orbit exists.
# ``classfd`` is the full list as measured; ``inttles`` repeats the high-orbit
# ones carried forward to today by calculation.
MCCANTS_MEASURED_URL = "https://www.mmccants.org/tles/classfd.zip"
MCCANTS_FORWARD_URL = "https://www.mmccants.org/tles/inttles.zip"

# Jonathan McDowell's General Catalog of Artificial Space Objects (CC-BY).
# Gives the size and tilt of the orbit, but not where the object is on it,
# for objects that have no current element set.
GCAT_URL = "https://planet4589.org/space/gcat/tsv/derived/currentcat.tsv"
GCAT_STILL_UP = ("In Earth orbit", "Lost")   # "Lost" = up there, no longer tracked

SPACETRACK_LOGIN = "https://www.space-track.org/ajaxauth/login"
SPACETRACK_GP = (
    "https://www.space-track.org/basicspacedata/query/class/gp/"
    "decay_date/null-val/epoch/%3Enow-10/orderby/norad_cat_id/format/json"
)

# After Space-Track refuses a login, wait this long before trying again, so a
# wrong password in the secret cannot lock the account with repeated attempts.
LOGIN_REFUSED_MARKER = "spacetrack-login-refused"
LOGIN_RETRY_AFTER = 24 * 3600.0

# After a passing error (timeout, 5xx) the stored copy is used and the download is retried this soon.
RETRY_AFTER_ERROR = 15 * 60.0
# A table file that shrank below this share of the stored copy is taken to be truncated.
MIN_SHARE_OF_PREVIOUS_ROWS = 0.9

HOURS = 3600.0
MAX_AGE = {"gp": 1.9 * HOURS, "satcat": 6 * HOURS, "tags": 24 * HOURS, "spacetrack": 1.9 * HOURS,
           "hobbyist": 24 * HOURS, "gcat": 7 * 24 * HOURS}


class Cache:
    """Raw responses on disk, refetched only when older than ``max_age``.

    Fetch times are kept in ``fetched-at.json`` rather than read from file
    modification times, which a network volume need not preserve. A file put
    in the folder by hand has no fetch time, so it counts as stale but is
    still returned by ``read``."""

    INDEX = "fetched-at.json"

    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)

    def path(self, name: str) -> Path:
        return self.root / name

    def _index(self) -> dict[str, dict[str, float]]:
        try:
            data = json.loads(self.path(self.INDEX).read_text())
        except (OSError, json.JSONDecodeError):
            data = {}
        if "fetched" not in data:            # first version of this file: a flat name -> time map
            data = {"fetched": data, "retry_after": {}}
        return data

    def fresh(self, name: str, max_age: float) -> bool:
        """No request should be made for ``name`` now: it was fetched recently, or a retry is not due yet."""
        if not self.path(name).exists():
            return False
        index, now = self._index(), time.time()
        return now - index["fetched"].get(name, 0.0) < max_age or now < index["retry_after"].get(name, 0.0)

    def read(self, name: str) -> str | None:
        p = self.path(name)
        return p.read_text() if p.exists() else None

    def write(self, name: str, text: str) -> None:
        self._replace(name, text)
        self.mark_fetched(name)

    def mark_fetched(self, name: str) -> None:
        """Start the full waiting period for ``name`` now. Also used when a provider
        refuses a download as too soon, so it is not asked again before the period is over."""
        index = self._index()
        index["fetched"][name] = time.time()
        self._replace(self.INDEX, json.dumps(index))

    def retry_in(self, name: str, seconds: float) -> None:
        """After a passing failure: keep using the stored copy, and try again after ``seconds``."""
        index = self._index()
        index["retry_after"][name] = time.time() + seconds
        self._replace(self.INDEX, json.dumps(index))

    def _replace(self, name: str, text: str) -> None:
        tmp = self.path(name + ".tmp")
        tmp.write_text(text)
        tmp.replace(self.path(name))


def _json_list(text: str | None) -> list[dict[str, Any]]:
    """A provider reply as a list of records; [] for refusals and error text."""
    if not text:
        return []
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return []
    return data if isinstance(data, list) else []


def _reason(exc: Exception) -> str:
    """First line of an error, or its type when it has no message."""
    return (str(exc) or type(exc).__name__).splitlines()[0]


def _is_refusal(exc: Exception) -> bool:
    """The provider answered "not now": CelesTrak sends 403 when asked again before its data changed."""
    return isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in (403, 429)


def _after_failure(cache: Cache, name: str, exc: Exception, log: list[str]) -> None:
    """Decide when ``name`` may be requested again after a failed download."""
    if cache.read(name) is None:
        log.append(f"{name}: FAILED ({_reason(exc)})")          # nothing stored: try again next time
        return
    if _is_refusal(exc):
        cache.mark_fetched(name)                                 # repeated asking gets callers blocked
    else:
        cache.retry_in(name, RETRY_AFTER_ERROR)
    log.append(f"{name}: FAILED ({_reason(exc)}); using previous copy")


def _is_json_list(text: str, previous: str | None) -> bool:
    return bool(_json_list(text))


def _looks_like(header_marker: str):
    """Validator for table files: the right header, and not much shorter than the stored copy."""
    def check(text: str, previous: str | None) -> bool:
        if header_marker not in text[:2000].splitlines()[0]:
            return False
        return previous is None or text.count("\n") >= MIN_SHARE_OF_PREVIOUS_ROWS * previous.count("\n")
    return check


def _get_cached(client: httpx.Client, cache: Cache, name: str, url: str, params: dict[str, str] | None,
                max_age: float, valid, log: list[str]) -> str | None:
    """Fetch through the cache. ``valid(text, previous)`` must accept the reply
    before it replaces the stored copy; a failed, refused or invalid fetch keeps the old one."""
    if cache.fresh(name, max_age):
        log.append(f"{name}: cache")
        return cache.read(name)
    try:
        response = client.get(url, params=params)
        response.raise_for_status()
        text = response.text
        if not text.strip() or not valid(text, cache.read(name)):
            raise ValueError("unexpected content: " + (text[:80].strip() or "empty reply"))
        cache.write(name, text)
        log.append(f"{name}: fetched {len(text)} bytes")
        return text
    except Exception as exc:  # network, HTTP status, a refusal message or a broken body
        _after_failure(cache, name, exc, log)
        return cache.read(name)


def fetch_spacetrack(cache: Cache, log: list[str]) -> list[dict[str, Any]]:
    """Full on-orbit GP set from Space-Track. Falls back to the stored copy (which may be
    a file imported by hand with ``import_omm.py``) whenever a download is not possible."""
    user, password = os.environ.get("SPACETRACK_USER"), os.environ.get("SPACETRACK_PASS")
    name = "spacetrack-gp.json"
    if not user or not password:
        held = _json_list(cache.read(name))
        log.append(f"spacetrack: no credentials; using stored copy ({len(held)} records)")
        return held
    if cache.fresh(name, MAX_AGE["spacetrack"]):
        log.append("spacetrack: cache")
        return _json_list(cache.read(name))
    if cache.fresh(LOGIN_REFUSED_MARKER, LOGIN_RETRY_AFTER):
        held = _json_list(cache.read(name))
        log.append(f"spacetrack: login was refused within the last day, not retried; using stored copy ({len(held)} records)")
        return held
    try:
        with httpx.Client(timeout=300, headers={"User-Agent": USER_AGENT}, follow_redirects=True) as client:
            login = client.post(SPACETRACK_LOGIN, data={"identity": user, "password": password})
            login.raise_for_status()
            if "Failed" in login.text:
                cache.write(LOGIN_REFUSED_MARKER, login.text[:160])   # starts the one-day wait
                # The reply never contains the password; it says why the login failed.
                raise ValueError("login refused: " + login.text[:160].strip())
            response = client.get(SPACETRACK_GP)
            response.raise_for_status()
            records = _json_list(response.text)
            if not records:
                raise ValueError(response.text[:120].strip() or "empty reply")
            cache.write(name, response.text)
            log.append(f"spacetrack: fetched {len(records)} records")
            return records
    except Exception as exc:
        held = _json_list(cache.read(name))
        log.append(f"spacetrack: FAILED ({_reason(exc)}); using stored copy ({len(held)} records)")
        return held


def _fetch_tle_zip(client: httpx.Client, cache: Cache, name: str, url: str, member: str,
                   log: list[str]) -> list[dict[str, Any]]:
    """Element sets from one zipped TLE file. Keeps the last good copy."""
    if cache.fresh(name, MAX_AGE["hobbyist"]):
        log.append(f"{name}: cache")
    else:
        try:
            response = client.get(url)
            response.raise_for_status()
            with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
                text = archive.read(member).decode("latin-1")
            if not tle.parse_tle_text(text):
                raise ValueError("no element sets in the file")
            cache.write(name, text)
            log.append(f"{name}: fetched {len(text)} bytes")
        except Exception as exc:
            _after_failure(cache, name, exc, log)
    return tle.parse_tle_text(cache.read(name) or "")


def fetch_hobbyist(client: httpx.Client, cache: Cache, log: list[str]) -> list[tuple[str, list[dict[str, Any]]]]:
    """Hobbyist orbits for classified objects, as (source, records) batches.

    ``hobbyist``: orbits as last measured. ``hobbyist-forward``: the same orbits
    carried forward to today by calculation. Each carried-forward record gets
    ``OBSERVED_EPOCH``, the date of the measurement it is based on, so the app
    never presents a prediction as a fresh measurement."""
    measured = _fetch_tle_zip(client, cache, "hobbyist-classfd.tle", MCCANTS_MEASURED_URL, "classfd.tle", log)
    forward = _fetch_tle_zip(client, cache, "hobbyist-inttles.tle", MCCANTS_FORWARD_URL, "inttles.tle", log)
    measured_epoch = {r["NORAD_CAT_ID"]: r["EPOCH"] for r in measured}
    # A carried-forward orbit whose measurement is not in the main list cannot be dated; leave it out.
    forward = [{**r, "OBSERVED_EPOCH": measured_epoch[r["NORAD_CAT_ID"]]}
               for r in forward if r["NORAD_CAT_ID"] in measured_epoch]
    return [("hobbyist", measured), ("hobbyist-forward", forward)]


def parse_gcat_shapes(text: str) -> dict[int, dict[str, float]]:
    """Orbit size and tilt per NORAD number, for objects GCAT says are still up.

    The file is tab-separated with a ``#``-prefixed header line. Period is in
    minutes, perigee and apogee in km above the equatorial radius, inclination
    in degrees. Rows without all four numbers are skipped."""
    lines = text.splitlines()
    if not lines:
        return {}
    columns = [c.strip() for c in lines[0].lstrip("#").split("\t")]
    shapes: dict[int, dict[str, float]] = {}
    for line in lines[1:]:
        if line.startswith("#"):
            continue
        row = dict(zip(columns, (cell.strip() for cell in line.split("\t"))))
        if not row.get("Satcat", "").isdigit() or not row.get("ExpandedStatus", "").startswith(GCAT_STILL_UP):
            continue
        try:
            period, perigee, apogee, inc = (float(row[k]) for k in ("Period", "Perigee", "Apogee", "Inc"))
        except (KeyError, ValueError):
            continue
        if period > 0 and apogee >= perigee > -6378 and 0 <= inc <= 180:
            shapes[int(row["Satcat"])] = {"period": period, "perigee": perigee, "apogee": apogee, "inc": inc}
    return shapes


def fetch_gcat_shapes(client: httpx.Client, cache: Cache, log: list[str]) -> dict[int, dict[str, float]]:
    name = "gcat-currentcat.tsv"
    text = _get_cached(client, cache, name, GCAT_URL, None, MAX_AGE["gcat"], _looks_like("JCAT"), log)
    return parse_gcat_shapes(text or "")


def fetch_all(cache_dir: Path) -> dict[str, Any]:
    """Everything ``catalog.build_catalog`` needs, plus a fetch log."""
    cache = Cache(cache_dir)
    log: list[str] = []
    with httpx.Client(timeout=180, headers={"User-Agent": USER_AGENT}, follow_redirects=True) as client:
        satcat_csv = _get_cached(client, cache, "satcat.csv", SATCAT_URL, None, MAX_AGE["satcat"],
                                 _looks_like("NORAD_CAT_ID"), log)
        gp_batches = []
        for name, query in CELESTRAK_GP_QUERIES:
            text = _get_cached(client, cache, f"gp-{name}.json", GP_URL, {**query, "FORMAT": "json"},
                               MAX_AGE["gp"], _is_json_list, log)
            gp_batches.append(("celestrak", _json_list(text)))
        groups: dict[str, set[int]] = {}
        for group in TAG_GROUPS:
            text = _get_cached(client, cache, f"tag-{group}.json", GP_URL, {"GROUP": group, "FORMAT": "json"},
                               MAX_AGE["tags"], _is_json_list, log)
            groups[group] = {int(r["NORAD_CAT_ID"]) for r in _json_list(text)}
        fallback_batches = fetch_hobbyist(client, cache, log)
        shapes = fetch_gcat_shapes(client, cache, log)
    gp_batches.append(("space-track", fetch_spacetrack(cache, log)))
    return {"satcat_csv": satcat_csv, "gp_batches": gp_batches, "fallback_batches": fallback_batches,
            "shapes": shapes, "groups": groups, "log": log}
