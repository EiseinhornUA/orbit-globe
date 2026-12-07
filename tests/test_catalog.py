from datetime import datetime, timezone

import pytest

from backend import catalog, unreported

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
FIELD = {name: i for i, name in enumerate(catalog.FIELDS)}

SATCAT_HEADER = ("OBJECT_NAME,OBJECT_ID,NORAD_CAT_ID,OBJECT_TYPE,OPS_STATUS_CODE,OWNER,LAUNCH_DATE,LAUNCH_SITE,"
                 "DECAY_DATE,PERIOD,INCLINATION,APOGEE,PERIGEE,RCS,DATA_STATUS_CODE,ORBIT_CENTER,ORBIT_TYPE")


def satcat(*rows: str) -> dict:
    return catalog.parse_satcat("\n".join([SATCAT_HEADER, *rows]))


def gp(norad, epoch="2026-12-06T00:00:00", mean_motion=15.5, ecc=0.0005, name="X", **extra):
    return {"OBJECT_NAME": name, "OBJECT_ID": "1998-067A", "NORAD_CAT_ID": norad, "EPOCH": epoch,
            "MEAN_MOTION": mean_motion, "ECCENTRICITY": ecc, "INCLINATION": 51.6, "RA_OF_ASC_NODE": 1,
            "ARG_OF_PERICENTER": 2, "MEAN_ANOMALY": 3, "BSTAR": 1e-4, "MEAN_MOTION_DOT": 0, "MEAN_MOTION_DDOT": 0,
            **extra}


ISS = "ISS (ZARYA),1998-067A,25544,PAY,+,ISS,1998-11-20,TYMSC,,92.9,51.6,420,410,399,,EA,ORB"
SECRET = "USA 224,2011-002A,37348,PAY,+,US,2011-01-20,AFWTR,,,,,,,NEA,EA,ORB"
DECAYED = "OLD SAT,1990-001A,20001,PAY,D,US,1990-01-01,AFETR,2001-01-01,,,,,,,EA,ORB"
DEBRIS = "FENGYUN 1C DEB,1999-025AAA,30000,DEB,,PRC,1999-05-10,TAISC,,100,98,850,800,0.01,,EA,ORB"
DOCKED = "DRAGON,2026-100A,90001,PAY,+,US,2026-10-01,AFETR,,,,,,,,25544,DOC"


def test_merge_keeps_newest_epoch_and_accepts_string_numbers():
    merged = catalog.merge_gp([
        ("celestrak", [gp(25544, epoch="2026-12-05T00:00:00")]),
        ("space-track", [gp("25544", epoch="2026-12-06T06:00:00", mean_motion="15.49", ecc="0.0004")]),
    ])
    assert merged[25544]["src"] == "space-track"
    assert merged[25544]["n"] == pytest.approx(15.49)


def test_merge_drops_records_that_cannot_be_propagated():
    bad = [gp(1, mean_motion=0), gp(2, ecc=1.2), gp(3, epoch=""), gp(4, epoch="2026-12-05 14:57 UTC"), gp(5, mean_motion=-1)]
    assert catalog.merge_gp([("celestrak", bad)]) == {}


def test_records_with_non_finite_numbers_are_dropped():
    bad = [gp(1, mean_motion="NaN"), gp(2, INCLINATION=float("inf")), gp(3, BSTAR="nan")]
    assert catalog.merge_gp([("celestrak", bad)]) == {}


def test_age_counts_from_the_measurement_not_from_the_date_it_was_carried_forward_to():
    carried = gp(25544, epoch="2026-12-06T00:00:00", OBSERVED_EPOCH="2022-02-27T13:57:34")
    built = catalog.build_catalog(satcat(ISS), catalog.merge_gp([], [("hobbyist-forward", [carried])]), {}, NOW)
    row = built["objects"][0]
    assert row[FIELD["stale"]] == 1
    assert row[FIELD["observed"]].startswith("2022-02-27")
    assert row[FIELD["epoch"]].startswith("2026-12-06")


def test_epochs_are_stored_in_one_spelling():
    merged = catalog.merge_gp([("celestrak", [gp(1, epoch="2026-12-06T06:00:00Z"), gp(2, epoch="2026-12-06T06:00:00.250000")])])
    assert merged[1]["epoch"] == "2026-12-06T06:00:00.000000"
    assert merged[2]["epoch"] == "2026-12-06T06:00:00.250000"


def test_unofficial_orbits_fill_gaps_but_never_replace_official_ones():
    merged = catalog.merge_gp(
        [("celestrak", [gp(25544, epoch="2026-12-01T00:00:00")])],
        [("hobbyist", [gp(25544, epoch="2026-12-06T00:00:00"), gp(37348, epoch="2026-11-01T00:00:00")])],
    )
    assert merged[25544]["src"] == "celestrak"        # official wins even though it is older
    assert merged[37348]["src"] == "hobbyist"


