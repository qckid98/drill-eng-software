"""Build and run a lossless Excel export for a proposal.

Django only serializes proposal inputs into a JSON plan. An isolated Excel
process (``excel_worker``) copies the reference workbook, writes the plan,
recalculates the original formula network and saves the final file. Nothing
here recalculates or saves Django models.
"""
from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import tempfile
import zipfile
from contextlib import contextmanager
from pathlib import Path
from xml.etree import ElementTree

from django.conf import settings

from proposals.models import CompletionSpec, SectionKind

CASING_ROWS = range(36, 43)  # A.Proposal drilling rows; row 43 is "Completion"
SLOT_ROWS = range(4, 16)  # Tab 3.0 AJ4:AJ15 selected package names


class ExcelExportError(RuntimeError):
    """An export validation or Excel automation failure."""


def _number(value):
    """Return a float for Decimal/int/numeric text, else None."""
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _add(cells, sheet, cell, value, kind="text"):
    cells.append({"sheet": sheet, "cell": cell, "value": value, "kind": kind})


def _auto(cells, sheet, cell, value):
    """Numeric text stays numeric so workbook formulas keep working."""
    number = _number(value)
    if number is not None:
        _add(cells, sheet, cell, number, "number")
    else:
        _add(cells, sheet, cell, None if value is None or value == "" else str(value))


def _date(cells, sheet, cell, value):
    _add(cells, sheet, cell, value.isoformat() if value else None, "date")


def _validate_section_activities(section):
    """Return the package name when the web activities equal the package."""
    template = section.section_template
    activities = list(section.activities.order_by("order", "pk"))
    if template is None:
        if activities:
            raise ExcelExportError(
                f"Section {section} memiliki aktivitas tetapi belum memiliki paket Tab 2.0. "
                "Terapkan paket section sebelum export."
            )
        return None
    if template.phase_kind != section.section_kind:
        raise ExcelExportError(f"Paket {template.name} tidak sesuai jenis section {section}.")
    if template.hole_section_id and template.hole_section_id != section.hole_section_id:
        raise ExcelExportError(f"Paket {template.name} tidak sesuai ukuran hole section {section}.")

    items = list(template.items.order_by("order", "pk"))
    if len(activities) != len(items) or any(
        proposed.activity_id != item.activity_id
        or proposed.hours_override != item.default_hours
        or proposed.adjusting_hours
        for proposed, item in zip(activities, items)
    ):
        raise ExcelExportError(
            f"Aktivitas {section} berbeda dari paket {template.name}. "
            "Terapkan ulang paket agar isi web dan Excel sama."
        )
    return template.name


def _is_completion(section):
    return section.section_kind == SectionKind.COMPLETION or section.is_completion


def _too_many(label, limit):
    return ExcelExportError(f"Workbook hanya mendukung {limit} {label}.")


