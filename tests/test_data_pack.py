"""The brief's input files are present and unchanged in shape."""

import csv
import json
from pathlib import Path

DATA = Path(__file__).parent.parent / "data"


def test_pack_is_complete() -> None:
    rows = [r for p in (DATA / "transactions").glob("*.csv") for r in csv.DictReader(p.open(encoding="utf-8"))]
    assert len({r["txn_id"] for r in rows}) == 716
    assert len(list((DATA / "conversations").glob("*.json"))) == 10
    assert len(json.loads((DATA / "probes.json").read_text(encoding="utf-8"))) == 40
