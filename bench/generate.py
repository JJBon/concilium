"""A deterministic generator of synthetic organisation records with known right answers.

Every organisation is made up from word lists. Each one gets one to four source records with
planted variants (case, punctuation, "Limited" for "Ltd", a key written differently, a missing
key), planted conflicts (two confirmed sources disagree on the founding year), settled
disagreements (a proposed record disagrees, which a rule settles), corrections, hard duplicates
that the rules should miss (a typo in the name of a record without a key), and traps (different
organisations with the same name).

With ``hard_negatives``, it also adds groups of **different** organisations that look alike, as
they do in any real register (written from general MDM knowledge, for training and testing a
matching model on more than easy pairs):

- a **business centre**: several organisations at one address, behind one switchboard phone;
- the **same name in another town**: unrelated businesses that happen to share a name;
- a **parent and subsidiary**: "X Group" and "X Services Ltd", same office and phone, own keys;
- a **franchise**: branches of one brand in different towns, often with one booking line;
- a **successor at the same address**: a new business on the old one's premises, sometimes
  under a similar name, sometimes keeping the phone number.

Each is its own organisation with its own registry key, so the truth keeps them apart.

The truth is returned alongside: which organisation each record belongs to, and which
organisations have a planted conflict.
"""

from __future__ import annotations

import csv
import random
from dataclasses import dataclass, field
from pathlib import Path

ADJ = [
    "Alder",
    "Birch",
    "Cedar",
    "Dogwood",
    "Elm",
    "Fir",
    "Hazel",
    "Juniper",
    "Larch",
    "Maple",
    "Oak",
    "Pine",
    "Rowan",
    "Spruce",
    "Willow",
    "Yew",
    "Amber",
    "Cobalt",
    "Indigo",
    "Saffron",
    "Copper",
    "Silver",
    "Granite",
    "Harbour",
    "Meadow",
    "River",
]
NOUN = [
    "Bakery",
    "Tools",
    "Books",
    "Garden Supplies",
    "Joinery",
    "Textiles",
    "Print Works",
    "Cycles",
    "Ceramics",
    "Coffee",
    "Lighting",
    "Glass",
    "Pottery",
    "Optics",
    "Freight",
    "Furniture",
    "Kitchens",
    "Robotics",
    "Labs",
    "Studio",
]
QUALIFIER = [
    "",
    "North",
    "South",
    "East",
    "West",
    "Old",
    "New",
    "Upper",
    "Lower",
    "Little",
    "Great",
    "Royal",
]
FORM = ["Ltd", "& Sons", "Co", "Group", "Partners", ""]
CITIES = [
    "Easton",
    "Weston",
    "Northam",
    "Southam",
    "Midford",
    "Lakeby",
    "Hillcrest",
    "Brookvale",
    "Stonebridge",
    "Ashworth",
]
SOURCES = ["registry", "crm", "web"]
SUBSIDIARY = ["Holdings", "Services", "Trading", "Property", "Logistics", "Finance"]
HARD_NEGATIVES = (
    "business_centre",
    "same_name_other_town",
    "parent_subsidiary",
    "franchise",
    "successor",
)
COLUMNS = [
    "record_id",
    "source",
    "registry_id",
    "name",
    "city",
    "postcode",
    "phone",
    "founded_year",
    "status",
    "updated_at",
    "corrects",
]


@dataclass
class Dataset:
    records: list[dict]
    truth: dict[str, str]  # record_id -> organisation id
    planted_conflicts: set[str]  # organisation ids with a founding-year conflict in "current"
    notes: dict[str, int] = field(default_factory=dict)  # counts of each planted case
    hard: set[str] = field(default_factory=set)  # records planted to defeat the rules

    def write(self, folder: Path) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "records.csv"
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=COLUMNS)
            w.writeheader()
            w.writerows(self.records)
        return path


