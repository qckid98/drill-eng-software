# Drilling Proposal — Web Application

> Aplikasi web Django untuk menggantikan workbook Excel `DrillTime_ BDA-G3 - Cluster BDA-D1.xlsx`
> yang dipakai oleh Drilling Engineer PT. Pertamina EP untuk menyusun Drilling Proposal.

**Form**: `DEP/Form/DE/01/DT` v2.4/2017 | **Stack**: Django 6.0 + HTMX + Chart.js | **Python**: 3.12+

---

## Fitur Utama

| Modul | Deskripsi |
|-------|-----------|
| Proposal Wizard | Input well data → casing design → activities → tubing → review & submit |
| Drilling Time Engine | Kalkulasi otomatis hours/days per activity (formula-based, meniru Excel) |
| Section Templates | "Resep" aktivitas per section — pilih variant, auto-fill activities |
| Approval Workflow | Draft → Submitted → Under Review → Approved / Rejected + audit trail |
| AFE (Phase 2) | Authorization For Expenditure — 58 line items, auto-calculated dari proposal |
| Dashboard & Inbox | Per-role view: Engineer, Supervisor, Management |
| Visualisasi | Chart.js — breakdown drilling vs non-drilling per hole section |

### Role-Based Access

| Role | Akses |
|------|-------|
| Engineer | Buat & edit proposal, submit, buat AFE |
| Supervisor | Review & forward proposal/AFE ke management |
| Management | Approve / reject proposal/AFE |
| Admin | Full access + Django admin |

---

## Arsitektur Kalkulasi

Meniru flow workbook Excel secara presisi:

```
 Excel Workbook                         Web Application
┌──────────────────────┐               ┌──────────────────────────────────┐
│ A.Proposal (input)   │       →       │ CasingSection (depth, ROP)       │
│ Tab 1.0 (hours calc) │       →       │ DrillingActivity.hours_calc_method│
│ Tab 2.0 (resep)      │       →       │ SectionTemplate + Items          │
│ Tab 3.0 (sequencer)  │       →       │ ProposalActivity per Section     │
│ Chart (summary)      │       →       │ calc.py: recalculate_proposal()  │
│ A.Proposal (output)  │       →       │ Proposal.total_rig_days          │
└──────────────────────┘               └──────────────────────────────────┘
```

### Hours Calculation

Hours are computed by the Excel workbook (`Tab 1.0!X` → rounded to 0.5 h in `Z` → `Tab 2.0!R`)
and stored as `ProposalActivity.hours_override` at import (`SectionTemplateItem.default_hours`).
Django only sums `effective_hours` = `hours_override`, else `default_hours` + `adjusting_hours`.
`DrillingActivity.hours_calc_method` (FIXED / INTERVAL_ROP / RATE_BASED / MANUAL) is a label only —
nothing in Django recomputes hours. Changing depth, ROP or operational rates in Django changes
the exported workbook, not the totals shown in the app.

### Rig Days Formula

```
Rig Days = Pre Spud + Drilling Sections + Completion + Rig Release
         = SUM(all CasingSection.total_days)        # Excel A.Proposal!F31
```

`mob_days` (Excel `F74` "MOB / DEMOB DAYS") is a header-only cell; Excel does not add it to `F31`.
`F75` ("INTERVAL TOTAL PERFO") is not demob — it is neither imported nor exported.

### Validasi vs Excel

| Metric | Excel | Web App | |
|--------|------:|--------:|-|
| Dry Hole Based | 28.2 days | 28.2 days | ✓ |
| Completion Based | 14.4 days | 14.4 days | ✓ |
| Rig Days | 64.7 days | 64.7 days | ✓ |
| Drilling Formation 17½" | 78.5 hrs | 78.48 hrs | ✓ |
| Drilling Formation 12¼" | 54.4 hrs | 54.36 hrs | ✓ |

---

## Struktur Project

