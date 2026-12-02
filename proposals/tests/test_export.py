"""
Tests for the Excel export (proposals.services.excel_export / excel_worker).

- Plan mapping: every workbook input cell, formula cells untouched
- Package/activity validation before export
- No database writes during export
- HTTP endpoint: login, IDOR, error path, APPROVED access
- Workbook integrity validation (charts, external link, print area, data validation, formulas)
- Golden workbook: real Excel COM reproduces the reference totals
- import_drilltime_template backfills SectionTemplate provenance
"""
import functools
import io
import os
import tempfile
import unittest
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest import mock

from openpyxl.utils import get_column_letter

from django.conf import settings
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from accounts.models import Role, User
from masterdata.models import (
    ActivityCategoryL1,
    ActivityCategoryL2,
    DrillingActivity,
    HoleSection,
    MudType,
    PhaseType,
    RigSpec,
    SectionTemplate,
    SectionTemplateItem,
)
from proposals.models import (
    CasingSection,
    CompletionSpec,
    CoringInterval,
    OperationalRate,
    Proposal,
    ProposalActivity,
    ProposalStatus,
    SectionKind,
    TubeLengthRange,
    TubingItem,
)
from proposals.services.excel_export import (
    ExcelExportError,
    _export_lock,
    build_export_plan,
    export_proposal_to_excel,
    validate_workbook,
)
from proposals.services.excel_worker import _errors, _package_rows
from proposals.services.templates import apply_template_to_section
from wells.models import FormationMarker, Well

D = Decimal
TEMPLATE = Path(settings.DRILLTIME_EXCEL_TEMPLATE)

# (package name, section kind, hole size) exactly as Tab 3.0!AJ4:AJ9 of the reference.
PACKAGES = [
    ("PRESPUD PREPARATION W/ ENDURANCE TEST", SectionKind.PRE_SPUD, None),
    ('DRILLING 17-1/2"_Vers.A2/AFTER ENDU TEST', SectionKind.DRILLING, "17.5"),
    ('DRILLING 12-1/4"_Vers.A3/STD_NoLogging', SectionKind.DRILLING, "12.25"),
    ('DRILLING 8-1/2"_Vers.A3/STD_Logging', SectionKind.DRILLING, "8.5"),
    ("COMPLETION_Vers.A3/STD Liner", SectionKind.COMPLETION, None),
    ("RIG RELEASE", SectionKind.RIG_RELEASE, None),
]
PACKAGE_NAMES = [name for name, _, _ in PACKAGES]
# (hole, od, weight, id, depth, tol, mud, sg_from, sg_to, rop, type, thread, range)
CASING = [
    ("36", "30", None, None, None, None, "Gel Water", "1.04", "1.05", "93", "", "", ""),
    ("26", "20", "94", None, "80", None, "KCL Polimer", "1.05", "1.13", "250", "K-55", "", ""),
    ("20", "16", None, None, None, None, None, None, None, "0", "", "", ""),
    ("17.5", "13.375", "54.5", "12.5", "734", None, "HPWBM", "1.2", "1.31", "200", "K-55", "BTC", "R-3"),
    ("12.25", "9.625", "40", "8.75", "1187", None, "HPWBM", "1.06", "1.06", "200", "K-55", "BTC", "R-3"),
    ("8.5", "7", "26", "2.8", "1639", "1117", "HPWBM", "1.15", "1.2", "200", "K-55", "BTC", "R-3"),
    ("6", None, None, None, None, None, None, None, None, "0", "", "", ""),
]
REFERENCE_TOTALS = {"F29": 28.229166666666668, "F30": 14.4375, "F31": 64.66666666666667}

