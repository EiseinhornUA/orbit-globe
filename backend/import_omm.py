"""Convert a Space-Track "Current Catalog Files" download (OMM XML) into the
JSON cache file the catalogue pipeline reads as its Space-Track source.

Use this when the automatic Space-Track login is not working: download
"All on-orbit objects, including debris" in the browser, convert it, and put
the result on the volume as ``raw/spacetrack-gp.json``. The pipeline keeps
using that copy until a login succeeds.

Standalone on purpose (standard library plus defusedxml), so it can be run in
isolated mode on a downloaded file:

    uv run --python 3.12 --with defusedxml python -I backend/import_omm.py IN.xml OUT.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from defusedxml.ElementTree import iterparse

# OMM tags the pipeline uses, wherever they sit inside a <segment>.
FIELDS = {
    "OBJECT_NAME", "OBJECT_ID", "EPOCH", "MEAN_MOTION", "ECCENTRICITY", "INCLINATION", "RA_OF_ASC_NODE",
    "ARG_OF_PERICENTER", "MEAN_ANOMALY", "NORAD_CAT_ID", "BSTAR", "MEAN_MOTION_DOT", "MEAN_MOTION_DDOT",
}


def convert(xml_path: Path) -> tuple[list[dict[str, str]], str]:
    """All element sets in the file, and the file's creation date."""
    records: list[dict[str, str]] = []
    created = ""
    record: dict[str, str] = {}
    for _, node in iterparse(str(xml_path), events=("end",)):
        tag = node.tag.rsplit("}", 1)[-1]
        if tag in FIELDS:
            record[tag] = (node.text or "").strip()
        elif tag == "CREATION_DATE" and not created:
            created = (node.text or "").strip()
        elif tag == "segment":
            if record.get("NORAD_CAT_ID") and record.get("EPOCH"):
                records.append(record)
            record = {}
            node.clear()  # keep memory flat on a 60 MB file
    return records, created


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    source, target = Path(sys.argv[1]), Path(sys.argv[2])
    found, creation_date = convert(source)
    if not found:
        sys.exit(f"No element sets found in {source}. Is it an OMM XML file from Space-Track?")
    target.write_text(json.dumps(found, separators=(",", ":")))
    epochs = sorted(r["EPOCH"] for r in found)
    print(f"{len(found)} element sets, file created {creation_date}, epochs {epochs[0][:10]} to {epochs[-1][:10]} -> {target}")
