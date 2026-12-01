"""Isolated Microsoft Excel COM worker. Invoked with one JSON plan path.

Runs in its own process so a hung Excel never takes down the Django worker;
the parent kills this process (and the Excel PID written here) on timeout.
"""
from __future__ import annotations

import datetime as dt
import json
import shutil
import sys
from pathlib import Path

XL_CALCULATION_AUTOMATIC = -4105
XL_CALCULATION_MANUAL = -4135
TAB2_FIRST_ROW = 8  # Tab 2.0 col D carries the package name on the first row of each block
TAB2_PACKAGES = f"D{TAB2_FIRST_ROW}:D1182"
TAB3_RANKS = "Z8:Z638"  # Tab 3.0 col Z: sub-section rank per job row; Chart reads ranks 1..21


def _set_value(cell, item):
    value, kind = item["value"], item["kind"]
    if value is None:
        cell.MergeArea.ClearContents()  # clearing only part of a merge is rejected
        return
    cell = cell.MergeArea.Cells(1)  # merged input cells only accept writes on their anchor
    if kind == "number":
        cell.Value = float(value)
    elif kind == "date":
        cell.Value = dt.datetime.combine(dt.date.fromisoformat(value), dt.time())
    else:
        cell.Value = value


def _package_rows(names, name):
    """(first, last) indices of a package block in the Tab 2.0 col D listing:
    the row carrying the name up to the row before the next package name."""
    start = names.index(name)
    end = next((i - 1 for i in range(start + 1, len(names)) if names[i]), len(names) - 1)
    return start, end


def _errors(values):
    """Count Excel error values (#N/A …) in a Range.Value of any shape; numbers
    come back as floats, errors as negative ints."""
    if not isinstance(values, tuple):
        values = ((values,),)
    elif not isinstance(values[0], tuple):
        values = (values,)
    return sum(isinstance(v, int) and v < 0 for row in values for v in row)


def _check_result(excel, tab2, tab3, summary, plan, names):
    """Reject results that are not errors in Excel but are wrong (audit W2/W7/D1)."""
    # A job missing from Tab 1.0 gives #N/A hours that silently drop out of F29:F31.
    for name in plan["packages"]:
        start, end = _package_rows(names, name)
        errors = _errors(tab2.Range(f"R{TAB2_FIRST_ROW + start}:R{TAB2_FIRST_ROW + end}").Value)
        if errors:
            raise ValueError(f"Job tanpa durasi (tidak ada di Tab 1.0): {errors} di paket {name}.")
    # Chart has 21 sub-section slots (VLOOKUP on the Tab 3.0 rank); ranks beyond
    # 21 are silently dropped from F29:F31.
    if excel.WorksheetFunction.Max(tab3.Range(TAB3_RANKS)) > 21:
        raise ValueError("Sub-section paket terpilih melebihi 21 slot Chart; F29/F30 akan terpotong.")
    for address in ("F29", "F30", "F31"):
        if excel.WorksheetFunction.IsError(summary.Range(address)):
            raise ValueError(f"Excel menghasilkan error pada A.Proposal!{address}.")
    for address in plan.get("require_positive", ()):
        if (summary.Range(address).Value or 0) <= 0:
            raise ValueError(f"A.Proposal!{address} = 0 padahal paketnya dipilih; hasil tidak masuk akal.")


def run(plan_path):
    import pythoncom
    import win32com.client
    import win32process

    plan = json.loads(Path(plan_path).read_text(encoding="utf-8"))
    output = Path(plan["output"])
    pid_path = Path(plan_path).with_suffix(".pid")
    shutil.copy2(plan["template"], output)

    pythoncom.CoInitialize()
    excel = workbook = None
    try:
        excel = win32com.client.DispatchEx("Excel.Application")
        pid_path.write_text(str(win32process.GetWindowThreadProcessId(excel.Hwnd)[1]), encoding="ascii")
        excel.Visible = False
        excel.DisplayAlerts = False
        excel.AskToUpdateLinks = False
        excel.EnableEvents = False
        excel.ScreenUpdating = False
        workbook = excel.Workbooks.Open(
            str(output), UpdateLinks=0, ReadOnly=False, IgnoreReadOnlyRecommended=True,
        )
        excel.Calculation = XL_CALCULATION_MANUAL  # needs an open workbook
        sheets = workbook.Worksheets

        # Tab 3.0 AJ4:AJ15 dropdown source is the package list in Tab 2.0 col D.
        names = [row[0] for row in sheets("Tab 2.0").Range(TAB2_PACKAGES).Value]
        known = {value for value in names if isinstance(value, str) and value.strip()}
        missing = [name for name in plan["packages"] if name not in known]
        if missing:
            raise ValueError(f"Paket tidak tersedia di workbook: {', '.join(missing)}")

        replaced = []
        for item in plan["cells"]:
            cell = sheets(item["sheet"]).Range(item["cell"])
            if cell.HasFormula:
                replaced.append(f"{item['sheet']}!{item['cell']}")
            try:
                _set_value(cell, item)
            except Exception as exc:
                raise ValueError(f"Gagal menulis {item['sheet']}!{item['cell']}: {exc}") from exc
        Path(plan_path).with_suffix(".report.json").write_text(
            json.dumps({"replaced": replaced}), encoding="utf-8",
        )

        excel.CalculateFullRebuild()
        _check_result(excel, sheets("Tab 2.0"), sheets("Tab 3.0"), sheets("A.Proposal"), plan, names)
        excel.Calculation = XL_CALCULATION_AUTOMATIC
        workbook.Close(SaveChanges=True)
        workbook = None
        excel.Quit()
        excel = None
    finally:
        if workbook is not None:
            workbook.Close(SaveChanges=False)
        if excel is not None:
            excel.Quit()
        pid_path.unlink(missing_ok=True)
        pythoncom.CoUninitialize()


if __name__ == "__main__":
    try:
        run(sys.argv[1])
    except Exception as exc:
        print(f"Export Excel gagal: {exc}", file=sys.stderr)
        raise SystemExit(1)