def generate(n_orgs: int = 1000, seed: int = 7, hard_negatives: float = 0.0) -> Dataset:
    """``hard_negatives``: about that many extra organisations per original one, in groups of
    look-alikes (see the module docstring); 0 gives the same data as before they existed."""
    capacity = len(QUALIFIER) * len(ADJ) * len(NOUN) * len(FORM)
    if n_orgs * (1 + hard_negatives) > capacity // 2:
        raise ValueError(f"at most {capacity // 2} organisations (the word lists are small)")
    rnd = random.Random(seed)
    records: list[dict] = []
    truth: dict[str, str] = {}
    planted: set[str] = set()
    hard: set[str] = set()
    notes = {
        k: 0
        for k in (
            "organisations",
            "records",
            "key_variant",
            "name_variant",
            "missing_key",
            "hard_duplicate",
            "conflict",
            "settled_by_rule",
            "correction",
            "same_name_trap",
            *(f"hard_negative_{k}" for k in HARD_NEGATIVES if hard_negatives),
        )
    }
    used_names: set[str] = set()
    counter = 0

    def rid() -> str:
        nonlocal counter
        counter += 1
        return f"rec-{counter:06d}"

    def day(month_lo=1, month_hi=12) -> str:
        return (
            f"2026-{rnd.randint(month_lo, month_hi):02d}-{rnd.randint(1, 28):02d} "
            f"{rnd.randint(7, 18):02d}:00:00"
        )

    def new_name(r: random.Random = rnd) -> str:
        while True:
            parts = (r.choice(QUALIFIER), r.choice(ADJ), r.choice(NOUN), r.choice(FORM))
            name = " ".join(x for x in parts if x)
            if name not in used_names:
                used_names.add(name)
                return name

    def postcode() -> str:
        return (
            f"{rnd.choice('ABCDEFGHJKLMNPRSTW')}{rnd.choice('ABCDEFGHJKLMNPRSTW')}"
            f"{rnd.randint(1, 9)} {rnd.randint(1, 9)}{rnd.choice('ABDEFGHJLNPQRSTUWXYZ')}"
            f"{rnd.choice('ABDEFGHJLNPQRSTUWXYZ')}"
        )

    orgs = []
    for i in range(n_orgs):
        org = {
            "id": f"org-{i:05d}",
            "key": f"REG-{i:05d}",
            "name": new_name(),
            "city": rnd.choice(CITIES),
            "postcode": postcode(),
            "phone": f"0100 {rnd.randint(0, 999999):06d}",
            "founded": rnd.randint(1950, 2024),
        }
        orgs.append(org)
    # traps: a few organisations reuse another's name, in another place, with their own key
    for org in rnd.sample(orgs, max(1, n_orgs // 50)):
        other = rnd.choice(orgs)
        if other is not org:
            org["name"] = other["name"]
            notes["same_name_trap"] += 1
    if hard_negatives:
        # a separate random stream, so the original organisations' records do not change
        hn_rnd = random.Random(f"{seed}-hard")
        orgs += _hard_negatives(
            orgs, int(n_orgs * hard_negatives), hn_rnd, lambda: new_name(hn_rnd), notes
        )

    for org in orgs:
        notes["organisations"] += 1
        n = rnd.choices([1, 2, 3, 4], weights=[3, 4, 2, 1])[0]
        sources = rnd.sample(SOURCES, min(n, 3)) + (["crm"] if n == 4 else [])
        conflict = n >= 2 and rnd.random() < 0.08
        settled = n >= 2 and not conflict and rnd.random() < 0.10
        made = []
        for source in sources:
            rec = {
                "record_id": rid(),
                "source": source,
                "registry_id": org["key"],
                "name": org["name"],
                "city": org["city"],
                "postcode": org["postcode"],
                "phone": org["phone"],
                "founded_year": str(org["founded"]),
                "status": "confirmed",
                "updated_at": day(),
                "corrects": "",
            }
            if source == "web":
                rec["status"] = "proposed"
                if rnd.random() < 0.6:
                    rec["registry_id"] = ""
                    notes["missing_key"] += 1
                    if rnd.random() < 0.15:  # a typo the rules should miss
                        nm = rec["name"]
                        pos = rnd.randrange(1, len(nm) - 1)
                        rec["name"] = nm[:pos] + nm[pos + 1 :]
                        notes["hard_duplicate"] += 1
                        hard.add(rec["record_id"])
            if rec["registry_id"] and rnd.random() < 0.2:
                rec["registry_id"] = rec["registry_id"].lower().replace("-", " ")
                notes["key_variant"] += 1
            if rnd.random() < 0.3:
                rec["name"] = rnd.choice(
                    [rec["name"].upper(), rec["name"] + ".", rec["name"].replace("Ltd", "Limited")]
                )
                notes["name_variant"] += 1
            made.append(rec)
        confirmed = [r for r in made if r["status"] == "confirmed"]
        if conflict and len(confirmed) >= 2:
            confirmed[-1]["founded_year"] = str(org["founded"] + rnd.choice([-2, -1, 1, 2]))
            planted.add(org["id"])
            notes["conflict"] += 1
        elif settled:
            proposed = [r for r in made if r["status"] == "proposed"]
            if proposed and confirmed:
                proposed[0]["founded_year"] = str(org["founded"] + 1)
                notes["settled_by_rule"] += 1
        if n == 4 and not conflict and rnd.random() < 0.5:
            # the second crm record corrects the first one's phone, so it supersedes it
            crm = [r for r in made if r["source"] == "crm"]
            if len(crm) == 2:
                crm[0]["phone"] = f"0100 {rnd.randint(0, 999999):06d}"
                crm[1]["corrects"] = crm[0]["record_id"]
                crm[1]["founded_year"] = ""  # a correction carries only what it corrects
                notes["correction"] += 1
        for rec in made:
            truth[rec["record_id"]] = org["id"]
            records.append(rec)
    rnd.shuffle(records)
    notes["records"] = len(records)
    return Dataset(records, truth, planted, notes, hard)


def _base(name: str) -> str:
    """A name without its legal form."""
    words = name.split()
    while words and words[-1] in {"Ltd", "Co", "Group", "Partners", "Sons", "&"}:
        words.pop()
    return " ".join(words) or name


def _hard_negatives(orgs: list[dict], n: int, rnd: random.Random, new_name, notes) -> list[dict]:
    """About ``n`` new organisations, in look-alike groups with existing or new ones."""
    originals = list(orgs)
    out: list[dict] = []
    next_id = len(orgs)

    def org(**kw) -> dict:
        nonlocal next_id
        o = {
            "id": f"org-{next_id:05d}",
            "key": f"REG-{next_id:05d}",
            "name": kw.pop("name", None) or new_name(),
            "city": rnd.choice(CITIES),
            "postcode": None,
            "phone": f"0100 {rnd.randint(0, 999999):06d}",
            "founded": rnd.randint(1950, 2024),
        }
        o.update(kw)
        o["postcode"] = o["postcode"] or postcode()
        next_id += 1
        out.append(o)
        return o

    def postcode() -> str:
        letters = "ABCDEFGHJKLMNPRSTW"
        return (
            f"{rnd.choice(letters)}{rnd.choice(letters)}{rnd.randint(1, 9)} "
            f"{rnd.randint(1, 9)}{rnd.choice('ABDEFGHJLNPQRSTUWXYZ')}"
            f"{rnd.choice('ABDEFGHJLNPQRSTUWXYZ')}"
        )

    while len(out) < n:
        kind = rnd.choice(HARD_NEGATIVES)
        notes[f"hard_negative_{kind}"] += 1
        if kind == "business_centre":  # tenants at one address, one switchboard number
            city, pc = rnd.choice(CITIES), postcode()
            phone = f"0100 {rnd.randint(0, 999999):06d}"
            for _ in range(rnd.randint(3, 5)):
                org(city=city, postcode=pc, phone=phone)
        elif kind == "same_name_other_town":  # unrelated, same name, elsewhere
            other = rnd.choice(originals)
            org(
                name=other["name"],
                city=rnd.choice([c for c in CITIES if c != other["city"]]),
                postcode=postcode(),
            )
        elif kind == "parent_subsidiary":  # one office, one phone, two legal entities
            parent = rnd.choice(originals)
            name = f"{_base(parent['name'])} {rnd.choice(SUBSIDIARY)} {rnd.choice(['Ltd', ''])}"
            org(
                name=name.strip(),
                city=parent["city"],
                postcode=parent["postcode"],
                phone=parent["phone"] if rnd.random() < 0.7 else None,
                founded=min(2025, parent["founded"] + rnd.randint(1, 15)),
            )
        elif kind == "franchise":  # one brand, several towns, often one booking line
            brand = _base(new_name())
            line = f"0100 {rnd.randint(0, 999999):06d}" if rnd.random() < 0.5 else None
            for town in rnd.sample(CITIES, rnd.randint(2, 4)):
                name = brand if rnd.random() < 0.5 else f"{brand} {town}"
                org(name=name, city=town, postcode=postcode(), phone=line)
        else:  # successor: new business on the old one's premises
            old = rnd.choice(originals)
            similar = rnd.random() < 0.5
            name = f"{_base(old['name'])} {rnd.choice(['Ltd', 'Co', 'Group'])}" if similar else None
            org(
                name=name,
                city=old["city"],
                postcode=old["postcode"],
                phone=old["phone"] if rnd.random() < 0.5 else None,
                founded=min(2025, max(old["founded"], 2015) + rnd.randint(1, 9)),
            )
    for o in out:  # a phone left None gets its own number
        o["phone"] = o["phone"] or f"0100 {rnd.randint(0, 999999):06d}"
    return out