```
drill-eng-software/
│
├── manage.py                       # Django CLI entry point
├── requirements.txt                # Django 6.0, openpyxl, django-htmx, psycopg2
│
├── drilltime_app/                  # Project config
│   ├── settings.py                 # DB, auth, security, logging
│   ├── urls.py                     # Root router → proposals, afe, accounts, admin
│   └── wsgi.py / asgi.py
│
├── accounts/                       # Authentication & authorization
│   ├── models.py                   # User (role: ENGINEER/SUPERVISOR/MANAGEMENT/ADMIN)
│   ├── urls.py                     # /accounts/login/, /accounts/logout/
│   └── templates/
│
├── wells/                          # Well metadata
│   └── models.py                   # Well, FormationMarker
│
├── masterdata/                     # Reference data (seeded from Excel)
│   ├── models.py                   # HoleSection, MudType, RopRate,
│   │                               # ActivityCategoryL1/L2, DrillingActivity,
│   │                               # HoursCalcMethod, SectionTemplate, RigSpec
│   └── management/commands/
│       └── import_drilltime_master.py
│
├── proposals/                      # Core proposal module
│   ├── models.py                   # Proposal, CasingSection (SectionKind),
│   │                               # ProposalActivity (adjusting/calculated_hours),
│   │                               # TubingItem, CompletionSpec, OperationalRate,
│   │                               # FormationMarker, ApprovalLog
│   ├── services/
│   │   ├── calc.py                 # Drilling time calculation engine
│   │   └── approval.py            # Approval state machine
│   ├── signals.py                  # Auto-recalc via post_save
│   ├── views.py / forms.py / urls.py
│   └── templates/
│
├── afe/                            # AFE module (Phase 2)
│   ├── models.py                   # AFE, AFETemplate, AFELine, RateCardItem
│   ├── services/calc.py            # AFE cost calculation
│   ├── signals.py
│   ├── views.py / forms.py / urls.py
│   └── management/commands/
│       └── import_afe_master.py
│
├── templates/base.html             # Base template (HTMX + Chart.js)
├── static/css/app.css              # Styles
│
└── docs/
    └── workbook-analysis.md        # Full Excel reverse-engineering (10 sheets)
```

---

## Setup

### Prerequisites

- Python 3.12+
- (Opsional) PostgreSQL untuk production

### Quick Start

```bash
# 1. Virtual environment
python -m venv .venv
.venv\Scripts\activate              # Windows
# source .venv/bin/activate         # Linux / macOS

# 2. Install dependencies
pip install -r requirements.txt

# 3. Database
python manage.py migrate

# 4. Superuser
python manage.py createsuperuser

# 5. Import master data
python manage.py import_drilltime_master "path/to/DrillTime_ BDA-G3 - Cluster BDA-D1.xlsx"

# 6. Run
python manage.py runserver
```

Buka http://127.0.0.1:8000/

### Environment Variables

| Variable | Default | Keterangan |
|----------|---------|------------|
| `DJANGO_DEBUG` | `0` | Set `1` untuk development |
| `DJANGO_SECRET_KEY` | — | Wajib di production |
| `DJANGO_ALLOWED_HOSTS` | `localhost,127.0.0.1` | Comma-separated |
| `DATABASE_URL` | SQLite | `postgres://user:pass@host:5432/dbname` |
| `DRILLTIME_EXCEL_TEMPLATE` | `DrillTime_ BDA-G3 - Cluster BDA-D1.xlsx` di root project | Workbook acuan untuk export |
| `EXCEL_EXPORT_TIMEOUT_SECONDS` | `120` | Batas waktu proses Excel per export |
| `EXCEL_EXPORT_TEMP_DIR` | system temp | Folder lock file + file sementara export |

---

## Import Master Data

### Drilling Time Master

```bash
python manage.py import_drilltime_master "path/to/DrillTime_.xlsx" [--dry-run]
```

| Sheet | Output | Jumlah |
|-------|--------|--------|
| ROP | HoleSection + RopRate | 4 + 4 |
| Tab 1.0 | ActivityCategoryL1 + L2 + DrillingActivity | 16 + 55 + 431 |
| A.Proposal | RigSpec | 1 |
| Name MGR | Well parameters | KOP, TOL, rates |

Activity breakdown: FIXED=201, INTERVAL_ROP=24, RATE_BASED=206

### AFE Master

```bash
python manage.py import_afe_master "path/to/AFE_.xlsx" [--dry-run] [--templates-only] [--rates-only]
```

Import: 58 AFETemplate + ~41 fallback rates + D.MATE rate items.

---

## URL Patterns

### Proposals

| URL | Fungsi |
|-----|--------|
| `/` | Redirect → dashboard |
| `/proposals/` | Dashboard |
| `/proposals/inbox/` | Approval inbox |
| `/proposals/new/` | Buat proposal baru |
| `/proposals/<pk>/` | Detail proposal |
| `/proposals/<pk>/export/excel/` | Download DrillTime.xlsx (desktop Excel) |
| `/proposals/<pk>/edit/general/` | Edit general data |
| `/proposals/<pk>/edit/casing/` | Edit casing design |
| `/proposals/<pk>/casing/<id>/activities/` | Manage activities |
| `/proposals/<pk>/casing/<id>/apply-template/` | Apply section template |

