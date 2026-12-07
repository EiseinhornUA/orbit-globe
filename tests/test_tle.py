import pytest

from backend import catalog, tle

ISS = """ISS (ZARYA)
1 25544U 98067A   04236.56031392  .00020137  00000-0  16538-3 0  9993
2 25544  51.6335 344.7760 0007976 126.2523 325.9359 15.70406856328906
"""


def test_reads_every_field_of_a_three_line_set():
    (record,) = tle.parse_tle_text(ISS)
    assert record["OBJECT_NAME"] == "ISS (ZARYA)"
    assert record["NORAD_CAT_ID"] == 25544
    assert record["OBJECT_ID"] == "1998-067A"
    assert record["EPOCH"].startswith("2004-08-23T13:26:51")       # day 236.56031392 of 2004
    assert record["MEAN_MOTION_DOT"] == pytest.approx(0.00020137)
    assert record["MEAN_MOTION_DDOT"] == 0.0
    assert record["BSTAR"] == pytest.approx(0.16538e-3)
    assert record["INCLINATION"] == pytest.approx(51.6335)
    assert record["RA_OF_ASC_NODE"] == pytest.approx(344.7760)
    assert record["ECCENTRICITY"] == pytest.approx(0.0007976)
    assert record["ARG_OF_PERICENTER"] == pytest.approx(126.2523)
    assert record["MEAN_ANOMALY"] == pytest.approx(325.9359)
    assert record["MEAN_MOTION"] == pytest.approx(15.70406856)


def test_two_line_sets_without_names_and_broken_sets():
    lines = ISS.splitlines()
    text = "\n".join([lines[1], lines[2], "1 garbage", "2 garbage", lines[1], lines[2]])
    records = tle.parse_tle_text(text)
    assert [r["OBJECT_NAME"] for r in records] == ["", ""]
    assert [r["NORAD_CAT_ID"] for r in records] == [25544, 25544]


@pytest.mark.parametrize("field,number", [("25544", 25544), ("    5", 5), ("A0178", 100178), ("Z9999", 339999)])
def test_catalogue_numbers_including_alpha5(field, number):
    assert tle.catalogue_number(field) == number


def test_parsed_sets_go_through_the_same_merge_as_other_sources():
    merged = catalog.merge_gp([], [("hobbyist", tle.parse_tle_text(ISS))])
    assert merged[25544]["src"] == "hobbyist"
    assert merged[25544]["n"] == pytest.approx(15.70406856)
