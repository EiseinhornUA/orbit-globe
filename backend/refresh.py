"""Fetch the sources and write the catalogue files the web app serves.

Run locally:  python -m backend.refresh --data ./data
"""
from __future__ import annotations

import argparse
import gzip
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import catalog, simulate, sources, unreported

CATALOG_FILE = "catalog.json.gz"
STATS_FILE = "stats.json"
# A rebuild that draws fewer than this share of the previous catalogue is
# treated as a failed download, and the previous files are kept.
MIN_SHARE_OF_PREVIOUS = 0.5


def previous_stats(data_dir: Path) -> dict[str, Any]:
    """Stats of the catalogue currently on disk, or {} when there is none."""
    try:
        return json.loads((data_dir / STATS_FILE).read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def catalogue_age_seconds(data_dir: Path, now: datetime) -> float:
    """Seconds since the catalogue on disk was built; infinity when there is none."""
    try:
        return (now - datetime.fromisoformat(previous_stats(data_dir)["generated"])).total_seconds()
    except (KeyError, ValueError, TypeError):
        return float("inf")


def refresh(data_dir: Path) -> dict[str, Any]:
    """Rebuild ``catalog.json.gz`` and ``stats.json`` in ``data_dir``. Returns the stats."""
    now = datetime.now(timezone.utc)
    fetched = sources.fetch_all(data_dir / "raw")
    if not fetched["satcat_csv"]:
        raise RuntimeError("SATCAT could not be downloaded and no cached copy exists: " + "; ".join(fetched["log"]))

    satcat = catalog.parse_satcat(fetched["satcat_csv"])
    gp = catalog.merge_gp(fetched["gp_batches"], fetched["fallback_batches"])

    # Published analyst objects: officially tracked, but not in the catalogue.
    published_analysts = [g for norad, g in gp.items() if norad not in satcat and g["src"] != "hobbyist"]
    missing_analysts = simulate.ANALYST_OBJECTS_REPORTED - len(published_analysts)
    # Sorted, so the same set of templates gives the same simulated layer whatever order sources arrive in.
    published_analysts.sort(key=lambda g: g["id"])
    simulated = simulate.simulated_analysts(published_analysts, missing_analysts)

    # Catalogued objects with no orbit from any source, where GCAT knows the orbit's size and tilt.
    shape_only = {
        norad: simulate.shape_only_elements(norad, shape)
        for norad, shape in fetched["shapes"].items()
        if norad in satcat and catalog.in_earth_orbit(satcat[norad]) and norad not in gp
        and shape["perigee"] >= simulate.MIN_PERIGEE_KM
    }

    built = catalog.build_catalog(satcat, gp, fetched["groups"], now, simulated, shape_only)
    built["stats"]["analyst_objects_reported"] = simulate.ANALYST_OBJECTS_REPORTED
    built["stats"]["analyst_objects_published"] = len(published_analysts)
    built["stats"]["unreported"] = unreported.summarise(satcat, last_full_year=now.year - 1)
    built["stats"]["fetch_log"] = fetched["log"]

    drawn, was_drawn = built["stats"]["drawn"], previous_stats(data_dir).get("drawn", 0)
    if drawn == 0 or drawn < MIN_SHARE_OF_PREVIOUS * was_drawn:
        raise RuntimeError(f"Only {drawn} objects have an orbit (previous catalogue: {was_drawn}); "
                           "keeping the previous catalogue. " + "; ".join(fetched["log"]))

    _write_atomic(data_dir / CATALOG_FILE, gzip.compress(json.dumps(built, separators=(",", ":"), allow_nan=False).encode(), 6))
    _write_atomic(data_dir / STATS_FILE, json.dumps(built["stats"], indent=1).encode())
    return built["stats"]


def _write_atomic(path: Path, payload: bytes) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(payload)
    tmp.replace(path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=Path("data"))
    args = parser.parse_args()
    args.data.mkdir(parents=True, exist_ok=True)
    stats = refresh(args.data)
    print(json.dumps({k: v for k, v in stats.items() if not isinstance(v, dict)}, indent=1))