### AFE

| URL | Fungsi |
|-----|--------|
| `/afe/` | Dashboard AFE |
| `/afe/inbox/` | AFE approval inbox |
| `/afe/<pk>/` | Detail AFE (chart donut) |
| `/afe/<pk>/edit/` | Edit 58 line items |
| `/afe/create/<proposal_pk>/` | Buat AFE dari proposal |

---

## Modul AFE

Setelah proposal **APPROVED**, engineer buat AFE:

1. Sistem generate 58 baris otomatis dari rate card × data proposal.
2. Engineer edit override / contingency %.
3. Submit → Supervisor forward → Management approve/reject.

### AFE Calculation Methods

| Method | Rumus |
|--------|-------|
| `RIG_DAYS_RATE` | `total_rig_days × daily_rate` |
| `DHB_CB_SPLIT` | `dhb_days × rate + cb_days × rate` |
| `PER_METER_DEPTH` | `max_depth × rate/m` |
| `PER_CASING_WEIGHT` | `Σ(weight × interval) × rate/lb` |
| `LUMP_SUM` | Flat rate |
| `MANUAL` | Subtotal row |

**Grand total** = `tangible + intangible + (tangible + intangible) × contingency%`

---

## Testing Cepat

```python
# Django shell: python manage.py shell
from accounts.models import User, Role

User.objects.create_user(username="engineer1",  password="pass", role=Role.ENGINEER,   full_name="Engineer 1")
User.objects.create_user(username="supervisor1", password="pass", role=Role.SUPERVISOR, full_name="Supervisor 1")
User.objects.create_user(username="manager1",    password="pass", role=Role.MANAGEMENT, full_name="Manager 1")
```

**Flow**: Login engineer → buat proposal → submit → login supervisor → forward → login manager → approve.

### Export Excel DrillTime

Tombol **Export Excel** di halaman detail (termasuk proposal `APPROVED`, hak akses sama dengan detail).
Export **tidak mengubah database** dan tidak memanggil `recalculate_proposal()`.

- Hanya Windows + desktop Microsoft Excel (`pywin32`). Excel menjadi mesin formula: workbook acuan
  disalin, sel input di-patch via COM, `CalculateFullRebuild`, lalu disimpan — formula, chart,
  external link, data validation, dan print area dinamis tetap utuh (divalidasi ulang dari XML).
- Yang ditulis: identitas well/rig/tanggal, casing rows 36–43 (ROP di kolom S), tubing, markers,
  tube lengths, operational rates, completion, coring, dan nama paket terpilih di `Tab 3.0!AJ4:AJ15`.
  Sel formula (days, pounder, title, tubing depth, unit rate, overlap liner) tidak disentuh.
- Blokir export bila aktivitas section berbeda dari paket `SectionTemplate`-nya
  (`CasingSection.section_template`), termasuk aktivitas tanpa paket. Pesan error muncul di detail page.
- Setelah recalc, worker menolak hasil yang salah tanpa error Excel: job paket terpilih tanpa durasi
  (`Tab 2.0!R` error → tidak ada di Tab 1.0), rank sub-section `Tab 3.0!Z` > 21 (slot Chart), atau
  `F29`/`F30` = 0 padahal paket drilling/completion dipilih.
- Setelah import master/template, jalankan `python manage.py import_drilltime_template "DrillTime_*.xlsx"`
  untuk mengisi library paket (Tab 2.0 → `SectionTemplate`) dan provenance paket proposal template.

### Test Suite

```bash
set DJANGO_DEBUG=1 && python manage.py test
```

`proposals/tests/test_export.py` memuat golden test dengan Excel asli: export fixture BDA-G3 harus
menghasilkan `A.Proposal!F29:F31` = 28.2292 / 14.4375 / 64.6667 hari (di-skip bila Excel tidak tersedia).

---

## Dokumentasi

| Dokumen | Isi |
|---------|-----|
| [`docs/workbook-analysis.md`](docs/workbook-analysis.md) | Full reverse-engineering workbook Excel — 10 sheets, formula breakdown, input/output mapping |

---

## Roadmap

- [ ] Export PDF (WeasyPrint) — layout form DEP/Form/DE/01/DT
- [ ] Export AFE ke Excel BS19 template
- [ ] Auto Profile / well trajectory diagram
- [ ] SSO Pertamina
- [ ] Email notifikasi perubahan status
- [ ] Section template wizard (auto-fill dari SectionTemplate)
- [ ] Mirror E.COMP / C2-XX detail sheets