ZIP_PARTS = {
    "xl/workbook.xml": (
        b'<workbook><definedNames><definedName name="_xlnm.Print_Area" localSheetId="0">'
        b"OFFSET(x)</definedName></definedNames></workbook>"
    ),
    "xl/worksheets/sheet1.xml": (
        b'<worksheet><dataValidations count="2"><dataValidation sqref="A1"/>'
        b'<dataValidation sqref="A2"/></dataValidations><c r="B1"><f>SUM(1)</f></c>'
        b'<c r="B2"><f>1+1</f></c><c r="B3"><f>A1</f></c></worksheet>'
    ),
    "xl/charts/chart1.xml": b'<chartSpace xmlns="http://schemas.openxmlformats.org/drawingml/2006/chart"/>',
    "xl/externalLinks/externalLink1.xml": b"<externalLink/>",
    "xl/externalLinks/_rels/externalLink1.xml.rels": b"<Relationships/>",
}


def _write_zip(path, parts):
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in parts.items():
            archive.writestr(name, data)


def _read_only_cells(ws, min_row, max_row, min_col, max_col):
    """Read-only worksheets have no cell(); collect values through iter_rows."""
    cells = {}
    rows = ws.iter_rows(min_row=min_row, max_row=max_row, min_col=min_col, max_col=max_col, values_only=True)
    for offset, values in enumerate(rows):
        for column, value in enumerate(values, start=min_col):
            cells[f"{get_column_letter(column)}{min_row + offset}"] = value
    return cells


@functools.lru_cache(maxsize=None)
def _excel_available():
    """Probe desktop Excel once; golden tests are skipped without it."""
    if os.name != "nt" or not TEMPLATE.is_file():
        return False
    try:
        import win32com.client
        win32com.client.DispatchEx("Excel.Application").Quit()
    except Exception:
        return False
    return True


def _cells(plan, sheet="A.Proposal"):
    return {c["cell"]: c for c in plan["cells"] if c["sheet"] == sheet}


