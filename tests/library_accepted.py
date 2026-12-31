"""The library example's model as a person would leave it after reviewing it, for tests.

The model in ``examples/library`` is a draft: nothing is accepted, the link ``loan`` has an
ask and the metrics are drafts. ``accept`` copies the example's files into a directory and
writes the model with every element accepted by "Test Person" (the tests stand in for the
person, as the tutorial's do), the ask answered (the hub member includes events, so loans that
point to an attendee are a member's) and the drafts confirmed. Made-up data only.
"""

import shutil
import tomllib
from pathlib import Path

from concilium.model import dump_model

LIBRARY = Path(__file__).resolve().parents[1] / "examples" / "library"
PERSON = "Test Person"


def accept(to: Path, *, leave: dict[str, set[str]] | None = None, example: Path = LIBRARY) -> Path:
    """Copy the example (the library, or ``example``: examples/invoices, whose asks are about
    transactions that name other transactions, issue #22, answered "the number is enough") to
    ``to`` and accept every element (but the names in ``leave``, by section). Returns the
    model's path."""
    to.mkdir(parents=True, exist_ok=True)
    for f in example.iterdir():
        if f.suffix in (".csv", ".md"):
            shutil.copy(f, to / f.name)
    data = tomllib.loads((example / "model.toml").read_text(encoding="utf-8"))
    leave = leave or {}
    for section, items in data.items():
        if section == "model":
            continue
        for item in items:
            item.pop("ask", None)
            item.pop("draft", None)
            name = item.get("name") or item.get("target") or ",".join(item.get("pit", []))
            if name not in leave.get(section, set()):
                item["accepted_by"] = PERSON
    path = to / "model.toml"
    path.write_text(dump_model(data), encoding="utf-8")
    return path
