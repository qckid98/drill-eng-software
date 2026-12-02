"""
Import master reference data from the Drilling Time Excel workbook.

Usage:
    python manage.py import_drilltime_master "path/to/DrillTime_ BDA-G3 - Cluster BDA-D1.xlsx"

Safe to re-run: everything uses update_or_create keyed on natural keys.
What it imports:
    - Sheet `ROP`           -> HoleSection + RopRate rows
    - Sheet `Tab 1.0`       -> ActivityCategoryL1/L2 + DrillingActivity rows
    - Sheet `A.Proposal`    -> RigSpec, Well seed, casing defaults
    - Sheet `Name MGR`      -> Well parameters (KOP, TOL, overlap, rates)
    - Seeds default MudTypes (Gel Water, KCL Polymer, HPWBM)
"""
from decimal import Decimal, InvalidOperation
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from masterdata.models import (
    ActivityCategoryL1,
    ActivityCategoryL2,
    DrillingActivity,
    HoleSection,
    HoursCalcMethod,
    MudType,
    PhaseType,
    RigSpec,
    RopRate,
)


def _to_decimal(value):
    if value in (None, ""):
        return None
    try:
        return Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return None


def _text(value):
    return str(value).strip() if value is not None else ""


# Heuristic mapping: which L1 names should be considered non-drilling by default.
NON_DRILLING_KEYWORDS = (
    "RIG UP", "RIG DOWN", "MOVING", "MOVE", "ENDURANCE", "SKID",
    "WAIT", "STANDBY", "NIPPLE", "BOPE", "HANDLE",
)
COMPLETION_KEYWORDS = ("COMPLETION", "PERFORATION", "PACKER", "TUBING")


def guess_phase_type(l1_name: str) -> str:
    upper = l1_name.upper()
    for kw in COMPLETION_KEYWORDS:
        if kw in upper:
            return PhaseType.COMPLETION
    for kw in NON_DRILLING_KEYWORDS:
        if kw in upper:
            return PhaseType.NON_DRILLING
    return PhaseType.DRILLING


# Keywords to determine hours_calc_method from activity description.
INTERVAL_ROP_KEYWORDS = (
    "DRILLING FORMATION",
)
INTERVAL_ROP_L1_KEYWORDS = (
    "DRILLING FORMATION",
)
RATE_BASED_KEYWORDS = (
    "RIH CASING", "RUNNING CASING", "RUN CASING",
    "POOH BIT", "POOH 36", "POOH 26", "POOH 17", "POOH 12", "POOH 8",
    "RIH BIT", "RIH BHA",
    "ROUND TRIP", "TRIP AND CLEAN",
)
RATE_BASED_L1_KEYWORDS = (
    "POOH", "RIH BIT", "RIH CASING", "TRIP", "STAND UP",
)


def guess_calc_method(description: str, l1_name: str) -> str:
    """Determine hours_calc_method from activity description.

    - INTERVAL_ROP: activities that calculate hours from interval/ROP×24
      Only "Drilling Formation" activities (actual formation drilling).
    - RATE_BASED: activities that use operational rates (depth/stands/joints)
      POOH, RIH, Trip, Running Casing, Stand Up activities.
    - FIXED: everything else (static hours — Rig Up, Cement, Circulate, etc.)
    """
    upper = description.upper()
    l1_upper = l1_name.upper()

    # INTERVAL_ROP: only actual "Drilling Formation" activities
    for kw in INTERVAL_ROP_KEYWORDS:
        if kw in upper:
            return HoursCalcMethod.INTERVAL_ROP

    # Check L1 for drilling formation category
    for kw in INTERVAL_ROP_L1_KEYWORDS:
        if kw in l1_upper and "DRILLING FORMATION" in upper:
            return HoursCalcMethod.INTERVAL_ROP

    # RATE_BASED: POOH, RIH, Trip, Casing running
    for kw in RATE_BASED_KEYWORDS:
        if kw in upper:
            return HoursCalcMethod.RATE_BASED

    # Check L1 category for rate-based patterns
    for kw in RATE_BASED_L1_KEYWORDS:
        if kw == l1_upper or l1_upper.startswith(kw):
            return HoursCalcMethod.RATE_BASED

    return HoursCalcMethod.FIXED


