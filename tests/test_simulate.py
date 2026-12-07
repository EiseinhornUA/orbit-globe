from datetime import datetime, timezone

from backend import catalog, simulate

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
TEMPLATES = [
    {"id": 81011, "n": 14.2, "e": 0.01, "i": 98.0},
    {"id": 270001, "n": 2.0, "e": 0.6, "i": 63.4},
]


def test_makes_the_requested_number_with_ids_outside_every_real_range():
    made = simulate.simulated_analysts(TEMPLATES, 500)
    assert len(made) == 500
    assert len({m["id"] for m in made}) == 500
    assert min(m["id"] for m in made) >= simulate.FIRST_SIMULATED_ID
    assert {m["src"] for m in made} == {"simulated"}


def test_copies_orbit_shapes_of_the_templates_and_spreads_positions():
    made = simulate.simulated_analysts(TEMPLATES, 500)
    for m in made:
        near = min(TEMPLATES, key=lambda t: abs(t["n"] - m["n"]))
        assert abs(m["n"] - near["n"]) <= near["n"] * simulate.MEAN_MOTION_JITTER + 1e-9
        assert m["e"] == near["e"]
        assert abs(m["i"] - near["i"]) <= simulate.INCLINATION_JITTER_DEG
        assert 0 <= m["raan"] < 360 and 0 <= m["ma"] < 360
    assert len({round(m["ma"]) for m in made}) > 200            # not bunched


def test_is_repeatable_and_handles_nothing_to_do():
    assert simulate.simulated_analysts(TEMPLATES, 50) == simulate.simulated_analysts(TEMPLATES, 50)
    assert simulate.simulated_analysts(TEMPLATES, 0) == []
    assert simulate.simulated_analysts(TEMPLATES, -5) == []
    assert simulate.simulated_analysts([], 50) == []


def test_simulated_rows_are_in_the_catalogue_but_in_no_real_count():
    field = {name: i for i, name in enumerate(catalog.FIELDS)}
    built = catalog.build_catalog({}, {}, {}, NOW, simulate.simulated_analysts(TEMPLATES, 10))
    assert [o[field["type"]] for o in built["objects"]] == ["SIM"] * 10
    assert all(o[field["epoch"]] and o[field["orbit"]] for o in built["objects"])
    stats = built["stats"]
    assert stats["simulated"] == 10
    assert stats["drawn"] == 0 and stats["catalogued"] == 0 and stats["by_orbit"] == {}


def test_shape_only_orbit_keeps_the_real_size_and_tilt_and_is_stable_per_object():
    shape = {"period": 1436.1, "perigee": 35770.0, "apogee": 35800.0, "inc": 3.2}
    a = simulate.shape_only_elements(12345, shape)
    assert a["n"] == 1440.0 / 1436.1 and a["i"] == 3.2
    assert 0 <= a["e"] < 0.001
    assert a["src"] == catalog.SHAPE_ONLY_SOURCE
    assert simulate.shape_only_elements(12345, shape) == a                 # same object, same place
    assert simulate.shape_only_elements(12346, shape)["ma"] != a["ma"]     # another object, another place
    molniya = simulate.shape_only_elements(1, {"period": 718.0, "perigee": 500.0, "apogee": 39800.0, "inc": 63.4})
    assert 0.7 < molniya["e"] < 0.76


def test_invented_positions_do_not_move_when_the_catalogue_is_rebuilt_later():
    shape = {"period": 100.0, "perigee": 700.0, "apogee": 710.0, "inc": 98.0}
    assert simulate.shape_only_elements(52, shape)["epoch"] == simulate.REFERENCE_EPOCH
    assert {m["epoch"] for m in simulate.simulated_analysts(TEMPLATES, 20)} == {simulate.REFERENCE_EPOCH}


def test_invented_orbits_never_dip_below_the_minimum_height():
    low = [{"id": 1, "n": 16.3, "e": 0.0005, "i": 51.6}]           # about 150 km: copies jitter both sides of 120 km
    made = simulate.simulated_analysts(low + TEMPLATES, 2000)
    assert made
    assert all(catalog.orbit_shape(m["n"], m["e"])[0] >= simulate.MIN_PERIGEE_KM for m in made)
    assert simulate.simulated_analysts([{"id": 2, "n": 17.0, "e": 0.0, "i": 0.0}], 10) == []   # below the surface
