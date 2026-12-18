"""Insert task rows into docs/Smriti_Project_Plan.xlsx under their phase, keeping every
formula, the Overview links, validations and formatting working (CLAUDE.md, task tracker).

    uv run --no-project --with openpyxl python scripts/plan_insert.py rows.json

rows.json: {"after": "10.60", "rows": [{"ID": "10.61", "Phase / task": "...", ...}]}
(column names as in the Plan tab's header). openpyxl does not move references when rows
are inserted, so this does it: every reference to a row after the insertion point in
the Plan and Overview formulas moves down; the phase's own summary row takes the new
rows into its ranges and counts; validations, conditional formats and the filter grow.
"""

import json
import re
import sys
from copy import copy
from pathlib import Path

import openpyxl
from openpyxl.worksheet.cell_range import CellRange

PLAN = Path(__file__).resolve().parents[1] / "docs" / "Smriti_Project_Plan.xlsx"
REF = re.compile(r"(\$?)([A-Z]{1,3})(\$?)(\d+)")


def shift_refs(formula: str, at: int, n: int, sheet_prefix: str | None = None) -> str:
    """Rows >= `at` move down by n. With `sheet_prefix` only references after it
    (e.g. "Plan!") change."""

    def move(m: re.Match[str]) -> str:
        row = int(m.group(4))
        return f"{m.group(1)}{m.group(2)}{m.group(3)}{row + n if row >= at else row}"

    if sheet_prefix is None:
        return REF.sub(move, formula)
    return re.sub(
        re.escape(sheet_prefix) + r"\$?[A-Z]{1,3}\$?\d+(?::\$?[A-Z]{1,3}\$?\d+)?",
        lambda m: REF.sub(move, m.group(0)),
        formula,
    )


def main(spec_path: str) -> int:
    spec = json.loads(Path(spec_path).read_text())
    wb = openpyxl.load_workbook(PLAN)
    ws = wb["Plan"]
    header = [c.value for c in ws[1]]
    col = {name: i + 1 for i, name in enumerate(header)}
    rows_by_id = {str(ws.cell(r, 1).value): r for r in range(2, ws.max_row + 1)}
    after = rows_by_id[spec["after"]]
    at, n = after + 1, len(spec["rows"])
    phase_id = spec["after"].split(".")[0]
    phase_row = rows_by_id[phase_id]

    # Formulas first (they are read before the rows move).
    for sheet in wb.worksheets:
        for row in sheet.iter_rows():
            for c in row:
                if isinstance(c.value, str) and c.value.startswith("="):
                    if sheet is ws:
                        c.value = shift_refs(c.value, at, n)
                    else:
                        c.value = shift_refs(c.value, at, n, "Plan!")
    # The phase's summary covers the new rows: ranges ending at `after`, and its count.
    for c in ws[phase_row]:
        if isinstance(c.value, str) and c.value.startswith("="):
            v = re.sub(rf"(\d+):(\$?[A-Z]{{1,3}}\$?){after}\b", rf"\g<1>:\g<2>{after + n}", c.value)
            count = re.search(r"\)=(\d+),", v)
            if count:
                v = v.replace(f")={count.group(1)},", f")={int(count.group(1)) + n},")
            c.value = v

    style_row = after
    ws.insert_rows(at, n)
    for i, data in enumerate(spec["rows"]):
        r = at + i
        for c in range(1, ws.max_column + 1):
            src = ws.cell(style_row, c)
            dst = ws.cell(r, c)
            if src.has_style:
                dst._style = copy(src._style)
        for name, value in data.items():
            ws.cell(r, col[name], value)
        ws.cell(r, col["Phase"], int(phase_id))
        ws.cell(r, col["Level"], 1)
        k, j = f"K{r}", f"J{r}"
        ws.cell(r, col["Days left"], f'=IF(OR({k}="Done",{j}=""),"",{j}-TODAY())')
        for name in ("Start", "Due", "Completed on"):
            if isinstance(data.get(name), str) and data.get(name):
                from datetime import datetime

                ws.cell(r, col[name], datetime.fromisoformat(data[name]))

    # Validations, conditional formats and the filter grow with the sheet.
    for dv in ws.data_validations.dataValidation:
        ranges = []
        for cr in dv.sqref.ranges:
            lo, hi = cr.min_row, cr.max_row
            lo = lo + n if lo >= at else lo
            hi = hi + n if hi >= at else hi
            ranges.append(
                CellRange(min_col=cr.min_col, max_col=cr.max_col, min_row=lo, max_row=hi).coord
            )
        for i in range(n):
            ranges.append(f"{openpyxl.utils.get_column_letter(col['Status'])}{at + i}")
        dv.sqref = openpyxl.worksheet.cell_range.MultiCellRange(" ".join(ranges))
    cf = ws.conditional_formatting
    rules = [(str(r.sqref), r.rules) for r in cf]
    from openpyxl.formatting.formatting import ConditionalFormattingList

    ws.conditional_formatting = ConditionalFormattingList()
    for sqref, rs in rules:
        new = " ".join(
            CellRange(
                min_col=cr.min_col,
                max_col=cr.max_col,
                min_row=cr.min_row,
                max_row=cr.max_row + n if cr.max_row >= after else cr.max_row,
            ).coord
            for cr in openpyxl.worksheet.cell_range.MultiCellRange(sqref).ranges
        )
        for rule in rs:
            ws.conditional_formatting.add(new, rule)
    if ws.auto_filter.ref:
        fr = CellRange(ws.auto_filter.ref)
        ws.auto_filter.ref = CellRange(
            min_col=fr.min_col, max_col=fr.max_col, min_row=fr.min_row, max_row=fr.max_row + n
        ).coord
    wb.save(PLAN)
    print(f"inserted {n} row(s) after {spec['after']} (row {after}); phase {phase_id} updated")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
