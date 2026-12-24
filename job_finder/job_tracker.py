"""Keep a small Excel sheet of the jobs you were given and what happened to each one.

The sheet can live in two places: a main copy the agents write to, and a copy on your PC that you edit in Excel.
`merge` brings both together, using the version from the last sync to tell who changed what.

    python job_finder/job_tracker.py add   --company C --title T --location L --url U [--date YYYY-MM-DD] [--cv FILE]
    python job_finder/job_tracker.py set   --company C [--title T] [--status Applied] [--date YYYY-MM-DD] [--reply TEXT] [--cv FILE]
    python job_finder/job_tracker.py merge --pc PC_COPY.xlsx --base LAST_SYNC.xlsx
    python job_finder/job_tracker.py list
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date, datetime
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

TRACKER_PATH = Path("CVs/Job_Tracker.xlsx")
COLUMNS = {"Found": 12, "Company": 24, "Role": 38, "Location": 24, "Status": 14, "Applied on": 12, "Reply": 44, "Link": 14, "CV": 46}
STATUSES = {"Found": None, "Applied": "DDEBF7", "Interview": "FFF2CC", "Offer": "C6E0B4", "Rejected": "F8CBAD",
            "Closed": "E7E6E6", "Not interested": "E7E6E6"}


class TrackerError(Exception):
    pass


def _plain(text) -> str:
    return re.sub(r"\W+", " ", str(text or "").lower()).strip()


def row_key(row: dict) -> str:
    """The posting's address identifies a job. Without one, company and role do."""
    url = re.sub(r"^https?://(www\.)?", "", str(row.get("Link") or "").strip().lower()).split("#")[0].rstrip("/")
    return url or f"{_plain(row.get('Company'))}|{_plain(row.get('Role'))}"


def load_rows(path: str | Path) -> list[dict]:
    path = Path(path)
    if not path.exists():
        return []
    sheet = load_workbook(path).worksheets[0]
    headers = [str(cell.value or "").strip() for cell in sheet[1]]
    if not {"Company", "Role", "Link"} <= set(headers):
        raise TrackerError(f"{path} is not a job tracker: its first row needs Company, Role and Link")
    rows = []
    for cells in sheet.iter_rows(min_row=2):
        row = {}
        for header, cell in zip(headers, cells):
            if not header:
                continue
            value = cell.hyperlink.target if header == "Link" and cell.hyperlink else cell.value
            if isinstance(value, datetime):
                value = value.date()
            row[header] = value.strip() if isinstance(value, str) else value
        if any(value not in (None, "") for value in row.values()):
            rows.append(row)
    return rows


def _found(row: dict) -> str:
    return str(row.get("Found") or "")


def save_rows(rows: list[dict], path: str | Path) -> None:
    """Write the sheet, newest jobs first. Columns you added yourself are kept after the standard ones."""
    headers = list(COLUMNS) + list(dict.fromkeys(h for row in rows for h in row if h not in COLUMNS))
    book = Workbook()
    sheet = book.active
    sheet.title = "Jobs"
    sheet.append(headers)
    for cell in sheet[1]:
        cell.font = Font(name="Calibri", bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="305496")
        cell.alignment = Alignment(vertical="center")
    for number, row in enumerate(sorted(rows, key=_found, reverse=True), start=2):
        for column, header in enumerate(headers, start=1):
            value = row.get(header)
            cell = sheet.cell(number, column, value)
            cell.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)
            if isinstance(value, str) and value.startswith("="):
                cell.data_type = "s"  # text from a posting or an email must never run as a formula
            if isinstance(value, date):
                cell.number_format = "yyyy-mm-dd"
            link = header == "Link" and re.match(r"https?://", str(value or ""))
            # The CV sits next to the sheet, so its file name alone is a working link.
            if link or (header == "CV" and value and not re.search(r"[/\\:]", str(value))):
                cell.hyperlink = str(value)
                cell.value = "Open posting" if link else value
                cell.font = Font(name="Calibri", color="0563C1", underline="single")
    for column, header in enumerate(headers, start=1):
        sheet.column_dimensions[get_column_letter(column)].width = COLUMNS.get(header, 20)
    status = get_column_letter(headers.index("Status") + 1)
    choices = DataValidation(type="list", formula1=f'"{",".join(STATUSES)}"', allow_blank=True)
    sheet.add_data_validation(choices)
    choices.add(f"{status}2:{status}1000")
    for name, color in STATUSES.items():
        if color:
            rule = CellIsRule(operator="equal", formula=[f'"{name}"'], fill=PatternFill("solid", bgColor=color))
            sheet.conditional_formatting.add(f"{status}2:{status}1000", rule)
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{max(sheet.max_row, 2)}"
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.fitToWidth, sheet.page_setup.fitToHeight = 1, 0
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    book.save(path)