class ReferenceFixtureMixin:
    """Proposal whose inputs equal the BDA-G3 reference workbook."""

    @classmethod
    def setUpTestData(cls):
        cls.engineer = User.objects.create_user(username="eng", password="pass", role=Role.ENGINEER)
        cls.other = User.objects.create_user(username="eng2", password="pass", role=Role.ENGINEER)
        cls.well = Well.objects.create(
            name="TST-A1", cluster="CLUSTER TST-Z9", location="TST-Z9", field="UF1",
            basin="BASIN-U", operator="PT. PERTAMINA EP", contract_area="INDONESIA / ASSET 3",
            elevation_m="17.81", target_formation="LAYER U1",
            surface_lat="205732.07", surface_lon="9272507.39",
            target_lat="205730.56", target_lon="9272499.47",
            kop_m="100", inclination_deg="44.58", azimuth_deg="160.09",
        )
        for index, (name, depth) in enumerate([("Cisubuh", "80"), ("Parigi", "758"), ("CBA", "1234")]):
            FormationMarker.objects.create(well=cls.well, name=name, depth_m=depth, order=index)
        cls.rig = RigSpec.objects.create(
            platform_name="RIG-U1", floor_height_m="7.62", capacity="1500", status="BOR", horsepower=750,
        )
        l1 = ActivityCategoryL1.objects.create(name="L1")
        l2 = ActivityCategoryL2.objects.create(parent=l1, name="L2")
        cls.activity = DrillingActivity.objects.create(
            category_l2=l2, description="Act", default_hours=8, phase_type=PhaseType.DRILLING,
        )
        cls.holes = {
            size: HoleSection.objects.create(size_inch=size, label=f'{size}"', order=int(float(size) * 10))
            for size in ("36", "26", "20", "17.5", "12.25", "8.5", "6")
        }
        cls.muds = {name: MudType.objects.create(name=name) for name in ("Gel Water", "KCL Polimer", "HPWBM")}

        proposal = Proposal.objects.create(
            well=cls.well, rig=cls.rig, created_by=cls.engineer, mob_days=0,
            dollar_rate=16500, date_input=date(2026, 2, 23), spud_date=date(2026, 11, 2),
        )
        cls.proposal = proposal
        for index, row in enumerate(CASING):
            hole, od, weight, id_, depth, tol, mud, sgf, sgt, rop, ctype, thread, rng = row
            CasingSection.objects.create(
                proposal=proposal, order=index + 1, hole_section=cls.holes[hole],
                od_csg=od, weight_lbs_ft=weight, id_csg=id_, depth_m=depth, top_of_liner_m=tol,
                mud_type=cls.muds.get(mud), sg_from=sgf, sg_to=sgt, drilling_rate_m_per_day=rop,
                casing_type=ctype, thread=thread, range_spec=rng,
            )
        for order, (_, kind, _) in zip((0, 8, 9), (PACKAGES[0], PACKAGES[4], PACKAGES[5])):
            CasingSection.objects.create(
                proposal=proposal, order=order, section_kind=kind, hole_section=None,
                is_completion=kind == SectionKind.COMPLETION,
            )
        for order, (od, id_, weight, avg, depth) in enumerate([
            ("3.5", "3.5", "9.3", "9.5", None),
            ("2.875", "2.875", "6.5", "9.5", None),
            ("2.375", "2.375", "4.6", "9.5", "1639"),
        ]):
            TubingItem.objects.create(
                proposal=proposal, order=order, od_inch=od, id_inch=id_, weight_lbs_ft=weight,
                avg_length_m=avg, depth_md=depth,
            )
        for order, (label, length) in enumerate([("R-1", "8.25"), ("R-2", "9.5"), ("R-3", "11.5"), ("SP", "6")]):
            TubeLengthRange.objects.create(proposal=proposal, label=label, avg_length_m=length)
        for order, (name, value, unit) in enumerate([
            ("LENGTH PER STAND", "28.5", "MTR"),
            ("RATE FOR RIH/POOH BHA & TBG", "7", "MIN/STDS"),
            ("RATE FOR RUNNING CASING", "12", "MIN/JTS"),
            ("RATE FOR STAND-UP", "10", "MIN/STDS"),
            ("LENGTH PER JOINT", "9.5", "MTR/JTS"),
        ]):
            OperationalRate.objects.create(proposal=proposal, order=order, rate_name=name, value=value, unit=unit)
        CompletionSpec.objects.create(
            proposal=proposal, salt_type="CaCl2", sg="1.2", yield_value="101.799", packaging_kg_per_sax="50",
        )

    def apply_packages(self):
        """Attach each selected package (template + matching activities) to its section."""
        sections = list(self.proposal.casing_sections.order_by("order", "pk"))
        phase_sections = {sections[0].section_kind: sections[0],
                          sections[-2].section_kind: sections[-2],
                          sections[-1].section_kind: sections[-1]}
        for index, (name, kind, hole) in enumerate(PACKAGES):
            template = SectionTemplate.objects.create(
                name=name, phase_kind=kind, order=index,
                hole_section=self.holes[hole] if hole else None,
            )
            SectionTemplateItem.objects.create(template=template, order=0, activity=self.activity, default_hours=8)
            section = phase_sections.get(kind) or next(
                s for s in sections if s.hole_section_id == self.holes[hole].pk
            )
            apply_template_to_section(section, template, replace=True)


class TestWorkerGuards(SimpleTestCase):
    """Pure helpers behind the worker's post-recalc checks (audit W2/W7/D1)."""

    def test_package_rows_span_to_next_package(self):
        names = ["FREETEXT", "PRESPUD PREPARATION", None, "Moving", None, None]
        self.assertEqual(_package_rows(names, "PRESPUD PREPARATION"), (1, 2))
        self.assertEqual(_package_rows(names, "Moving"), (3, 5))

    def test_errors_counted_in_any_range_shape(self):
        na = -2146826246  # what COM returns for #N/A
        self.assertEqual(_errors(na), 1)  # single cell comes back as a scalar
        self.assertEqual(_errors((192.0,)), 0)  # one row: flat tuple
        self.assertEqual(_errors(((192.0,), (na,), ("",))), 1)
        self.assertEqual(_errors(((0.0,), (None,))), 0)


