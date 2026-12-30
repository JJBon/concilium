"""Run the engine on the blind trap set (a separate, unpublished repository; pass its records file) and write its scorer's neutral format.

Usage: python bench/traps.py <entity.toml> <records.csv> <out_dir>, then
python3 <traps>/score.py <traps>/answers.json <out_dir> [<out_dir> ...]
"""

import csv
import sys
from pathlib import Path

from concilium import engine as E
from concilium.backend import DuckDBBackend
from concilium.config import EntityType

toml, src, out = sys.argv[1], sys.argv[2], Path(sys.argv[3])
out.mkdir(parents=True, exist_ok=True)
eng = E.Engine(EntityType.from_toml(toml), DuckDBBackend(None))
eng.load_batch(src)
rows = eng.db.query(f"SELECT record_id, entity_id FROM {eng.t.entities} ORDER BY record_id")
with open(out / "clusters.csv", "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["record_id", "entity_id"])
    for r in rows:
        w.writerow([r["record_id"], r["entity_id"]])
with open(out / "values.csv", "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["entity_id", "attribute", "value"])
    for r in eng.view("current"):
        w.writerow([r["entity_id"], r["attribute"], r["value"] if r["value"] is not None else ""])
with open(out / "asks.csv", "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["entity_id", "record_id"])
    for c in eng.open_conflicts():
        if c["view"] == "current":
            w.writerow([c["entity_id"], ""])
    for c in eng.open_candidates():
        w.writerow(["", c["a"]])
        w.writerow(["", c["b"]])
print(out, len(rows), "records")
