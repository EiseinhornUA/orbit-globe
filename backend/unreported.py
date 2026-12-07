"""Count objects that were launched but whose orbit, or existence, is not
publicly reported. Count only; nothing here says what an object is.

Two groups, both derived from SATCAT:

1. **Orbit withheld.** Listed in the catalogue, not decayed, flagged ``NEA``
   ("no elements available"). An exact count.
2. **Not listed.** A launch's pieces are lettered A, B, C ... in order. A
   letter that is skipped is a piece that received a designator but has no
   public catalogue row. Whether such a piece is still in orbit is unknown, so
   it is simulated: each missing piece survives with the survival rate of the
   listed pieces of the same launch (smoothed towards the rate of its launch
   decade), and the simulation is repeated to give a range.

Launch numbers and catalogue numbers are also checked for gaps, because a gap
there would mean a whole unlisted launch or object.
"""
from __future__ import annotations

import random
import re
from collections import Counter, defaultdict
from typing import Any

from .catalog import in_earth_orbit

PIECE_LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ"  # I and O are not used
DESIGNATOR_RE = re.compile(r"^(\d{4})-(\d{3})([A-Z]{1,3})$")
FIRST_YEAR = 1960
PRIOR_WEIGHT = 2.0  # pseudo-observations pulling a launch's rate to its decade's
TRIALS = 20000
SEED = 1960
# Catalogue numbers are continuous up to this point; the next block starts at 100000.
CONTIGUOUS_CATALOGUE_END = 69999


def piece_index(letters: str) -> int:
    """A -> 1, Z -> 24, AA -> 25 ..."""
    index = 0
    for ch in letters:
        index = index * len(PIECE_LETTERS) + PIECE_LETTERS.index(ch) + 1
    return index


def _percentile(sorted_values: list[int], q: float) -> int:
    return sorted_values[min(len(sorted_values) - 1, int(q * len(sorted_values)))]


def summarise(satcat: dict[int, dict[str, str]], last_full_year: int) -> dict[str, Any]:
    """Counts since ``FIRST_YEAR``. ``last_full_year`` bounds the launch-number
    gap check, because the current year's newest launches are not catalogued yet."""
    launches: dict[tuple[int, int], list[tuple[int, dict[str, str]]]] = defaultdict(list)
    for row in satcat.values():
        match = DESIGNATOR_RE.match(row["OBJECT_ID"])
        # Launch number 000 is a placeholder for objects of unknown origin, not a launch.
        if (match and int(match[1]) >= FIRST_YEAR and int(match[2]) > 0
                and all(c in PIECE_LETTERS for c in match[3])):
            launches[(int(match[1]), int(match[2]))].append((piece_index(match[3]), row))

    # 1. Listed, in orbit, orbit withheld.
    withheld = [r for r in satcat.values()
                if r["DATA_STATUS_CODE"] == "NEA" and in_earth_orbit(r) and r["LAUNCH_DATE"][:4] >= str(FIRST_YEAR)]
    withheld_ever = sum(1 for r in satcat.values()
                        if r["DATA_STATUS_CODE"] == "NEA" and r["LAUNCH_DATE"][:4] >= str(FIRST_YEAR))

    # 2. Pieces with a designator but no catalogue row.
    decade_total: Counter[int] = Counter()
    decade_alive: Counter[int] = Counter()
    for (year, _), pieces in launches.items():
        decade_total[year // 10] += len(pieces)
        decade_alive[year // 10] += sum(1 for _, r in pieces if in_earth_orbit(r))

    survival_odds: list[float] = []
    gap_launches = 0
    lettering_jumps: list[dict[str, Any]] = []
    gaps_by_decade: Counter[str] = Counter()
    for (year, number), pieces in launches.items():
        have = {i for i, _ in pieces}
        missing = max(have) - len(have)
        if not missing:
            continue
        if missing > len(pieces):
            # More letters skipped than pieces listed: a jump in the lettering,
            # not evidence of that many objects. Reported, not simulated.
            lettering_jumps.append({"launch": f"{year}-{number:03d}", "listed": len(pieces), "skipped": missing})
            continue
        gap_launches += 1
        gaps_by_decade[f"{year // 10 * 10}s"] += missing
        decade_rate = decade_alive[year // 10] / decade_total[year // 10]
        alive = sum(1 for _, r in pieces if in_earth_orbit(r))
        rate = (alive + PRIOR_WEIGHT * decade_rate) / (len(pieces) + PRIOR_WEIGHT)
        survival_odds.extend([rate] * missing)

    rng = random.Random(SEED)
    trials = sorted(sum(1 for p in survival_odds if rng.random() < p) for _ in range(TRIALS))
    expected = sum(survival_odds)

    # Whole-launch and whole-object gaps.
    missing_launch_numbers = 0
    for year in range(FIRST_YEAR, last_full_year + 1):
        numbers = {n for (y, n) in launches if y == year}
        if numbers:
            missing_launch_numbers += len(set(range(1, max(numbers) + 1)) - numbers)
    missing_catalogue_numbers = sum(1 for n in range(1, CONTIGUOUS_CATALOGUE_END + 1) if n not in satcat)

    return {
        "since": FIRST_YEAR,
        "launches_counted": len(launches),
        "objects_catalogued": sum(len(p) for p in launches.values()),
        "orbit_withheld": {
            "in_orbit": len(withheld),
            "ever": withheld_ever,
            "no_longer_in_orbit": withheld_ever - len(withheld),
            "launches": len({r["OBJECT_ID"][:8] for r in withheld}),
            "by_owner": dict(Counter(r["OWNER"] for r in withheld).most_common()),
            "by_type": dict(Counter(r["OBJECT_TYPE"] for r in withheld)),
            "by_launch_decade": dict(sorted(Counter(r["LAUNCH_DATE"][:3] + "0s" for r in withheld).items())),
        },
        "not_listed": {
            "missing_pieces": len(survival_odds),
            "launches_with_missing_pieces": gap_launches,
            "missing_pieces_by_decade": dict(sorted(gaps_by_decade.items())),
            "lettering_jumps_excluded": lettering_jumps,
            "simulated_in_orbit_mean": round(expected, 1),
            "simulated_in_orbit_p05": _percentile(trials, 0.05),
            "simulated_in_orbit_p95": _percentile(trials, 0.95),
            "trials": TRIALS,
            "missing_launch_numbers": missing_launch_numbers,
            "missing_catalogue_numbers": missing_catalogue_numbers,
        },
        "estimate_in_orbit": {
            "low": len(withheld) + _percentile(trials, 0.05),
            "mid": len(withheld) + round(expected),
            "high": len(withheld) + _percentile(trials, 0.95),
        },
    }
