"""Write the reference positions that frontend/src/propagation.test.ts checks against.

Independent of the app's own maths: orbits are propagated with the Python
``sgp4`` package (Vallado's reference implementation) and turned Earth-fixed
with astropy's TEME -> ITRS transform.

    uv run --python 3.12 --with sgp4 --with astropy python tests/make_sgp4_reference.py
"""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import astropy
import sgp4
from astropy import units as u
from astropy.coordinates import ITRS, TEME, CartesianRepresentation
from astropy.time import Time
from astropy.utils import iers
from sgp4 import omm
from sgp4.api import Satrec, jday

iers.conf.auto_download = False          # same assumption as the app: UT1 = UTC
iers.conf.iers_degraded_accuracy = "ignore"

ROOT = Path(__file__).resolve().parent.parent
OFFSETS_MINUTES = [0, 47, 600, 2880]

records = json.loads((ROOT / "data/raw/gp-active.json").read_text())
by_id = {r["NORAD_CAT_ID"]: r for r in records}


def first(predicate):
    """Lowest-numbered object matching an orbit shape, so the choice is repeatable."""
    return min((r for r in records if predicate(r)), key=lambda r: r["NORAD_CAT_ID"])


CHOSEN = [
    ("ISS, low orbit", by_id[25544]),
    ("geostationary", first(lambda r: 0.99 < r["MEAN_MOTION"] < 1.01 and r["ECCENTRICITY"] < 0.001)),
    ("medium orbit", first(lambda r: 1.9 < r["MEAN_MOTION"] < 2.1 and r["ECCENTRICITY"] < 0.02)),
    ("highly elliptical", first(lambda r: r["ECCENTRICITY"] > 0.6)),
]
cases = []
for note, record in CHOSEN:
    norad = record["NORAD_CAT_ID"]
    satrec = Satrec()
    omm.initialize(satrec, {k: str(v) for k, v in record.items()})
    epoch = datetime.fromisoformat(record["EPOCH"]).replace(tzinfo=timezone.utc)
    samples = []
    for minutes in OFFSETS_MINUTES:
        when = epoch.replace(microsecond=0) + timedelta(minutes=minutes)
        jd, fraction = jday(when.year, when.month, when.day, when.hour, when.minute, when.second)
        error, position, velocity = satrec.sgp4(jd, fraction)
        assert error == 0, (norad, error)
        fixed = TEME(CartesianRepresentation(*position, unit=u.km), obstime=Time(when)).transform_to(ITRS(obstime=Time(when)))
        samples.append({
            "time": when.isoformat().replace("+00:00", "Z"),
            "ecef_km": [float(fixed.x.to_value(u.km)), float(fixed.y.to_value(u.km)), float(fixed.z.to_value(u.km))],
            "speed_km_s": sum(v * v for v in velocity) ** 0.5,
        })
    cases.append({"note": f"{note}: {record['OBJECT_NAME']}", "elements": record, "samples": samples})

out = ROOT / "frontend/src/fixtures/sgp4-reference.json"
out.write_text(json.dumps({"generated_with": f"sgp4 {sgp4.__version__}, astropy {astropy.__version__}", "cases": cases}, indent=1))
print(out, len(cases), "objects:", [c["note"] for c in cases])