class Command(BaseCommand):
    help = "Import drilling master data (ROP, activity library, rigs) from the source Excel workbook."

    def add_arguments(self, parser):
        parser.add_argument("excel_path", type=str, help="Path to DrillTime_*.xlsx")
        parser.add_argument(
            "--dry-run", action="store_true",
            help="Parse and report counts but don't write to database.",
        )

    def handle(self, *args, **options):
        path = Path(options["excel_path"])
        if not path.exists():
            raise CommandError(f"File not found: {path}")

        try:
            import openpyxl  # noqa: F401
        except ImportError as exc:
            raise CommandError(
                "openpyxl is not installed. Run: pip install -r requirements.txt"
            ) from exc

        from openpyxl import load_workbook
        self.stdout.write(f"Loading workbook {path.name} ...")
        wb = load_workbook(path, data_only=True, read_only=True)

        with transaction.atomic():
            self._seed_mud_types()
            self._import_rop(wb)
            self._import_tab1(wb)
            self._import_rig(wb)
            self._import_name_mgr(wb)
            if options["dry_run"]:
                transaction.set_rollback(True)
                self.stdout.write(self.style.WARNING("Dry run -- rolled back."))
            else:
                self.stdout.write(self.style.SUCCESS("Import complete."))

    # ------------------------------------------------------------------
    # Mud types (static seed)
    # ------------------------------------------------------------------
    def _seed_mud_types(self):
        defaults = [
            ("Gel Water", "Basic bentonite water mud"),
            ("KCL Polimer", "Potassium chloride polymer mud"),
            ("KCL Polymer", "Potassium chloride polymer mud"),
            ("HPWBM", "High Performance Water Based Mud"),
            ("OBM", "Oil Based Mud"),
        ]
        for name, desc in defaults:
            MudType.objects.update_or_create(
                name=name, defaults={"description": desc}
            )
        self.stdout.write(f"  MudTypes: {MudType.objects.count()}")

    # ------------------------------------------------------------------
    # ROP sheet -> HoleSection + RopRate
    # ------------------------------------------------------------------
    def _import_rop(self, wb):
        if "ROP" not in wb.sheetnames:
            self.stdout.write(self.style.WARNING("  ROP sheet missing, skipping."))
            return
        ws = wb["ROP"]

        header_row = None
        size_col = None
        for idx, row in enumerate(ws.iter_rows(min_row=1, max_row=15, values_only=True), start=1):
            lowered = [_text(c).lower() for c in row]
            if "start" in lowered and "end" in lowered and any("rop" in c for c in lowered):
                header_row = idx
                start_idx = lowered.index("start")
                size_col = max(0, start_idx - 1)
                break
        if header_row is None:
            self.stdout.write(self.style.WARNING("  ROP header not found -- sheet layout changed?"))
            return

        created_sections = 0
        created_rates = 0
        for row in ws.iter_rows(min_row=header_row + 1, values_only=True):
            if not row:
                continue
            size = _to_decimal(row[size_col]) if size_col < len(row) else None
            if size is None:
                continue
            start = _to_decimal(row[size_col + 1]) or Decimal("0")
            end = _to_decimal(row[size_col + 2]) or Decimal("0")
            days = _to_decimal(row[size_col + 3]) or Decimal("0")
            rop = _to_decimal(row[size_col + 4]) or Decimal("0")

            label = f'{size.normalize():f}"'
            order_value = max(0, int((Decimal("100") - size) * 10))
            section, created = HoleSection.objects.update_or_create(
                size_inch=size,
                defaults={"label": label, "order": order_value},
            )
            if created:
                created_sections += 1
            RopRate.objects.update_or_create(
                hole_section=section,
                start_depth_m=start,
                end_depth_m=end,
                defaults={"days": days, "rop_m_per_day": rop},
            )
            created_rates += 1

        self.stdout.write(
            f"  HoleSection: {HoleSection.objects.count()} (new {created_sections}), "
            f"RopRate rows touched: {created_rates}"
        )

    # ------------------------------------------------------------------
    # Tab 1.0 -> Activity library
    #
    # Actual column layout (0-indexed from col A):
    #   col 3 (D)  = CATEGORY LEVEL #1 number (integer: 1, 2, 3, ...)
    #   col 4 (E)  = CATEGORY LEVEL #1 name (only on L1 header rows)
    #   col 5 (F)  = CATEGORY LEVEL #2 number (integer: 101, 102, 201, ...)
    #   col 6 (G)  = CATEGORY LEVEL #2 name / activity description
    #   col 7 (H)  = CATEGORY LEVEL #3 number (integer: 40101, 40102, ...)
    #   col 8 (I)  = CATEGORY LEVEL #3 description (sub-activity)
    #   col 13 (N) = CODE (e.g. '1b', '2b')
    #   col 15 (P) = HOLE SECTION size (e.g. 36, 26, 17.5, 12.25, 8.5, 6)
    #   col 23 (X) = DRILLING TIME (HRS) STD
    #   col 24 (Y) = DRILLING TIME (HRS) ADJUSTING
    #   col 25 (Z) = DRILLING TIME (HRS) TOTAL (STD + ADJUSTING, rounded)
    #
    # Structure (from Excel calculated values):
    #   L1 header row: col D has integer, col E has L1 name.
    #       Due to merged cells, cols F-N also contain the L1 name text.
    #       Detection: col D is a positive integer AND col E has text.
    #
    #   L2 activity (flat, no sub-activities):
    #       col F has L2 number (e.g. 101), col G has activity description.
    #       Due to merged cells, cols H-M also contain the same text.
    #       Has hours in col X or Y or Z.
    #       Detection: col F is a number > 0, col D is empty/None.
    #
    #   L2 header (with sub-activities below):
    #       Same as above but col Z = "---------" (no valid hours).
    #       Sub-activities follow in L3 rows.
    #
    #   L3 sub-activity:
    #       col H has L3 number (e.g. 40101), col I has description.
    #       col P has hole section, col X/Y/Z has hours.
    #       Detection: col H is a number > 0, col F is empty/None.
    # ------------------------------------------------------------------
    def _import_tab1(self, wb):
        sheet_name = None
        for candidate in ("Tab 1.0", "Tab1.0", "TAB 1.0"):
            if candidate in wb.sheetnames:
                sheet_name = candidate
                break
        if sheet_name is None:
            self.stdout.write(self.style.WARNING("  Tab 1.0 sheet missing, skipping."))
            return

        ws = wb[sheet_name]

        COL_L1_NUM = 3       # D
        COL_L1_NAME = 4      # E
        COL_L2_NUM = 5       # F
        COL_L2_NAME = 6      # G
        COL_L3_NUM = 7       # H
        COL_L3_DESC = 8      # I  (sub-activity description)
        COL_CODE = 13         # N
        COL_HOLE_SECTION = 15 # P  (hole section size)
        COL_HOURS_STD = 23    # X
        COL_HOURS_ADJ = 24    # Y
        COL_HOURS_TOTAL = 25  # Z

        l1_cache = {}      # name -> ActivityCategoryL1
        l2_cache = {}      # (l1_name, l2_name) -> ActivityCategoryL2
        activities_created = 0
        activities_updated = 0
        hole_section_links = 0
        current_l1 = None
        current_l1_name = None
        current_l2 = None
        current_l2_name = None
        l1_order = 0
        l2_order = 0

        def _cell(row, idx):
            return row[idx] if idx < len(row) else None

        def _is_positive_number(val):
            """Check if value is a positive number (int or float)."""
            if val is None:
                return False
            if isinstance(val, (int, float)):
                return val > 0
            try:
                return float(val) > 0
            except (ValueError, TypeError):
                return False

        def _get_hours(row):
            """Extract hours from TOTAL (Z), falling back to STD (X) + ADJ (Y)."""
            total = _to_decimal(_cell(row, COL_HOURS_TOTAL))
            if total is not None:
                return total
            std = _to_decimal(_cell(row, COL_HOURS_STD))
            adj = _to_decimal(_cell(row, COL_HOURS_ADJ))
            if std is not None and adj is not None:
                return std + adj
            if std is not None:
                return std
            if adj is not None:
                return adj
            return None

        def _is_separator(val):
            """Check if a cell value is a separator like '--------'."""
            if val is None:
                return False
            return str(val).strip().startswith("---")

        for row in ws.iter_rows(min_row=6, values_only=True):
            if not row:
                continue

            l1_num = _cell(row, COL_L1_NUM)
            l1_name_raw = _text(_cell(row, COL_L1_NAME))
            l2_num = _cell(row, COL_L2_NUM)
            l2_name_raw = _text(_cell(row, COL_L2_NAME))
            l3_num = _cell(row, COL_L3_NUM)
            l3_desc = _text(_cell(row, COL_L3_DESC))
            code = _text(_cell(row, COL_CODE))
            hole_size = _to_decimal(_cell(row, COL_HOLE_SECTION))
            hours = _get_hours(row)

            # --- L1 header row ---
            # Detection: col D has a positive integer AND col E has text.
            # In merged-cell rows, col G will also have the L1 name (same text),
            # so we detect L1 by the presence of a number in col D.
            if _is_positive_number(l1_num) and l1_name_raw:
                current_l1_name = l1_name_raw
                if current_l1_name not in l1_cache:
                    obj, _ = ActivityCategoryL1.objects.update_or_create(
                        name=current_l1_name[:150],
                        defaults={"order": l1_order},
                    )
                    l1_cache[current_l1_name] = obj
                    l1_order += 1
                current_l1 = l1_cache[current_l1_name]
                current_l2 = None
                current_l2_name = None
                l2_order = 0
                continue

            if current_l1 is None:
                continue

            # --- L3 sub-activity row ---
            # Detection: col H has a positive number, col F is empty/not a number.
            # These are sub-activities under an L2 header.
            if _is_positive_number(l3_num) and not _is_positive_number(l2_num):
                if not l3_desc:
                    continue

                # Determine L2 parent
                l2 = current_l2
                if l2 is None:
                    fallback_name = current_l1_name or "(umum)"
                    l2_key = (current_l1_name, fallback_name)
                    if l2_key not in l2_cache:
                        l2_obj, _ = ActivityCategoryL2.objects.update_or_create(
                            parent=current_l1,
                            name=fallback_name[:250],
                            defaults={"order": 0},
                        )
                        l2_cache[l2_key] = l2_obj
                    l2 = l2_cache[l2_key]

                effective_code = code
                if not effective_code:
                    effective_code = str(int(l3_num)) if isinstance(l3_num, (int, float)) else ""
                effective_code = effective_code[:20]

                obj, created = DrillingActivity.objects.update_or_create(
                    category_l2=l2,
                    code=effective_code,
                    description=l3_desc[:500],
                    defaults={
                        "default_hours": hours or Decimal("0"),
                        "phase_type": guess_phase_type(current_l1_name or ""),
                        "hours_calc_method": guess_calc_method(
                            l3_desc, current_l1_name or ""
                        ),
                    },
                )
                if created:
                    activities_created += 1
                else:
                    activities_updated += 1

                if hole_size is not None:
                    try:
                        hs = HoleSection.objects.get(size_inch=hole_size)
                        obj.applies_to_hole_sections.add(hs)
                        hole_section_links += 1
                    except HoleSection.DoesNotExist:
                        pass
                continue

            # --- L2 row (col F has number) ---
            # Could be either:
            #   a) L2 header (has sub-activities below) — TOTAL col = "--------"
            #   b) L2 flat activity (no sub-activities) — has valid hours
            if _is_positive_number(l2_num) and l2_name_raw:
                total_cell = _cell(row, COL_HOURS_TOTAL)

                # Check if this is an L2 header (separator in TOTAL column)
                if _is_separator(total_cell) and hours is None:
                    # This is an L2 sub-category header
                    current_l2_name = l2_name_raw
                    l2_key = (current_l1_name, current_l2_name)
                    if l2_key not in l2_cache:
                        l2_obj, _ = ActivityCategoryL2.objects.update_or_create(
                            parent=current_l1,
                            name=current_l2_name[:250],
                            defaults={"order": l2_order},
                        )
                        l2_cache[l2_key] = l2_obj
                        l2_order += 1
                    current_l2 = l2_cache[l2_key]
                    continue

                # This is a flat L2 activity (activity directly under L1)
                # Use L1 name as the L2 parent category
                fallback_name = current_l1_name or "(umum)"
                l2_key = (current_l1_name, fallback_name)
                if l2_key not in l2_cache:
                    l2_obj, _ = ActivityCategoryL2.objects.update_or_create(
                        parent=current_l1,
                        name=fallback_name[:250],
                        defaults={"order": 0},
                    )
                    l2_cache[l2_key] = l2_obj
                l2 = l2_cache[l2_key]

                effective_code = code
                if not effective_code:
                    effective_code = str(int(l2_num)) if isinstance(l2_num, (int, float)) else ""
                effective_code = effective_code[:20]

                obj, created = DrillingActivity.objects.update_or_create(
                    category_l2=l2,
                    code=effective_code,
                    description=l2_name_raw[:500],
                    defaults={
                        "default_hours": hours or Decimal("0"),
                        "phase_type": guess_phase_type(current_l1_name or ""),
                        "hours_calc_method": guess_calc_method(
                            l2_name_raw, current_l1_name or ""
                        ),
                    },
                )
                if created:
                    activities_created += 1
                else:
                    activities_updated += 1

                if hole_size is not None:
                    try:
                        hs = HoleSection.objects.get(size_inch=hole_size)
                        obj.applies_to_hole_sections.add(hs)
                        hole_section_links += 1
                    except HoleSection.DoesNotExist:
                        pass

        self.stdout.write(
            f"  Activity categories L1={ActivityCategoryL1.objects.count()} "
            f"L2={ActivityCategoryL2.objects.count()} "
            f"Activities={DrillingActivity.objects.count()} "
            f"(new {activities_created}, updated {activities_updated}, "
            f"hole_section_links={hole_section_links})"
        )

    # ------------------------------------------------------------------
    # A.Proposal sheet -> seed RigSpec
    # ------------------------------------------------------------------
    def _import_rig(self, wb):
        if "A.Proposal" not in wb.sheetnames:
            return
        ws = wb["A.Proposal"]
        platform_name = None
        horsepower = None
        floor_height = None
        capacity = None
        status = None

        for row in ws.iter_rows(min_row=50, max_row=65, values_only=True):
            for idx, cell in enumerate(row):
                text = _text(cell).upper()
                if "PLATFORM" in text and platform_name is None:
                    for c in row[idx + 1:]:
                        if c:
                            platform_name = _text(c)
                            break
                if "HORSE POWER" in text or "HORSEPOWER" in text:
                    for c in row[idx + 1:]:
                        if c and _to_decimal(c) is not None:
                            horsepower = int(_to_decimal(c))
                            break
                if "FLOOR HEIGHT" in text or "TINGGI RIG" in text:
                    for c in row[idx + 1:]:
                        if c and _to_decimal(c) is not None:
                            floor_height = _to_decimal(c)
                            break
                # Same labels/cells as import_drilltime_template (B56/F56, B57/F57, B59/F59).
                if "STATUS RIG" in text:
                    for c in row[idx + 1:]:
                        if c:
                            status = _text(c)
                            break
                if "KAPASITAS" in text:
                    for c in row[idx + 1:]:
                        if c:
                            capacity = _text(c)
                            break

        if not platform_name:
            platform_name = "PDSI #04.3"
        defaults = {
            "horsepower": horsepower,  # no guess: the template's F56 "TARIF HORSE POWER" is 750, not 1500
            "floor_height_m": floor_height,
            "status": status or "Active",
            "notes": "Seeded from A.Proposal sheet",
        }
        if capacity:
            defaults["capacity"] = capacity[:100]  # absent on the sheet: keep what the template import wrote
        RigSpec.objects.update_or_create(platform_name=platform_name[:100], defaults=defaults)
        self.stdout.write(f"  RigSpec seeded: {platform_name}")

    # ------------------------------------------------------------------
    # Name MGR sheet -> Well parameters (KOP, TOL, overlap, rates)
    # ------------------------------------------------------------------
    def _import_name_mgr(self, wb):
        if "Name MGR" not in wb.sheetnames:
            self.stdout.write(self.style.WARNING("  Name MGR sheet missing, skipping."))
            return
        ws = wb["Name MGR"]

        params = {}
        for row in ws.iter_rows(min_row=1, max_row=min(100, ws.max_row), values_only=True):
            if not row:
                continue
            for idx, cell in enumerate(row):
                text = _text(cell).upper()
                if "KOP #1" in text:
                    for c in row[idx + 1:]:
                        val = _to_decimal(c)
                        if val is not None:
                            params["kop_1"] = val
                            break
                if "TOL 7IN" in text or "TOL 7 IN" in text:
                    for c in row[idx + 1:]:
                        val = _to_decimal(c)
                        if val is not None:
                            params["tol_7in"] = val
                            break
                if "TOL 4" in text:
                    for c in row[idx + 1:]:
                        val = _to_decimal(c)
                        if val is not None:
                            params["tol_4in"] = val
                            break
                if "OVERLAP LINER 7" in text:
                    for c in row[idx + 1:]:
                        val = _to_decimal(c)
                        if val is not None:
                            params["overlap_7in"] = val
                            break
                if "OVERLAP LINER 4" in text:
                    for c in row[idx + 1:]:
                        val = _to_decimal(c)
                        if val is not None:
                            params["overlap_4in"] = val
                            break

        self.stdout.write(f"  Name MGR parameters found: {params}")
