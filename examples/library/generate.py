"""Write the made-up library example: members.csv, events.csv and loans.csv.

    python examples/library/generate.py [OUT_DIR]

Deterministic (a fixed seed): the committed files are this script's output, and a test checks
that they still are. Every name, email, phone, id and amount is invented; emails use the
reserved example.org and example.net domains, phones the 020 7946 0xxx range set aside for
drama. The planted hazards (see answers.json) are:

- two members with the same name and different emails and phones (they must not merge);
- an email typed in capitals in the events system;
- three members who changed phone, each a second row in members.csv (a new version); one of
  them came to an event before the change, so the events system holds the old phone;
- attendees with no email, but the same name and phone as a member (a rule for a missing key);
- two attendees, not members, who share a household phone;
- loans whose member_ref is an events attendee id, for people who exist only in the events
  system (the link to members is found for most loans, not all);
- one attendee with the same name and phone as a member but another email, who borrowed under
  the attendee id: a possible duplicate for a person to decide (a merge moves those loans).
"""

from __future__ import annotations

import csv
import random
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

SEED = 20261230
MEMBERS = 57
ATTENDEES = 40
LOANS = 300
ITEMS = 120

FIRST = """
    Ana Ben Chloe Dev Elin Farid Greta Hugo Ines Jonas Kira Liam Mira Nils Olga Pavel
    Quinn Rosa Sami Tilda Ugo Vera Wim Yara Zeno Alba Bruno Cleo Dara Emil
""".split()
LAST = """
    Ashdown Brightwater Coldridge Dunmere Eastholm Fernlow Glenbrook Hollin Ivybridge
    Juniperwood Kestrel Lind Marsh Northcote Oakhurst Pellow Quarry Redfern Stonely
    Thornbury Underhill Vale Westerly Yarrow
""".split()
DOMAINS = ["example.org", "example.net"]
MEMBER_COLUMNS = ["member_no", "name", "email", "phone", "joined_on", "updated_at"]
EVENT_COLUMNS = ["attendee_id", "name", "email", "phone", "signed_up_on", "updated_at"]
LOAN_COLUMNS = ["loan_id", "member_ref", "item_code", "loaned_on", "days", "late_fee"]


def _phone(n: int) -> str:
    return f"020 7946 0{n:03d}"


def _email(first: str, last: str, domain: str) -> str:
    return f"{first}.{last}@{domain}".lower()


def _day(rng: random.Random, start: date, end: date) -> date:
    return start + timedelta(days=rng.randrange((end - start).days + 1))


def _stamp(d: date, rng: random.Random) -> str:
    t = datetime(d.year, d.month, d.day, rng.randrange(8, 18), rng.randrange(60))
    return t.strftime("%Y-%m-%d %H:%M:%S")