class TestPlan(ReferenceFixtureMixin, TestCase):

    def test_plan_maps_every_workbook_input(self):
        self.apply_packages()
        plan = build_export_plan(self.proposal, "t.xlsx", "o.xlsx")
        cells = _cells(plan)
        self.assertEqual(plan["packages"], PACKAGE_NAMES)
        self.assertEqual(plan["require_positive"], ["F29", "F30"])  # drilling + completion packages
        self.assertEqual(plan["template"], "t.xlsx")
        identity = {key: cell["value"] for key, cell in cells.items()}
        self.assertEqual(identity["F13"], "CLUSTER TST-Z9")
        self.assertEqual(identity["F14"], "TST-Z9")
        self.assertEqual(identity["F5"], "INDONESIA")
        self.assertEqual(identity["F6"], "ASSET 3")
        self.assertEqual(identity["F10"], "DRILLING AND COMPLETION")
        self.assertEqual(identity["F12"], "DEVELOPMENT")
        self.assertEqual(identity["F60"], 16500.0)
        self.assertEqual(identity["F74"], 0.0)
        self.assertNotIn("F75", identity)  # "INTERVAL TOTAL PERFO" is not demob_days
        self.assertEqual(identity["F54"], "RIG-U1")
        self.assertEqual(identity["F56"], 750.0)  # numeric text keeps number kind
        self.assertEqual(identity["F59"], 1500.0)  # F56 HP / F59 capacity, as in the workbook labels
        self.assertEqual(identity["I62"], "CaCl2")
        self.assertEqual(identity["I65"], 50.0)
        self.assertEqual(identity["L39"], "HPWBM")
        self.assertEqual(identity["T46"], "LENGTH PER STAND")
        self.assertEqual(identity["W50"], 9.5)
        self.assertEqual(identity["P49"], "SP")
        self.assertEqual(identity["Q49"], 6.0)
        self.assertEqual(identity["I51"], 9.5)
        self.assertEqual(identity["F9"], "2026-02-23")
        self.assertEqual(identity["F68"], "2026-11-02")
        self.assertEqual(identity["F43"], "Completion")
        self.assertEqual(cells["F9"]["kind"], "date")
        self.assertEqual(cells["F19"]["kind"], "number")  # numeric in the workbook
        # casing rows: ROP goes to column S (column Q holds formulas)
        self.assertEqual(identity["S39"], 200.0)
        self.assertEqual(identity["S36"], 93.0)
        self.assertEqual(identity["J41"], 1639.0)
        self.assertEqual(identity["K41"], 1117.0)
        self.assertEqual(identity["F42"], 6.0)
        # formula cells (days, pounder, title, tubing depth, rate unit, overlap liner) stay formulas
        for formula_cell in ("Q39", "P39", "R39", "U39", "X39", "F24", "F25", "J49", "X50"):
            self.assertNotIn(formula_cell, cells, formula_cell)
        # unused slots are cleared so reference data never leaks
        for cleared in ("L49", "M53", "H36", "M64", "Q73"):
            self.assertIsNone(cells[cleared]["value"], cleared)
        slots = _cells(plan, "Tab 3.0")
        self.assertEqual([slots[f"AJ{r}"]["value"] for r in range(4, 16)], PACKAGE_NAMES + [None] * 6)

    def test_plan_never_writes_models(self):
        self.apply_packages()
        with mock.patch.object(Proposal, "save", side_effect=AssertionError("save called")), \
             mock.patch.object(CasingSection, "save", side_effect=AssertionError("save called")), \
             mock.patch.object(Well, "save", side_effect=AssertionError("save called")):
            build_export_plan(self.proposal, "t.xlsx", "o.xlsx")

    def test_section_with_activities_but_no_package_blocks_export(self):
        section = self.proposal.casing_sections.get(order=5)
        ProposalActivity.objects.create(casing_section=section, activity=self.activity, order=0, hours_override=8)
        with self.assertRaisesRegex(ExcelExportError, "belum memiliki paket"):
            build_export_plan(self.proposal, "t.xlsx", "o.xlsx")

    def test_activities_differing_from_package_block_export(self):
        self.apply_packages()
        section = self.proposal.casing_sections.get(order=5)
        ProposalActivity.objects.create(casing_section=section, activity=self.activity, order=1, hours_override=8)
        with self.assertRaisesRegex(ExcelExportError, "berbeda dari paket"):
            build_export_plan(self.proposal, "t.xlsx", "o.xlsx")

    def test_adjusting_hours_or_changed_override_block_export(self):
        self.apply_packages()
        activity = ProposalActivity.objects.get(casing_section__order=5)
        activity.adjusting_hours = D("2")
        activity.save()
        with self.assertRaisesRegex(ExcelExportError, "berbeda dari paket"):
            build_export_plan(self.proposal, "t.xlsx", "o.xlsx")
        activity.adjusting_hours = 0
        activity.hours_override = D("9")
        activity.save()
        with self.assertRaisesRegex(ExcelExportError, "berbeda dari paket"):
            build_export_plan(self.proposal, "t.xlsx", "o.xlsx")

    def test_package_kind_or_hole_mismatch_blocks_export(self):
        self.apply_packages()
        template = SectionTemplate.objects.get(name=PACKAGES[1][0])
        template.phase_kind = SectionKind.COMPLETION
        template.save()
        with self.assertRaisesRegex(ExcelExportError, "tidak sesuai jenis"):
            build_export_plan(self.proposal, "t.xlsx", "o.xlsx")
        template.phase_kind = SectionKind.DRILLING
        template.hole_section = self.holes["36"]
        template.save()
        with self.assertRaisesRegex(ExcelExportError, "tidak sesuai ukuran"):
            build_export_plan(self.proposal, "t.xlsx", "o.xlsx")

    def test_too_many_drilling_rows_blocks_export(self):
        for order in range(10, 17):
            CasingSection.objects.create(proposal=self.proposal, order=order, hole_section=self.holes["6"])
        with self.assertRaisesRegex(ExcelExportError, "7 baris casing"):
            build_export_plan(self.proposal, "t.xlsx", "o.xlsx")

    def test_clone_keeps_package_provenance(self):
        self.apply_packages()
        CoringInterval.objects.create(completion_spec=self.proposal.completion_spec, order=0, depth_from_m=D("1500"))
        self.proposal.status = ProposalStatus.TEMPLATE
        self.proposal.save()
        clone = self.proposal.clone_from_template(self.engineer, self.well)
        plan = build_export_plan(clone, "t.xlsx", "o.xlsx")
        self.assertEqual(plan["packages"], PACKAGE_NAMES)
        # Export inputs the clone must carry (else the workbook cells are blanked).
        self.assertEqual(clone.tube_length_ranges.count(), self.proposal.tube_length_ranges.count())
        self.assertEqual((clone.completion_spec.coring_intervals.count(), clone.completion_spec.salt_type), (1, "CaCl2"))
        self.assertNotEqual(clone.completion_spec.pk, CompletionSpec.objects.get(proposal_id=self.proposal.pk).pk)


