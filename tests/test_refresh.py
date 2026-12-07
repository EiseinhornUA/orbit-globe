import gzip
import json
from datetime import datetime, timedelta, timezone

import pytest

from backend import refresh, sources

SATCAT = ("OBJECT_NAME,OBJECT_ID,NORAD_CAT_ID,OBJECT_TYPE,OPS_STATUS_CODE,OWNER,LAUNCH_DATE,LAUNCH_SITE,"
          "DECAY_DATE,PERIOD,INCLINATION,APOGEE,PERIGEE,RCS,DATA_STATUS_CODE,ORBIT_CENTER,ORBIT_TYPE\n"
          "ISS (ZARYA),1998-067A,25544,PAY,+,ISS,1998-11-20,TYMSC,,92.9,51.6,420,410,399,,EA,ORB\n"
          "USA 224,2011-002A,37348,PAY,+,US,2011-01-20,AFWTR,,,,,,,NEA,EA,ORB\n")


def orbit(norad: int) -> dict:
    return {"OBJECT_NAME": "X", "OBJECT_ID": "", "NORAD_CAT_ID": norad, "EPOCH": "2026-12-06T00:00:00",
            "MEAN_MOTION": 15.5, "ECCENTRICITY": 0.001, "INCLINATION": 51.6, "RA_OF_ASC_NODE": 1,
            "ARG_OF_PERICENTER": 2, "MEAN_ANOMALY": 3, "BSTAR": 0, "MEAN_MOTION_DOT": 0, "MEAN_MOTION_DDOT": 0}


def fake_fetch(official: list[dict], hobbyist: list[dict], shapes: dict | None = None):
    return lambda cache_dir: {"satcat_csv": SATCAT, "gp_batches": [("celestrak", official)],
                              "fallback_batches": [("hobbyist", hobbyist)], "shapes": shapes or {},
                              "groups": {}, "log": ["stub"]}


def test_refresh_writes_catalogue_with_real_hobbyist_and_simulated_objects(tmp_path, monkeypatch):
    # 81011 is a published analyst object; 99001 is a hobbyist-only object and must not count as one.
    monkeypatch.setattr(sources, "fetch_all", fake_fetch([orbit(25544), orbit(81011)], [orbit(37348), orbit(99001)]))
    monkeypatch.setattr(refresh.simulate, "ANALYST_OBJECTS_REPORTED", 5)
    stats = refresh.refresh(tmp_path)

    assert stats["drawn"] == 4 and stats["no_orbit"] == 0
    assert stats["by_source"] == {"celestrak": 2, "hobbyist": 2}
    assert stats["analyst_objects_published"] == 1 and stats["simulated"] == 4      # 5 reported - 1 published
    built = json.loads(gzip.decompress((tmp_path / refresh.CATALOG_FILE).read_bytes()))
    assert len(built["objects"]) == 4 + 4
    assert refresh.catalogue_age_seconds(tmp_path, datetime.now(timezone.utc)) < 60


def test_a_rebuild_that_lost_most_orbits_keeps_the_previous_catalogue(tmp_path, monkeypatch):
    monkeypatch.setattr(refresh.simulate, "ANALYST_OBJECTS_REPORTED", 0)
    monkeypatch.setattr(sources, "fetch_all", fake_fetch([orbit(n) for n in (25544, 37348, 81011, 81012)], []))
    refresh.refresh(tmp_path)
    before = (tmp_path / refresh.CATALOG_FILE).read_bytes()

    monkeypatch.setattr(sources, "fetch_all", fake_fetch([orbit(25544)], []))       # 1 of 4 left
    with pytest.raises(RuntimeError, match="keeping the previous catalogue"):
        refresh.refresh(tmp_path)
    assert (tmp_path / refresh.CATALOG_FILE).read_bytes() == before


def test_a_first_build_with_no_orbits_at_all_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "fetch_all", fake_fetch([], []))
    with pytest.raises(RuntimeError, match="Only 0 objects"):
        refresh.refresh(tmp_path)
    assert not (tmp_path / refresh.CATALOG_FILE).exists()


def test_catalogue_age(tmp_path):
    now = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
    assert refresh.catalogue_age_seconds(tmp_path, now) == float("inf")
    (tmp_path / refresh.STATS_FILE).write_text(json.dumps({"generated": (now - timedelta(hours=3)).isoformat()}))
    assert refresh.catalogue_age_seconds(tmp_path, now) == pytest.approx(3 * 3600)
    (tmp_path / refresh.STATS_FILE).write_text("not json")
    assert refresh.catalogue_age_seconds(tmp_path, now) == float("inf")


def test_objects_with_only_a_known_orbit_shape_are_drawn_but_not_counted_as_real(tmp_path, monkeypatch):
    shapes = {
        37348: {"period": 97.0, "perigee": 250.0, "apogee": 1000.0, "inc": 97.9},   # catalogued, no orbit: used
        25544: {"period": 92.9, "perigee": 410.0, "apogee": 420.0, "inc": 51.6},    # has a real orbit: ignored
        55555: {"period": 100.0, "perigee": 700.0, "apogee": 710.0, "inc": 98.0},   # not in the catalogue: ignored
    }
    monkeypatch.setattr(sources, "fetch_all", fake_fetch([orbit(25544)], [], shapes))
    monkeypatch.setattr(refresh.simulate, "ANALYST_OBJECTS_REPORTED", 0)
    stats = refresh.refresh(tmp_path)

    assert stats["drawn"] == 1 and stats["no_orbit"] == 1
    assert stats["position_unknown"] == 1 and stats["not_drawn"] == 0
    assert stats["drawn_catalogued"] + stats["position_unknown"] + stats["not_drawn"] == stats["catalogued"]
    built = json.loads(gzip.decompress((tmp_path / refresh.CATALOG_FILE).read_bytes()))
    field = {name: i for i, name in enumerate(built["fields"])}
    usa = next(o for o in built["objects"] if o[field["id"]] == 37348)
    assert usa[field["src"]] == "gcat-shape" and usa[field["name"]] == "USA 224"
    assert usa[field["i"]] == 97.9 and usa[field["period"]] == pytest.approx(97.0, abs=0.01)
    assert usa[field["perigee"]] == pytest.approx(250, abs=30) and usa[field["apogee"]] == pytest.approx(1000, abs=30)
    assert len(built["objects"]) == 2


def test_a_known_shape_that_dips_below_the_minimum_height_is_not_drawn(tmp_path, monkeypatch):
    shapes = {37348: {"period": 87.0, "perigee": -50.0, "apogee": 300.0, "inc": 97.9}}
    monkeypatch.setattr(sources, "fetch_all", fake_fetch([orbit(25544)], [], shapes))
    monkeypatch.setattr(refresh.simulate, "ANALYST_OBJECTS_REPORTED", 0)
    stats = refresh.refresh(tmp_path)
    assert stats["position_unknown"] == 0 and stats["not_drawn"] == 1
