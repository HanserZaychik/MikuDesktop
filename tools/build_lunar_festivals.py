"""Build the four lunar festivals from local HKO English annual tables."""
import argparse
from datetime import date
import json
from pathlib import Path
import re


HOLIDAYS = {(1, 1): "new_year", (1, 15): "lantern_festival",
            (5, 5): "dragon_boat", (8, 15): "mid_autumn"}
ROW = re.compile(r"(\d{4})/(\d{1,2})/(\d{1,2})\s+(\d+)((?:st|nd|rd|th)\s+lunar\s+month)?\s+", re.I)


def build(directory):
    result = {}
    for year in range(1970, 2101):
        seen_months = set()
        month = None
        entries = {}
        filename = directory / f"hko-T{year}.txt"
        for line in filename.read_text(encoding="latin-1").splitlines():
            row = ROW.match(line)
            if not row:
                continue
            y, m, d, lunar_day = map(int, row.groups()[:4])
            if row[5]:
                # The HKO repeats the month number at an intercalary month's start.
                month = lunar_day if lunar_day not in seen_months else None
                seen_months.add(lunar_day)
                lunar_day = 1
            key = HOLIDAYS.get((month, lunar_day))
            if key:
                entries[date(y, m, d).isoformat()] = key
        if len(entries) != len(HOLIDAYS) or set(entries.values()) != set(HOLIDAYS.values()):
            raise ValueError(f"Incomplete or duplicate festivals in {filename}")
        result.update(entries)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tables", type=Path, help="Directory containing hko-T1970.txt through hko-T2100.txt")
    parser.add_argument("--output", type=Path, default=Path(__file__).resolve().parents[1] / "assets/lunar-festivals.json")
    args = parser.parse_args()
    args.output.write_text(json.dumps(build(args.tables), indent=2) + "\n", encoding="utf-8")
