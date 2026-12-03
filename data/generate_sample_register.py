"""Generate the synthetic 500-household register used by the offline demo.

The file is a schema-compatible stand-in for the official Round 2 register.
Dates are anchored to --anchor-date (default: today) and the anchor is stored
in every row so the demo can reproduce the same snapshot later.
"""

from __future__ import annotations

import argparse
import csv
import random
from datetime import date, timedelta
from pathlib import Path

MALE = ["Ramesh", "Suresh", "Mahesh", "Venkat", "Raju", "Kiran", "Anil", "Sunil", "Prakash", "Naveen",
        "Srinivas", "Ravi", "Krishna", "Gopal", "Mohan", "Arjun", "Vijay", "Santosh", "Deepak", "Ashok"]
FEMALE = ["Lakshmi", "Sita", "Radha", "Anita", "Sunita", "Kavita", "Priya", "Meena", "Rani", "Padma",
          "Shanti", "Geeta", "Sarita", "Latha", "Mangala", "Bhavani", "Swathi", "Divya", "Rekha", "Nirmala"]
SURNAMES = ["Reddy", "Rao", "Naidu", "Kumar", "Sharma", "Yadav", "Goud", "Raj", "Prasad", "Varma"]
VILLAGES = ["Nagarjuna Nagar", "Kothapalli", "Ramapuram", "Venkatapur", "Gandhinagar",
            "Ambedkar Colony", "Sriram Nagar", "Brahmanapalli", "Mallapur", "Jagannathapuram"]
ASHA = [f"ASHA-{i:02d}" for i in range(1, 21)]
VACCINES = ["BCG", "OPV-1", "Pentavalent-2", "Pentavalent-3", "MR-1", "Vitamin-A-1", "DPT-Booster"]


def add_days(anchor: date, days: int) -> str:
    return (anchor + timedelta(days=days)).isoformat()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(Path(__file__).with_name("sample_register.csv")))
    parser.add_argument("--households", type=int, default=500)
    parser.add_argument("--anchor-date", default=date.today().isoformat())
    parser.add_argument("--seed", type=int, default=2026)
    args = parser.parse_args()

    rng = random.Random(args.seed)
    anchor = date.fromisoformat(args.anchor_date)
    rows = []
    member_seq = 0

    for h in range(1, args.households + 1):
        hh = f"HH-{h:04d}"
        surname = rng.choice(SURNAMES)
        head_male = rng.random() < 0.75
        head_name = f"{rng.choice(MALE if head_male else FEMALE)} {surname}"
        village = rng.choice(VILLAGES)
        phone = f"9{rng.randint(100000000, 999999999)}"
        asha = rng.choice(ASHA)
        anchor_s = anchor.isoformat()

        members = []
        head_age = rng.randint(28, 62)
        members.append({
            "name": head_name, "age": head_age, "sex": "M" if head_male else "F",
            "pregnant": False, "newborn": False, "child_age": None,
        })
        spouse_age = max(20, head_age + rng.randint(-6, 6))
        members.append({
            "name": f"{rng.choice(FEMALE if head_male else MALE)} {surname}",
            "age": spouse_age, "sex": "F" if head_male else "M",
            "pregnant": False, "newborn": False, "child_age": None,
        })

        # A household may have one pregnant woman, one newborn, and/or young children.
        if rng.random() < 0.10:
            members.append({
                "name": f"{rng.choice(FEMALE)} {surname}", "age": rng.randint(19, 38), "sex": "F",
                "pregnant": True, "newborn": False, "child_age": None,
            })
        if rng.random() < 0.06:
            members.append({
                "name": f"{rng.choice(MALE + FEMALE)} {surname}", "age": 0, "sex": rng.choice(["M", "F"]),
                "pregnant": False, "newborn": True, "child_age": rng.randint(0, 27),
            })
        for _ in range(rng.randint(0, 2)):
            if rng.random() < 0.55:
                members.append({
                    "name": f"{rng.choice(MALE + FEMALE)} {surname}",
                    "age": rng.randint(1, 5), "sex": rng.choice(["M", "F"]),
                    "pregnant": False, "newborn": False, "child_age": rng.randint(60, 1800),
                })

        for m in members:
            member_seq += 1
            row = {
                "anchor_date": anchor_s,
                "household_id": hh,
                "head_name": head_name,
                "village": village,
                "phone": phone,
                "asha_id": asha,
                "member_id": f"M-{h:04d}-{member_seq:05d}",
                "name": m["name"],
                "dob": add_days(anchor, -(m["age"] * 365 + rng.randint(0, 364))) if not m["newborn"]
                       else add_days(anchor, -m["child_age"]),
                "sex": m["sex"],
                "pregnant": "",
                "edd": "",
                "anc_visits_done": "",
                "risk_flags": "",
                "conditions": "",
                "next_anc_date": "",
                "pnc_due_date": "",
                "next_immunization_date": "",
                "immunization_due": "",
                "next_ncd_date": "",
                "ncd_condition": "",
            }

            if m["pregnant"]:
                anc_done = rng.choice([0, 1, 2, 2, 3, 3, 4])
                high_risk = rng.random() < 0.35
                risk = []
                if high_risk:
                    risk = rng.sample(["AGE_35_PLUS", "PREVIOUS_CSECTION", "SEVERE_ANAEMIA",
                                       "HYPERTENSION", "MULTIPLE_PREGNANCY"], k=rng.randint(1, 2))
                row.update({
                    "pregnant": "1",
                    "edd": add_days(anchor, rng.randint(10, 150)),
                    "anc_visits_done": str(anc_done),
                    "risk_flags": "|".join(risk),
                    "next_anc_date": add_days(anchor, rng.randint(-18, 12)),
                })
            elif m["newborn"]:
                row["pnc_due_date"] = add_days(anchor, rng.randint(-6, 5))
                row["next_immunization_date"] = add_days(anchor, rng.randint(-4, 12))
                row["immunization_due"] = "BCG" if rng.random() < 0.4 else "Hepatitis-B-Birth"
            elif m["child_age"] is not None:
                row["next_immunization_date"] = add_days(anchor, rng.randint(-35, 35))
                row["immunization_due"] = rng.choice(VACCINES)
            elif m["age"] >= 30 and rng.random() < 0.30:
                condition = rng.choice(["HYPERTENSION", "DIABETES", "BOTH"])
                row["conditions"] = condition
                row["ncd_condition"] = condition
                row["next_ncd_date"] = add_days(anchor, rng.randint(-25, 20))

            rows.append(row)

    out = Path(args.out)
    with out.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    print(f"wrote {len(rows)} members across {args.households} households to {out}")
    print(f"anchor_date={anchor.isoformat()}")


if __name__ == "__main__":
    main()