@pytest.mark.parametrize("mean_motion,ecc,expected", [
    (15.5, 0.0005, "LEO"),      # ISS-like
    (1.0027, 0.0002, "GEO"),    # geostationary
    (2.0056, 0.005, "MEO"),     # GPS
    (2.0061, 0.72, "HEO"),      # Molniya
    (0.5, 0.01, "HIGH"),        # above GEO
])
def test_orbit_class(mean_motion, ecc, expected):
    assert catalog.orbit_class(*catalog.orbit_shape(mean_motion, ecc)) == expected


def test_orbit_shape_matches_iss_altitude():
    perigee, apogee, period = catalog.orbit_shape(15.5, 0.0005)
    assert 400 < perigee < apogee < 425
    assert period == pytest.approx(92.9, abs=0.1)


@pytest.mark.parametrize("name,family", [
    ("STARLINK-6102", "Starlink"), ("ONEWEB-0012", "OneWeb"), ("NAVSTAR 81 (USA 319)", "GPS"),
    ("USA 224", "USA"), ("COSMOS 2456 [GLONASS-M]", "GLONASS"), ("HUBBLE SPACE TELESCOPE", ""),
])
def test_family(name, family):
    assert catalog.family_of(name) == family


def test_build_counts_add_up_and_keep_objects_without_orbit():
    built = catalog.build_catalog(
        satcat(ISS, SECRET, DECAYED, DEBRIS, DOCKED),
        catalog.merge_gp([("celestrak", [gp(25544), gp(20001), gp(30000, mean_motion=14.1), gp(99999, name="NEW")])]),
        {"stations": {25544}, "military": set()},
        NOW,
    )
    stats = built["stats"]
    rows = {o[FIELD["id"]]: o for o in built["objects"]}

    assert set(rows) == {25544, 37348, 30000, 99999}      # decayed and docked objects are not listed
    assert stats["catalogued"] == 3
    assert stats["drawn_catalogued"] + stats["no_orbit"] == stats["catalogued"]
    assert stats["drawn"] == 3 and stats["drawn_uncatalogued"] == 1 and stats["no_orbit"] == 1
    assert stats["docked"] == 1
    assert rows[37348][FIELD["epoch"]] is None            # catalogued, no public orbit
    assert rows[37348][FIELD["tags"]] == ["military-name"]
    assert rows[25544][FIELD["tags"]] == ["stations"]
    assert rows[25544][FIELD["orbit"]] == "LEO"
    assert rows[99999][FIELD["type"]] == "UNK"


def test_stale_flag_after_thirty_days():
    built = catalog.build_catalog(satcat(ISS), catalog.merge_gp([("celestrak", [gp(25544, epoch="2026-10-01T00:00:00")])]),
                                  {}, NOW)
    assert built["objects"][0][FIELD["stale"]] == 1
    assert built["stats"]["stale"] == 1


def test_piece_index():
    assert [unreported.piece_index(p) for p in ("A", "H", "J", "Z", "AA", "CE")] == [1, 8, 9, 24, 25, 77]


def test_unreported_counts_withheld_orbits_and_skipped_letters():
    rows = [
        SECRET,                                                                              # withheld, in orbit
        "USA 1,1984-001A,14001,PAY,,US,1984-01-01,AFETR,1990-01-01,,,,,,NEA,EA,ORB",        # withheld, decayed
        "SAT A,2000-001A,26001,PAY,+,US,2000-01-01,AFETR,,,,,,,,EA,ORB",
        "SAT C,2000-001C,26003,DEB,,US,2000-01-01,AFETR,,,,,,,,EA,ORB",                      # B is skipped
        "UNKNOWN,1971-000E,5000,DEB,,US,1971-01-01,,,,,,,,,EA,ORB",                          # placeholder launch
        "JUMP A,1985-047A,15001,PAY,,CIS,1985-06-01,PLMSC,,,,,,,,EA,ORB",
        "JUMP CE,1985-047CE,15099,DEB,,CIS,1985-06-01,PLMSC,,,,,,,,EA,ORB",                  # lettering jump
    ]
    result = unreported.summarise(satcat(*rows), last_full_year=2025)

    assert result["orbit_withheld"]["in_orbit"] == 1
    assert result["orbit_withheld"]["ever"] == 2
    assert result["orbit_withheld"]["no_longer_in_orbit"] == 1
    assert result["not_listed"]["missing_pieces"] == 1
    assert result["not_listed"]["lettering_jumps_excluded"] == [{"launch": "1985-047", "listed": 2, "skipped": 75}]
    assert result["launches_counted"] == 4                 # 1971-000 is not a launch
    low, mid, high = (result["estimate_in_orbit"][k] for k in ("low", "mid", "high"))
    assert 1 <= low <= mid <= high <= 2
