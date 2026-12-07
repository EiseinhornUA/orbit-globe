import pytest

pytest.importorskip("defusedxml")
from backend.import_omm import convert  # noqa: E402

OMM = """<?xml version="1.0" encoding="UTF-8"?>
<ndm><omm id="CCSDS_OMM_VERS" version="3.0"><header><CREATION_DATE>2026-12-05T23:56:31</CREATION_DATE></header>
<body><segment><metadata><OBJECT_NAME>VANGUARD 1</OBJECT_NAME><OBJECT_ID>1958-002B</OBJECT_ID></metadata>
<data><meanElements><EPOCH>2026-12-05T14:57:45.251424</EPOCH><MEAN_MOTION>10.86110987</MEAN_MOTION>
<ECCENTRICITY>0.18394930</ECCENTRICITY><INCLINATION>34.2447</INCLINATION><RA_OF_ASC_NODE>145.1318</RA_OF_ASC_NODE>
<ARG_OF_PERICENTER>191.6091</ARG_OF_PERICENTER><MEAN_ANOMALY>163.5724</MEAN_ANOMALY></meanElements>
<tleParameters><NORAD_CAT_ID>5</NORAD_CAT_ID><BSTAR>0.00032707</BSTAR><MEAN_MOTION_DOT>0.0000027</MEAN_MOTION_DOT>
<MEAN_MOTION_DDOT>0.0</MEAN_MOTION_DDOT></tleParameters>
<userDefinedParameters><USER_DEFINED parameter="OBJECT_TYPE">PAYLOAD</USER_DEFINED></userDefinedParameters>
</data></segment></body></omm>
<omm><body><segment><metadata><OBJECT_NAME>NO EPOCH</OBJECT_NAME></metadata>
<data><tleParameters><NORAD_CAT_ID>6</NORAD_CAT_ID></tleParameters></data></segment></body></omm></ndm>"""


def test_convert_reads_element_sets_and_skips_incomplete_ones(tmp_path):
    path = tmp_path / "catalog.xml"
    path.write_text(OMM)
    records, created = convert(path)
    assert created == "2026-12-05T23:56:31"
    assert len(records) == 1
    assert records[0]["NORAD_CAT_ID"] == "5"
    assert records[0]["OBJECT_NAME"] == "VANGUARD 1"
    assert records[0]["MEAN_MOTION"] == "10.86110987"
    assert "OBJECT_TYPE" not in records[0]


def test_converted_records_feed_the_catalogue_merge(tmp_path):
    from backend import catalog

    path = tmp_path / "catalog.xml"
    path.write_text(OMM)
    merged = catalog.merge_gp([("space-track", convert(path)[0])])
    assert merged[5]["n"] == pytest.approx(10.86110987)
    assert merged[5]["src"] == "space-track"