class TestValidateWorkbook(SimpleTestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.source = Path(self.tmp.name) / "src.xlsx"
        _write_zip(self.source, ZIP_PARTS)

    def _result(self, **overrides):
        parts = {k: v for k, v in {**ZIP_PARTS, **overrides}.items() if v is not None}
        path = Path(self.tmp.name) / "out.xlsx"
        _write_zip(path, parts)
        return path

    def test_identical_structure_passes(self):
        validate_workbook(self.source, self._result())

    def test_missing_chart_or_external_link_is_rejected(self):
        with self.assertRaisesRegex(ExcelExportError, "xl/charts/"):
            validate_workbook(self.source, self._result(**{"xl/charts/chart1.xml": None}))
        with self.assertRaisesRegex(ExcelExportError, "xl/externalLinks/"):
            validate_workbook(self.source, self._result(**{"xl/externalLinks/externalLink1.xml": None}))

    def test_broken_xml_print_area_validation_and_formulas_are_rejected(self):
        with self.assertRaisesRegex(ExcelExportError, "XML tidak valid"):
            validate_workbook(self.source, self._result(**{"xl/charts/chart1.xml": b"<chartSpace>"}))
        with self.assertRaisesRegex(ExcelExportError, "print area"):
            validate_workbook(self.source, self._result(**{"xl/workbook.xml": b"<workbook/>"}))
        with self.assertRaisesRegex(ExcelExportError, "Data validation"):
            validate_workbook(self.source, self._result(
                **{"xl/worksheets/sheet1.xml": b'<worksheet><c r="B1"><f>SUM(1)</f></c></worksheet>'}))
        with self.assertRaisesRegex(ExcelExportError, "Formula"):
            validate_workbook(self.source, self._result(
                **{"xl/worksheets/sheet1.xml": ZIP_PARTS["xl/worksheets/sheet1.xml"]
                   .replace(b'<c r="B3"><f>A1</f></c>', b"")}))


@unittest.skipIf(os.name != "nt", "Windows file locking")
class TestExportLock(SimpleTestCase):

    def test_second_export_is_rejected_while_locked(self):
        with tempfile.TemporaryDirectory() as directory:
            with _export_lock(directory):
                with self.assertRaisesRegex(ExcelExportError, "sedang berjalan"):
                    with _export_lock(directory):
                        pass
            with _export_lock(directory):  # released again
                pass


class TestExportEndpoint(ReferenceFixtureMixin, TestCase):

    def _url(self):
        return reverse("proposals:export_excel", args=[self.proposal.pk])

    def test_login_required(self):
        response = self.client.get(self._url())
        self.assertEqual(response.status_code, 302)
        self.assertIn("login", response["Location"])

    def test_approved_owner_can_download_and_sees_buttons(self):
        self.proposal.status = ProposalStatus.APPROVED
        self.proposal.save()
        self.client.force_login(self.engineer)
        with mock.patch("proposals.views.export_proposal_to_excel", return_value=b"PK\x03\x04xlsx") as run:
            response = self.client.get(self._url())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"PK\x03\x04xlsx", b"".join(response.streaming_content))
        self.assertIn("spreadsheetml", response["Content-Type"])
        self.assertIn("attachment", response["Content-Disposition"])
        self.assertIn("DrillTime_TST-A1 - TST-Z9.xlsx", response["Content-Disposition"])
        run.assert_called_once_with(self.proposal)
        page = self.client.get(reverse("proposals:detail", args=[self.proposal.pk]))
        self.assertContains(page, "Export Excel")
        self.assertContains(page, "Edit Umum")

    def test_other_engineer_is_forbidden(self):
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(self._url()).status_code, 403)

    def test_export_error_redirects_with_message(self):
        self.client.force_login(self.engineer)
        with mock.patch("proposals.views.export_proposal_to_excel",
                        side_effect=ExcelExportError("Paket tidak tersedia")):
            response = self.client.get(self._url(), follow=True)
        self.assertRedirects(response, reverse("proposals:detail", args=[self.proposal.pk]))
        self.assertContains(response, "Paket tidak tersedia")


