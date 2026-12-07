"""Orbits with invented parts, for objects that cannot be shown from real data alone.

Two kinds, both labelled in the app and kept out of the real counts:

* ``simulated_analysts``: whole objects invented to stand in for analyst
  objects whose orbits are not published (described below).
* ``shape_only_elements``: a real catalogued object whose orbit size and tilt
  are known (from GCAT) but whose place on that orbit is not. The orbit is
  real; the position along it is random.

Analyst objects:

Space-Track reports about 17,000 "analyst objects" and publishes orbits for
only a few hundred well-tracked ones. The rest cannot be shown truthfully, so
the app offers a clearly labelled, switchable layer of simulated points. Each
simulated object copies the orbit shape of a randomly chosen PUBLISHED analyst
object (the closest known population: about 90 % low orbit, like debris) and
is placed at a random position on a randomly turned copy of that orbit. The
count is meaningful; no individual position is.
"""
from __future__ import annotations

import random
from typing import Any

from .catalog import EARTH_RADIUS_KM, SHAPE_ONLY_SOURCE, orbit_shape

# Space-Track's login page figure, as read by the project owner on 2026-12-06.
# Stated there as approximate. Update when the page changes.
ANALYST_OBJECTS_REPORTED = 17_000


# Invented positions are defined at this fixed moment, not at "now". The same
# object then sits at the same place whichever refresh built the catalogue,
# instead of jumping each time the catalogue is rebuilt.
REFERENCE_EPOCH = "2026-01-01T00:00:00.000000"

# Invented orbits never come lower than this. Below it an orbit lasts days at
# most, and one that dips under the surface cannot be computed at all (the
# orbit model reports it as decayed), so the browser could not draw it.
MIN_PERIGEE_KM = 120.0
# Attempts per simulated object to find a template whose copy stays above MIN_PERIGEE_KM.
MAX_DRAWS = 20

SEED = 17000
# Simulated ids sit far above every real catalogue and analyst number.
FIRST_SIMULATED_ID = 900_000_000
MEAN_MOTION_JITTER = 0.01   # relative; spreads copies of one template over nearby heights
INCLINATION_JITTER_DEG = 0.5


def simulated_analysts(published: list[dict[str, Any]], count: int) -> list[dict[str, Any]]:
    """``count`` element sets in the shape ``catalog.normalise_gp`` returns.

    ``published`` are the real analyst objects' element sets used as templates.
    The same templates always give the same output, so the layer reshuffles
    only when the list of published analyst objects changes."""
    if count <= 0 or not published:
        return []
    rng = random.Random(SEED)
    result = []
    for k in range(count):
        for _ in range(MAX_DRAWS):
            template = rng.choice(published)
            mean_motion = template["n"] * (1 + rng.uniform(-MEAN_MOTION_JITTER, MEAN_MOTION_JITTER))
            if orbit_shape(mean_motion, template["e"])[0] >= MIN_PERIGEE_KM:
                break
        else:
            continue                          # every draw was too low: leave this one out
        result.append({
            "id": FIRST_SIMULATED_ID + k,
            "name": "Simulated analyst object",
            "intl": "",
            "src": "simulated",
            "epoch": REFERENCE_EPOCH,
            "n": mean_motion,
            "e": template["e"],
            "i": min(180.0, max(0.0, template["i"] + rng.uniform(-INCLINATION_JITTER_DEG, INCLINATION_JITTER_DEG))),
            "raan": rng.uniform(0, 360),
            "argp": rng.uniform(0, 360),
            "ma": rng.uniform(0, 360),
            "bstar": 0.0,
            "ndot": 0.0,
            "nddot": 0.0,
        })
    return result


def shape_only_elements(norad: int, shape: dict[str, float]) -> dict[str, Any]:
    """An element set with the real size and tilt of ``norad``'s orbit and random angles.

    The angles are seeded by the catalogue number and tied to a fixed epoch,
    so an object keeps its stand-in position from one refresh to the next."""
    rng = random.Random(norad)
    semi_major = (shape["perigee"] + shape["apogee"]) / 2 + EARTH_RADIUS_KM
    return {
        "id": norad,
        "name": "",
        "intl": "",
        "src": SHAPE_ONLY_SOURCE,
        "epoch": REFERENCE_EPOCH,
        "n": 1440.0 / shape["period"],
        "e": min(0.99, (shape["apogee"] - shape["perigee"]) / (2 * semi_major)),
        "i": shape["inc"],
        "raan": rng.uniform(0, 360),
        "argp": rng.uniform(0, 360),
        "ma": rng.uniform(0, 360),
        "bstar": 0.0,
        "ndot": 0.0,
        "nddot": 0.0,
    }
