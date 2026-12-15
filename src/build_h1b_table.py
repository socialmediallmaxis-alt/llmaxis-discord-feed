"""Build data/h1b_sponsors.json from the USCIS H-1B Employer Data Hub export.

1. Go to the USCIS "H-1B Employer Data Hub", pick the latest fiscal year
   and export/download the data as CSV.
2. Put the CSV(s) in the data/ folder and run:
       python src/build_h1b_table.py data/*.csv
3. Commit data/h1b_sponsors.json. Refresh once a year.

Column names change between years, so columns are matched loosely: any column
with "employer" or "petitioner" plus "name" is the employer, any column with
"approval" is summed, and "fiscal year" (if present) picks the latest year.
"""
from __future__ import annotations

import csv
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from visa import norm_company  # noqa: E402

OUT = Path(__file__).resolve().parent.parent / "data" / "h1b_sponsors.json"


def num(v: str) -> int:
    v = re.sub(r"[^0-9]", "", v or "")
    return int(v) if v else 0


def main(paths: list[str]):
    totals: dict[tuple[str, str], int] = defaultdict(int)
    for p in paths:
        with open(p, encoding="utf-8-sig", errors="replace", newline="") as f:
            sample = f.read(4096)
            f.seek(0)
            dialect = csv.Sniffer().sniff(sample, delimiters=",\t;")
            reader = csv.reader(f, dialect)
            head = [h.strip().lower() for h in next(reader)]
            ecol = next((i for i, h in enumerate(head) if ("employer" in h or "petitioner" in h) and "name" in h), None)
            if ecol is None:
                ecol = next((i for i, h in enumerate(head) if h in ("employer", "petitioner")), None)
            acols = [i for i, h in enumerate(head) if "approval" in h]
            fcol = next((i for i, h in enumerate(head) if "fiscal" in h), None)
            if ecol is None or not acols:
                sys.exit(f"{p}: couldn't find employer / approval columns in {head}")
            for row in reader:
                if len(row) <= max([ecol, *acols]):
                    continue
                key = norm_company(row[ecol])
                if key:
                    fy = row[fcol].strip() if fcol is not None and len(row) > fcol else ""
                    totals[(key, fy)] += sum(num(row[i]) for i in acols)

    latest: dict[str, dict] = {}
    for (key, fy), n in totals.items():
        cur = latest.get(key)
        if cur is None or (fy or "") > (cur["fy"] or ""):
            latest[key] = {"approvals": n, "fy": fy or None}
    latest = {k: v for k, v in latest.items() if v["approvals"] > 0}
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(latest, sort_keys=True, separators=(",", ":")), encoding="utf-8")
    print(f"wrote {len(latest):,} employers to {OUT}")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    main(sys.argv[1:])