class TestGoldenWorkbook(ReferenceFixtureMixin, TestCase):
    """Real Excel COM: the export must reproduce the reference workbook totals."""

    def setUp(self):
        if not _excel_available():
            self.skipTest("desktop Excel + reference workbook required")
        self.apply_packages()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_reference_totals_identity_and_lossless_structure(self):
        from openpyxl import load_workbook

        fields = ("updated_at", "total_dryhole_days", "total_completion_days", "total_rig_days")
        before = Proposal.objects.filter(pk=self.proposal.pk).values(*fields).get()
        with override_export_dir(self.tmp.name):
            content = export_proposal_to_excel(self.proposal)
        self.assertEqual(Proposal.objects.filter(pk=self.proposal.pk).values(*fields).get(), before)

        path = Path(self.tmp.name) / "golden.xlsx"
        path.write_bytes(content)
        values = load_workbook(path, data_only=True, read_only=True)
        formulas = load_workbook(path, data_only=False, read_only=True)
        try:
            summary = _read_only_cells(values["A.Proposal"], 1, 80, 1, 30)
            for address, expected in REFERENCE_TOTALS.items():
                self.assertAlmostEqual(summary[address], expected, places=6, msg=address)
            self.assertEqual(summary["F13"], "CLUSTER TST-Z9")
            self.assertEqual(summary["F14"], "TST-Z9")
            self.assertEqual(summary["S39"], 200)
            self.assertEqual(summary["L46"], "Cisubuh")
            self.assertNotIn("BDA", str(summary["F13"]) + str(summary["F14"]))
            slots = _read_only_cells(values["Tab 3.0"], 4, 15, 36, 36)
            self.assertEqual([slots.get(f"AJ{r}") for r in range(4, 16)], PACKAGE_NAMES + [None] * 6)
            # Excel recalculated the original formulas; nothing was replaced by cached totals
            formula_cells = _read_only_cells(formulas["A.Proposal"], 24, 51, 6, 24)
            for address in ("F29", "F31", "Q39", "U39", "X39", "F24", "J49", "X46"):
                self.assertTrue(str(formula_cells[address]).startswith("="), address)
        finally:
            values.close()
            formulas.close()
        # K41 (TOL of the 7" liner, "=J40-70" in the template) is intentionally replaced by input
        validate_workbook(TEMPLATE, path, replaced_formulas=1)
        with zipfile.ZipFile(TEMPLATE) as source, zipfile.ZipFile(path) as result:
            for prefix in ("xl/charts/", "xl/externalLinks/"):
                self.assertEqual(sorted(n for n in source.namelist() if n.startswith(prefix)),
                                 sorted(n for n in result.namelist() if n.startswith(prefix)))
            self.assertNotIn(b'calcMode="manual"', result.read("xl/workbook.xml"))
            self.assertIn(b"_xlnm.Print_Area", result.read("xl/workbook.xml"))
        values.close()
        formulas.close()

    def test_package_with_jobs_missing_from_tab1_is_rejected(self):
        """P1 end to end: Tab 2.0's 36" package lists jobs that have no Tab 1.0
        duration (#N/A in Tab 2.0!R); the worker must refuse, not export short totals."""
        template = SectionTemplate.objects.create(
            name='DRILLING 36"_Vers.A2_Starting Depth', phase_kind=SectionKind.DRILLING, order=9,
            hole_section=self.holes["36"],
        )
        SectionTemplateItem.objects.create(template=template, order=0, activity=self.activity, default_hours=8)
        apply_template_to_section(self.proposal.casing_sections.get(hole_section=self.holes["36"]), template, replace=True)
        with override_export_dir(self.tmp.name), self.assertRaisesRegex(ExcelExportError, "Job tanpa durasi"):
            export_proposal_to_excel(self.proposal)


