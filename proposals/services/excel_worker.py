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
        known = {
            value for (value,) in sheets("Tab 2.0").Range("D8:D1182").Value
            if isinstance(value, str) and value.strip()
        }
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
        summary = sheets("A.Proposal")
        for address in ("F29", "F30", "F31"):
            if excel.WorksheetFunction.IsError(summary.Range(address)):
                raise ValueError(f"Excel menghasilkan error pada A.Proposal!{address}.")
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