def build_export_plan(proposal, template_path, output_path):
    """Serialize every workbook input; never saves proposal data."""
    cells = []
    well, rig = proposal.well, proposal.rig
    contract = [part.strip() for part in well.contract_area.split("/", 1)]

    def ap(cell, value):
        _auto(cells, "A.Proposal", cell, value)

    for cell, value in {
        "F4": well.operator,
        "F5": contract[0],
        "F6": contract[1] if len(contract) > 1 else None,
        "F10": well.get_project_type_display().upper(),
        "F11": well.get_well_type_display().upper(),
        "F12": well.get_well_category_display().upper(),
        "F13": well.cluster or well.name,
        "F14": well.location,
        "F15": well.field,
        "F16": well.basin,
        "F17": well.elevation_m,
        "F18": well.target_formation,
        "F19": well.surface_lat,
        "H19": well.surface_lon,
        "F20": well.target_lat,
        "H20": well.target_lon,
        "F23": well.kop_m,
        "F26": well.inclination_deg,
        "F27": well.azimuth_deg,
        "F60": proposal.dollar_rate,
        # F74 "MOB / DEMOB DAYS". F75 ("INTERVAL TOTAL PERFO", 0.0 "MTR") is not demob.
        "F74": proposal.mob_days,
        "F54": rig.platform_name if rig else None,
        "F55": rig.floor_height_m if rig else None,
        "F56": rig.horsepower if rig else None,  # "TARIF HORSE POWER"
        "F57": rig.status if rig else None,
        "F59": rig.capacity if rig else None,  # "KAPASITAS RIG"
    }.items():
        ap(cell, value)
    _date(cells, "A.Proposal", "F9", proposal.date_input)
    _date(cells, "A.Proposal", "F68", proposal.spud_date)

    sections = list(proposal.casing_sections.select_related("section_template", "hole_section"))
    drilling = [s for s in sections if not _is_completion(s) and s.section_kind == SectionKind.DRILLING]
    if len(drilling) > len(CASING_ROWS):
        raise _too_many("baris casing/drilling section", len(CASING_ROWS))
    casing_columns = {
        "F": lambda s: s.hole_section.size_inch if s.hole_section else None,
        "G": lambda s: s.od_csg,
        "H": lambda s: s.weight_lbs_ft,
        "I": lambda s: s.id_csg,
        "J": lambda s: s.depth_m,
        "K": lambda s: s.top_of_liner_m,
        "L": lambda s: s.mud_type.name if s.mud_type else None,
        "N": lambda s: s.sg_from,
        "O": lambda s: s.sg_to,
        "S": lambda s: s.drilling_rate_m_per_day,
        "T": lambda s: s.casing_type,
        "V": lambda s: s.thread,
        "W": lambda s: s.range_spec,
    }
    for index, row in enumerate(CASING_ROWS):
        section = drilling[index] if index < len(drilling) else None
        for column, getter in casing_columns.items():
            ap(f"{column}{row}", getter(section) if section else None)
    ap("F43", "Completion" if any(_is_completion(s) for s in sections) else None)

    tubing = list(proposal.tubing_items.order_by("order", "pk"))
    if len(tubing) > 3:
        raise _too_many("baris production tubing", 3)
    for index in range(3):
        item = tubing[index] if index < len(tubing) else None
        for column, field in enumerate(("od_inch", "id_inch", "weight_lbs_ft", "avg_length_m")):
            ap(f"{"FGHI"[column]}{49 + index}", getattr(item, field) if item else None)  # J is a formula

    markers = list(well.formation_markers.order_by("order", "pk"))
    if len(markers) > 8:
        raise _too_many("formation markers", 8)
    for index in range(8):
        marker = markers[index] if index < len(markers) else None
        ap(f"L{46 + index}", marker.name if marker else None)
        ap(f"M{46 + index}", marker.depth_m if marker else None)

    tube_lengths = list(proposal.tube_length_ranges.all())
    if len(tube_lengths) > 4:
        raise _too_many("average tube lengths", 4)
    for index in range(4):
        item = tube_lengths[index] if index < len(tube_lengths) else None
        ap(f"P{46 + index}", item.label if item else None)
        ap(f"Q{46 + index}", item.avg_length_m if item else None)

    rates = list(proposal.operational_rates.order_by("order", "pk"))
    if len(rates) > 5:
        raise _too_many("operational rates", 5)
    for index in range(5):
        rate = rates[index] if index < len(rates) else None
        ap(f"T{46 + index}", rate.rate_name if rate else None)
        ap(f"W{46 + index}", rate.value if rate else None)  # X (unit) is a formula

    try:
        completion = proposal.completion_spec
    except CompletionSpec.DoesNotExist:
        completion = None
    for cell, field in {
        "I62": "salt_type", "I63": "sg", "I64": "yield_value", "I65": "packaging_kg_per_sax",
    }.items():
        ap(cell, getattr(completion, field) if completion else None)
    coring = list(completion.coring_intervals.order_by("order", "pk")) if completion else []
    if len(coring) > 10:
        raise _too_many("coring intervals", 10)
    for index in range(10):
        item = coring[index] if index < len(coring) else None
        for column, field in {"M": "depth_from_m", "O": "coring_mtrg_m", "Q": "oh_section_inch"}.items():
            ap(f"{column}{64 + index}", getattr(item, field) if item else None)

    ordered = sorted(sections, key=lambda s: (s.order, s.pk))
    validated = [(s, _validate_section_activities(s)) for s in ordered]
    packages = [name for _, name in validated if name]
    if len(packages) > len(SLOT_ROWS):
        raise _too_many("paket aktivitas terpilih", len(SLOT_ROWS))
    for index, row in enumerate(SLOT_ROWS):
        _add(cells, "Tab 3.0", f"AJ{row}", packages[index] if index < len(packages) else None)

    # The worker refuses a 0 here: a selected package that did not sequence
    # into Tab 3.0 shows up only as F29/F30 = 0 (audit W7/D1).
    require_positive = []
    if any(name and s.section_kind == SectionKind.DRILLING for s, name in validated):
        require_positive.append("F29")  # dry hole days
    if any(name and _is_completion(s) for s, name in validated):
        require_positive.append("F30")  # completion days

    return {
        "template": str(template_path),
        "output": str(output_path),
        "cells": cells,
        "packages": packages,
        "require_positive": require_positive,
    }