class override_export_dir(override_settings):
    def __init__(self, directory):
        super().__init__(EXCEL_EXPORT_TEMP_DIR=directory)


class TestImportCommand(TestCase):

    def test_import_backfills_section_templates(self):
        if not TEMPLATE.is_file():
            self.skipTest("reference workbook required")
        User.objects.create_superuser(username="admin", password="pass")
        call_command("import_drilltime_template", str(TEMPLATE), verbosity=0)
        self.assertEqual(SectionTemplate.objects.count(), 29)
        proposal = Proposal.objects.get(status=ProposalStatus.TEMPLATE)
        sections = list(proposal.casing_sections.order_by("order", "pk"))
        self.assertEqual(
            [(s.section_kind, s.section_template.name if s.section_template else None) for s in sections],
            [
                (SectionKind.PRE_SPUD, PACKAGE_NAMES[0]),
                (SectionKind.DRILLING, None), (SectionKind.DRILLING, None), (SectionKind.DRILLING, None),
                (SectionKind.DRILLING, PACKAGE_NAMES[1]), (SectionKind.DRILLING, PACKAGE_NAMES[2]),
                (SectionKind.DRILLING, PACKAGE_NAMES[3]), (SectionKind.DRILLING, None),
                (SectionKind.COMPLETION, PACKAGE_NAMES[4]),
                (SectionKind.RIG_RELEASE, PACKAGE_NAMES[5]),
            ],
        )
        plan = build_export_plan(proposal, "t.xlsx", "o.xlsx")
        self.assertEqual(plan["packages"], PACKAGE_NAMES)
        template = SectionTemplate.objects.get(name=PACKAGE_NAMES[1])
        self.assertGreater(template.items.count(), 10)
        self.assertEqual(
            list(template.items.values_list("activity_id", flat=True)),
            list(ProposalActivity.objects.filter(casing_section__section_template=template)
                 .order_by("order").values_list("activity_id", flat=True)),
        )
        # K4: a completion section's days are all completion_days, whatever the
        # master activities' phase_type (jobs are shared across Tab 2.0 packages).
        completion = sections[8]
        self.assertGreater(completion.total_days, 0)
        self.assertEqual(completion.completion_days, completion.total_days)
        self.assertEqual(completion.drilling_days, 0)
        # F56 = horsepower, F59 = capacity, F75 ("INTERVAL TOTAL PERFO") is not demob.
        self.assertEqual((proposal.rig.horsepower, proposal.rig.capacity), (750, "1500"))
        self.assertEqual(proposal.demob_days, 0)

        # Coring rows M/O/Q 64-73 (the exporter's cells) -> CoringInterval.
        from proposals.management.commands.import_drilltime_template import Command

        class _Sheet:
            def __init__(self, rows):
                self.rows = rows

            def iter_rows(self, min_row, max_row, values_only=True):
                for r in range(min_row, max_row + 1):
                    yield self.rows.get(r, ())

        row = lambda cells: [cells.get(c) for c in range(17)]  # noqa: E731
        cmd = Command()
        cmd.stdout = io.StringIO()
        cmd.wb = {"A.Proposal": _Sheet({64: row({12: 1500, 14: 30, 16: "8.5"}), 66: row({12: 1600})})}
        cmd._import_completion_spec(proposal)
        self.assertEqual(
            list(proposal.completion_spec.coring_intervals.values_list("order", "depth_from_m", "coring_mtrg_m", "oh_section_inch")),
            [(0, D("1500"), D("30"), D("8.5")), (1, D("1600"), None, None)],
        )

    def test_master_import_reads_rig_like_template_import(self):
        """Both importers share the rig row (update_or_create on platform_name):
        master import must read the same F56/F57/F59 and never wipe capacity."""
        from openpyxl import Workbook

        from masterdata.management.commands.import_drilltime_master import Command as MasterCommand

        wb = Workbook()
        ws = wb.active
        ws.title = "A.Proposal"
        labels = [("PLATFORM", "PDSI #04.3"), ("TINGGI RIG FLOOR", 7.62), ("TARIF HORSE POWER", 750),
                  ("STATUS RIG", "BOR"), ("KAPASITAS RIG", 1500)]
        for row, (label, value) in enumerate(labels, start=54):
            ws.cell(row=row, column=2, value=label)
            ws.cell(row=row, column=6, value=value)
        rig = RigSpec.objects.create(platform_name="PDSI #04.3", capacity="keep me")
        cmd = MasterCommand()
        cmd._import_rig(wb)
        rig.refresh_from_db()
        self.assertEqual(
            (rig.horsepower, rig.capacity, rig.status, rig.floor_height_m), (750, "1500", "BOR", D("7.62"))
        )
        ws.cell(row=58, column=2, value="")  # no KAPASITAS label on this sheet
        ws.cell(row=58, column=6, value=None)
        cmd._import_rig(wb)
        rig.refresh_from_db()
        self.assertEqual(rig.capacity, "1500")  # untouched, not reset to ""