def build() -> dict[str, list[dict[str, str]]]:
    rng = random.Random(SEED)
    phones = iter(rng.sample(range(1000), 200))
    names = [(f, la) for f in FIRST for la in LAST]
    rng.shuffle(names)
    used: set[tuple[str, str]] = set()

    def new_name():
        while True:
            n = names.pop()
            if n not in used and n != ("Rosa", "Lind"):
                used.add(n)
                return n

    # members: one person each; two share the name Rosa Lind (different email and phone)
    people = []
    for i in range(1, MEMBERS + 1):
        first, last = ("Rosa", "Lind") if i in (12, 41) else new_name()
        domain = DOMAINS[i % 2]
        email = _email(first, last, domain)
        if i == 41:
            email = "rosa.lind.reads@example.net"
        joined = _day(rng, date(2019, 1, 1), date(2025, 12, 31))
        people.append(
            {
                "member_no": f"M{i:04d}",
                "name": f"{first} {last}",
                "email": email,
                "phone": _phone(next(phones)),
                "joined_on": joined.isoformat(),
                "updated_at": _stamp(
                    _day(rng, max(joined, date(2025, 6, 1)), date(2025, 12, 31)), rng
                ),
            }
        )
    members = [dict(p) for p in people]
    # three members changed phone in 2026: a second row, a new version
    changed = {7: date(2026, 6, 10), 23: date(2026, 4, 2), 35: date(2026, 9, 15)}
    for i, when in changed.items():
        new = dict(people[i - 1])
        new["phone"] = _phone(next(phones))
        new["updated_at"] = _stamp(when, rng)
        members.append(new)
    members.sort(key=lambda r: (r["member_no"], r["updated_at"]))

    # events: 24 attendees are members, 16 are not
    events = []
    member_attendees = sorted(rng.sample([i for i in range(1, MEMBERS + 1) if i != 41], 23) + [7])
    member_attendees = sorted(set(member_attendees))[:24]
    plain = [i for i in member_attendees if i not in (7, 12)]
    no_email = set(plain[1:5])  # four members came without giving an email
    capitals = plain[6]  # one email typed in capitals
    n = 0
    for i in member_attendees:
        p = people[i - 1]
        n += 1
        email = "" if i in no_email else p["email"]
        if i == capitals:
            email = email.upper()
        signed = _day(rng, date(2026, 1, 10), date(2026, 5, 30))
        events.append(
            {
                "attendee_id": f"EV-{n:03d}",
                "name": p["name"],
                "email": email,
                # member 7 came before the phone change: the events system has the old phone
                "phone": p["phone"],
                "signed_up_on": signed.isoformat(),
                "updated_at": _stamp(signed, rng),
            }
        )
    household = _phone(next(phones))
    # a member who came to no event as a member, but signed up with another email and
    # borrowed under the attendee id
    twin = people[max(set(range(1, MEMBERS + 1)) - set(member_attendees) - {12, 41}) - 1]
    others = []
    for k in range(ATTENDEES - len(events)):
        n += 1
        if k == 0:
            first, last = twin["name"].split(" ")
            email = _email(first, last, "example.org" if "net" in twin["email"] else "example.net")
            phone = twin["phone"]
        else:
            first, last = new_name()
            email = "" if k == 9 else _email(first, last, DOMAINS[k % 2])
            phone = household if k in (4, 5) else _phone(next(phones))
        signed = _day(rng, date(2026, 1, 10), date(2026, 5, 30))
        row = {
            "attendee_id": f"EV-{n:03d}",
            "name": f"{first} {last}",
            "email": email,
            "phone": phone,
            "signed_up_on": signed.isoformat(),
            "updated_at": _stamp(signed, rng),
        }
        events.append(row)
        others.append(row)

    # loans: mostly by member number; some by attendee id (people only in the events system)
    borrowers = [p["member_no"] for p in people]
    by_attendee = [others[0]["attendee_id"], others[1]["attendee_id"], others[2]["attendee_id"]]
    by_attendee.append(others[3]["attendee_id"])
    items = [f"BK-{1000 + k}" for k in rng.sample(range(1, 900), ITEMS)]
    refs = [rng.choice(borrowers) for _ in range(LOANS - 16)]
    refs += (
        [by_attendee[0]] * 4 + [by_attendee[1]] * 5 + [by_attendee[2]] * 4 + [by_attendee[3]] * 3
    )
    # each Rosa Lind borrows, and so do the members who changed phone
    refs[:5] = ["M0012", "M0041", "M0041", "M0007", "M0007"]
    rng.shuffle(refs)
    loans = []
    for k, ref in enumerate(refs, start=1):
        loaned = _day(rng, date(2026, 1, 2), date(2026, 11, 30))
        days = rng.choice([7, 14, 14, 14, 21, 21, 28]) + rng.choice([0, 0, 0, 0, 1, 3, 6, 9])
        fee = max(0, days - 21) * 0.25
        loans.append(
            {
                "loan_id": f"L{k:05d}",
                "member_ref": ref,
                "item_code": rng.choice(items),
                "loaned_on": loaned.isoformat(),
                "days": str(days),
                "late_fee": f"{fee:.2f}",
            }
        )
    loans.sort(key=lambda r: (r["loaned_on"], r["loan_id"]))
    for k, r in enumerate(loans, start=1):
        r["loan_id"] = f"L{k:05d}"
    return {"members": members, "events": events, "loans": loans}


def write(out: Path) -> None:
    data = build()
    columns = {"members": MEMBER_COLUMNS, "events": EVENT_COLUMNS, "loans": LOAN_COLUMNS}
    for name, rows in data.items():
        with open(out / f"{name}.csv", "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=columns[name], lineterminator="\n")
            w.writeheader()
            w.writerows(rows)


if __name__ == "__main__":
    write(Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent)