def add_job(rows: list[dict], job: dict) -> bool:
    """Add a job as "Found". A job that is already there only gets its empty cells filled. True when it is new."""
    if not job.get("Company") or not job.get("Role"):
        raise TrackerError("A job needs a company and a role")
    for row in rows:
        same_name = (_plain(row.get("Company")), _plain(row.get("Role"))) == (_plain(job["Company"]), _plain(job["Role"]))
        if row_key(row) == row_key(job) or (same_name and not (row.get("Link") and job.get("Link"))):
            for header, value in job.items():
                if value and not row.get(header):
                    row[header] = value
            return False
    rows.append({"Status": "Found", **job})
    return True


def update_job(rows: list[dict], company: str, title: str = "", **changes) -> dict:
    status = changes.get("Status")
    if status and status not in STATUSES:
        raise TrackerError(f"Status must be one of: {', '.join(STATUSES)}")
    matches = [r for r in rows if _plain(company) and _plain(company) in _plain(r.get("Company"))
               and _plain(title) in _plain(r.get("Role"))]
    if len(matches) != 1:
        found = "; ".join(f"{r.get('Company')}: {r.get('Role')}" for r in matches) or "none"
        raise TrackerError(f"Need exactly one matching job, found {found}")
    if status == "Applied" and not matches[0].get("Applied on"):
        changes.setdefault("Applied on", date.today())
    matches[0].update({header: value for header, value in changes.items() if value})
    return matches[0]


def merge(main: list[dict], pc: list[dict], base: list[dict]) -> list[dict]:
    """Combine both copies. A cell you changed on the PC since the last sync wins, otherwise the main copy does.

    Rows you added or deleted on the PC are added or deleted here too.
    """
    pc_rows, base_rows = {row_key(r): r for r in pc}, {row_key(r): r for r in base}
    merged = []
    for row in main:
        key = row_key(row)
        if key not in pc_rows:
            if key not in base_rows:
                merged.append(row)  # new here, not on the PC yet
            continue
        theirs, before = pc_rows[key], base_rows.get(key, {})
        result = dict(row)
        for header in {*theirs, *before}:
            old, new = before.get(header) or None, theirs.get(header) or None
            if new != old and (new or key in base_rows):
                result[header] = new
        merged.append(result)
    known = {row_key(r) for r in main}
    # In the last sync but gone from the main copy means it was removed there.
    merged += [r for key, r in pc_rows.items() if key not in known and key not in base_rows]
    return merged


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["add", "set", "merge", "list"])
    parser.add_argument("--tracker", default=str(TRACKER_PATH))
    for name in ("company", "title", "location", "url", "date", "cv", "status", "reply", "pc", "base"):
        parser.add_argument(f"--{name}", default="")
    args = parser.parse_args(argv)
    try:
        rows = load_rows(args.tracker)
        result: object = {"rows": len(rows)}
        cv = re.split(r"[/\\]", args.cv)[-1]
        if args.command == "list":
            result = rows
        elif args.command == "add":
            found = date.fromisoformat(args.date) if args.date else date.today()
            new = add_job(rows, {"Found": found, "Company": args.company, "Role": args.title, "Location": args.location,
                                 "Link": args.url, "CV": cv})
            result = {"added": new, "rows": len(rows)}
        elif args.command == "set":
            changes = {"Status": args.status, "Reply": args.reply, "CV": cv}
            if args.date:
                changes["Applied on"] = date.fromisoformat(args.date)
            result = update_job(rows, args.company, args.title, **changes)
        else:
            if not args.pc or not Path(args.pc).exists():
                raise TrackerError("merge needs --pc, the copy from the PC")
            rows = merge(rows, load_rows(args.pc), load_rows(args.base) if args.base else [])
            result = {"rows": len(rows)}
        if args.command != "list":
            save_rows(rows, args.tracker)
        print(json.dumps(result, indent=1, ensure_ascii=False, default=str))
        return 0
    except (TrackerError, OSError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