def _sheet_parts(names):
    return {n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")}


def validate_workbook(template_path, output_path, replaced_formulas=0):
    """Verify parts OpenPyXL would discard and that Excel did not corrupt.

    ``replaced_formulas`` counts template formulas intentionally overwritten by
    proposal inputs (reported by the worker); every other formula must survive.
    """
    with zipfile.ZipFile(template_path) as source, zipfile.ZipFile(output_path) as result:
        bad_part = result.testzip()
        if bad_part:
            raise ExcelExportError(f"File Excel rusak pada bagian {bad_part}.")
        source_names, result_names = set(source.namelist()), set(result.namelist())
        for prefix in ("xl/charts/", "xl/externalLinks/"):
            if {n for n in source_names if n.startswith(prefix)} != {
                n for n in result_names if n.startswith(prefix)
            }:
                raise ExcelExportError(f"Struktur {prefix} berubah saat export.")
        for name in result_names:
            if name.endswith(".xml") or name.endswith(".rels"):
                try:
                    ElementTree.fromstring(result.read(name))
                except ElementTree.ParseError as exc:
                    raise ExcelExportError(f"XML tidak valid pada {name}: {exc}") from exc
        source_book = source.read("xl/workbook.xml")
        result_book = result.read("xl/workbook.xml")
        if source_book.count(b"_xlnm.Print_Area") != result_book.count(b"_xlnm.Print_Area"):
            raise ExcelExportError("Dynamic print area workbook tidak dipertahankan.")
        for name in _sheet_parts(source_names):
            if source.read(name).count(b"dataValidation") != result.read(name).count(b"dataValidation"):
                raise ExcelExportError(f"Data validation berubah pada {name}.")
        source_formulas = sum(source.read(n).count(b"<f") for n in _sheet_parts(source_names))
        result_formulas = sum(result.read(n).count(b"<f") for n in _sheet_parts(result_names))
        if result_formulas < source_formulas - replaced_formulas:
            raise ExcelExportError("Formula workbook tidak dipertahankan.")


@contextmanager
def _export_lock(directory):
    """Excel COM is process-wide; serialize export jobs on this host."""
    import msvcrt  # Windows only; reached after the os.name guard

    lock_path = Path(directory) / "drilltime-excel-export.lock"
    with lock_path.open("a+b") as lock_file:
        try:
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise ExcelExportError("Export Excel lain sedang berjalan. Coba lagi sebentar lagi.") from exc
        try:
            yield
        finally:
            lock_file.seek(0)
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)


def _kill_excel(plan_path):
    pid_path = plan_path.with_suffix(".pid")
    if pid_path.is_file() and pid_path.read_text(encoding="ascii").strip().isdigit():
        subprocess.run(
            ["taskkill", "/PID", pid_path.read_text(encoding="ascii").strip(), "/T", "/F"],
            capture_output=True, check=False,
        )


def export_proposal_to_excel(proposal):
    """Return the final XLSX bytes; never recalculates or saves Django models."""
    if os.name != "nt":
        raise ExcelExportError("Export Excel memerlukan Windows dan desktop Microsoft Excel.")
    template_path = Path(settings.DRILLTIME_EXCEL_TEMPLATE)
    if not template_path.is_file():
        raise ExcelExportError(f"Template Excel tidak ditemukan: {template_path}")

    temp_root = Path(settings.EXCEL_EXPORT_TEMP_DIR or tempfile.gettempdir())
    temp_root.mkdir(parents=True, exist_ok=True)
    with _export_lock(temp_root), tempfile.TemporaryDirectory(
        prefix="drilltime-export-", dir=temp_root
    ) as directory:
        output_path = Path(directory) / "DrillTime.xlsx"
        plan_path = Path(directory) / "plan.json"
        plan = build_export_plan(proposal, template_path, output_path)
        plan_path.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
        try:
            process = subprocess.run(
                [sys.executable, "-m", "proposals.services.excel_worker", str(plan_path)],
                cwd=settings.BASE_DIR, capture_output=True, text=True,
                timeout=settings.EXCEL_EXPORT_TIMEOUT_SECONDS, check=False,
            )
        except subprocess.TimeoutExpired as exc:
            _kill_excel(plan_path)
            raise ExcelExportError("Export Excel melewati batas waktu. Coba lagi.") from exc
        except OSError as exc:
            raise ExcelExportError(f"Microsoft Excel tidak dapat dijalankan: {exc}") from exc
        if process.returncode or not output_path.is_file():
            detail = (process.stderr or process.stdout).strip().splitlines()
            raise ExcelExportError(detail[-1] if detail else "Microsoft Excel gagal membuat file.")
        report = json.loads(plan_path.with_suffix(".report.json").read_text(encoding="utf-8"))
        validate_workbook(template_path, output_path, len(report["replaced"]))
        return output_path.read_bytes()
