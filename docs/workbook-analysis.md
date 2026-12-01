# Analisis Workbook DrillTime — BDA-G3 Cluster BDA-D1

> Dokumen ini merangkum hasil reverse-engineering workbook Excel
> `DrillTime_ BDA-G3 - Cluster BDA-D1.xlsx` yang dipakai Drilling Engineer
> PT. Pertamina EP untuk menyusun Drilling Proposal.
>
> **1 file Excel = 1 proposal (1 well)**

---

## Daftar Sheet

| # | Sheet | Rows × Cols | Fungsi |
|---|-------|-------------|--------|
| 1 | A.Proposal | 247 × 49 | Form utama — first input & last output |
| 2 | Tab 1.0 | 2246 × 140 | Activity library (living calculation) |
| 3 | Tab 2.0 | 619 × 53 | Resep / variant library per section |
| 4 | Tab 3.0 | 1732 × 121 | Sequencer — susun paket & hitung kumulatif |
| 5 | Chart | 278 × 115 | Summary per sub-section + visualization |
| 6 | Chart (WO MIRURD) | 278 × 115 | Chart alternatif tanpa Moving/RigUp/RigDown |
| 7 | Auto Profile | 134 × 46 | Well trajectory diagram |
| 8 | Name MGR | 500 × 25 | Config center — dropdowns & operational rates |
| 9 | ROP | 8 × 10 | Reference ROP historis (tidak dipakai formula) |
| 10 | NOTES | 15 × 3 | Internal notes (hidden) |

---

## Flow Kerja Engineer (Urutan)

```
STEP 1: A.Proposal (INPUT sel biru)
    │   Engineer isi: casing table, well data, rig spec, rates
    │
    ▼ VLOOKUP (depth, ROP, OD, weight)
STEP 2: Tab 1.0 (LIVING CALCULATION)
    │   Hours otomatis dihitung dari data A.Proposal
    │   Engineer hanya isi: Adjusting hours (col Y)
    │
    ▼ Dropdown source + hours lookup
STEP 3: Tab 2.0 (RESEP LIBRARY)
    │   Engineer bikin variant-variant section + pilih activities
    │
    ▼ Engineer pilih & susun variant
STEP 4: Tab 3.0 (SEQUENCER)
    │   Engineer susun urutan paket di col AJ
    │   Sistem expand activities + hitung kumulatif
    │
    ▼ VLOOKUP days per sub-section
STEP 5: Chart (SUMMARY)
    │   Fully automatic — per sub-section totals
    │
    ▼ OFFSET/MATCH
STEP 6: A.Proposal (OUTPUT)
        Drilling days, Rig Days, dates — semua otomatis
```

---

## Detail Per Sheet

### 1. A.Proposal

**Fungsi**: Form utama proposal — alpha dan omega. Engineer mulai input di sini,
dan hasil akhir juga ditampilkan di sini.

#### Input (Sel Biru)

| Area | Fields |
|------|--------|
| General Data | Operator, Contract Area, Date Input, Project Type, Well Type, Well Name, Location, Field, Basin, Elevasi, Main Target, Coordinates |
| Casing & Drilling Spec | KOP, Inclination, Azimuth |
| Casing Table (rows 36-43) | Open Hole size, OD CSG, Weight, ID, Depth, TOL, Mud Type, SG From, SG To, Drilling Rate (m/days), Casing Properties (Type, Pounder, Thread, Range) |
| Tubing Spec | OD, ID, Weight, Avg Length, Depth |
| Formation Markers | Nama formasi + depth |
| Tube Length Ranges | R-1, R-2, R-3, SP values |
| Operational Rates | Length/stand, RIH/POOH rate, Running casing rate, Stand-up rate, Length/joint |
| Rig Spec | Platform, Floor Height, HP, Status, Jarak Moving, Kapasitas, Kurs Dollar |
| Completion Spec | Jenis Garam, SG CF, Packaging, Coring intervals |
| Additional Info | Spud Date, MOB/DEMOB Days, Interval Total Perfo |

#### Output (Otomatis)

| Field | Formula | Contoh |
|-------|---------|--------|
| Overlap Liner 7" | = Depth csg sebelumnya − TOL liner 7" | 70 m |
| Dry Hole Based (days) | = SUM(R36:R42) | 28.2 |
| Completion Based (days) | = SUM(R43) | 14.4 |
| Rig Days | = MAX(Chart!CA) − MAX(Chart!BZ) + SUM(F29:J30) | 64.7 |
| Drilling days per section | = OFFSET(Chart!BQ211, MATCH(hole, BQ212:232), 8) | 4.2, 4.6, 7.7 |
| Non-drilling days per section | = OFFSET(Chart!BQ211, MATCH(hole, BQ212:232)+1, 8) | 4.7, 5.4, 1.7 |
| Total per section | = Drilling + Non-drilling | 8.9, 10.0, 9.4 |
| Completion Date | = Spud Date + Dry Hole Days | 30 Nov 2026 |
| Placed Into Service | = Spud Date + Rig Days + 90 | 14 Mar 2027 |
| Closed Out Date | = Placed Into Service + 60 | 13 Mei 2027 |
| Casing Title | = TEXT formula (OD, Type, Weight, Thread, Range, Depth) | "13 3/8'' Csg, K-55, 54,5 ppf, BTC, R-3 at 734 mMD" |
| Yield per SG | = formula dari SG CF | 101.8 kg/m3 |

---

### 2. Tab 1.0 — Activity Library (Living Calculation)

**Fungsi**: Database aktivitas drilling. BUKAN static master — hours dihitung
otomatis dari data A.Proposal.

#### Struktur Hierarki

```
Level 1 (16 kategori): RIG UP/DOWN, MOVING, RIG RELEASE, DRILLING FORMATION & CEMENT,
                        CIRCULATING, BOP EQUIPMENT, WELLHEAD, POOH, PREPARATION,
                        RIH BIT, RIH CASING, CEMENTING JOB, RUN LOGGING, TRIP,
                        STAND UP, OTHERS

Level 2 (activity): "Rig Move Rig 1500 HP 50 KM + Moving Malam"
                    "Drilling Formation from Prev Shoe to Csg Point"

Level 3 (sub-activity per hole section):
    "Drilling Formation 17½" to 734 m, ROP 200 m/days"
    "Drilling Formation 12¼" to 1187 m, ROP 200 m/days"
```

#### Kolom Penting

| Kolom | Status | Isi |
|-------|--------|-----|
| D | Otomatis | L1 number (1, 2, 3...) |
| E | Static | L1 name |
| F | Otomatis | L2 number (101, 102, 201...) |
| G | Static | L2 activity description |
| H | Otomatis | L3 number (40101, 40102...) |
| I | **Otomatis (formula)** | L3 description = `"Drilling Formation "&TEXT(P,"# #/#")&"" to "&T&" m, ROP "&V&" m/days"` |
| N | Static | Code ("1b", "2b") |
| P | Input | Hole section (36, 26, 17.5, 12.25, 8.5) |
| Q-V | **Otomatis** | Data Reference = VLOOKUP dari A.Proposal casing table |
| X | **Otomatis (formula)** | Hours STD = `(depth - prev_depth) / ROP × 24` |
| Y | **Input** | Hours ADJUSTING (tambahan waktu manual) |
| Z | **Otomatis** | Hours TOTAL = STD + ADJUSTING (rounded) |

#### Formula Hours STD (col X)

```excel
=IFERROR((T_current - T_previous) / V_current * 24, "")
```

Dimana:
- T = Depth (dari VLOOKUP ke A.Proposal)
- V = Drilling Rate / ROP (dari VLOOKUP ke A.Proposal)
- Hasil = interval / ROP × 24 = hours

Variant khusus (drilling to KOP):
```excel
=IFERROR(IF(AND(KOP < depth_current, KOP > depth_prev, depth_current > 0),
  (KOP - depth_prev) / ROP * 24, ""), "")
```

---

### 3. Tab 2.0 — Resep / Variant Library

**Fungsi**: Engineer menyusun "resep" — kumpulan variant section dengan
activities-nya. Satu hole section bisa punya banyak variant.

#### Input (Engineer)

| Kolom | Type | Isi |
|-------|------|-----|
| C | Dropdown | Hole section: "Pre Spud", "26", "17 1/2", "12 1/4", "8 1/2", "Rig Release", "Completion" |
| D | Freetext | Type name: "DRILLING 17-1/2"_Vers.A2/AFTER ENDU TEST" |
| E | Dropdown | Category L1 (dari Name MGR) |
| F | Dropdown | Activity name (dari Tab 1.0 col G) |
| H | Input | OH Section number (36, 26, 17.5...) |
| I-J | Dropdown | Sub category: DRILLING, NON DRILLING, COMPLETION, PreSPUD, RIG RELEASE |

#### Output (Otomatis)

| Kolom | Formula |
|-------|---------|
| M (Category #3) | = INDEX-MATCH ke Tab 1.0 (L3 description) |
| Q (Code) | = VLOOKUP ke Tab 1.0 |
| R (Hours) | = INDEX-MATCH ke Tab 1.0 col Z (total hours) |
| S (Days) | = R / 24 |
| T (Depth) | = dari Tab 1.0 |

#### Contoh Variant untuk Hole Section 26":

- `DRILLING 26"_Ver.A2_Starting Depth`
- `DRILLING 26"_Vers.A3_After Endu Test`
- `DRILLING 26"_Vers.A2_After 30in Drilled`

---

### 4. Tab 3.0 — Sequencer / Paket Assembly

**Fungsi**: Engineer menyusun urutan variant yang dipakai untuk proposal ini.
Sistem expand semua activities dan hitung waktu kumulatif.

#### Input

**Col AJ (rows 4+)** — satu-satunya input. Engineer susun variant berurutan:

```
AJ4 = "PRESPUD PREPARATION W/ ENDURANCE TEST"
AJ5 = "DRILLING 17-1/2"_Vers.A2/AFTER ENDU TEST"
AJ6 = "DRILLING 12-1/4"_Vers.A3/STD_NoLogging"
AJ7 = "DRILLING 8-1/2"_Vers.A3/STD_Logging"
AJ8 = "COMPLETION_Vers.A3/STD Liner"
AJ9 = "RIG RELEASE"
```

#### Kolom Kalkulasi

| Kolom | Header | Fungsi |
|-------|--------|--------|
| M | PILIH TRAYEK/SECTION | Copy dari AJ (variant name) |
| N | JUMLAH | Jumlah activities dalam variant (VLOOKUP Tab 2.0) |
| X | ORDER | Composite key per activity (sorted sequential) |
| Y | JOB DESCRIPTION | Activity name (VLOOKUP by key) |
| AL | NO | Activity sequence number |
| AM | WORK DESCRIPTION | = Y (activity name) |
| AN | CODE | VLOOKUP code dari Tab 2.0 |
| AO | HRS | Hours per activity (VLOOKUP Tab 2.0 col R) |
| AP | DAYS | Days per activity (VLOOKUP Tab 2.0 col S) |
| AQ | CUM. DRILL DAYS | Cumulative drilling days (excl PreSpud & Rig Release) |
| AR | CUM. RIG DAYS | Cumulative total rig days (semua section) |
| AS | DEPTH | Depth per activity |
| AT | SUB SECTION | Sub-section classifier |
| AU | CUM DAYS PER SUB SECTION | Total days per sub-section → output ke Chart |

#### Formula Kunci

**AQ (Cum Drilling Days):**
```excel
=SUMIFS($AP$7:AP, $AL$7:AL, ">0", $AT$7:AT, "<>PreSpud", $AT$7:AT, "<>Rig Release")
```
→ Sum days, exclude PreSpud dan Rig Release

**AR (Cum Rig Days):**
```excel
=SUMIF($AL$7:AL, ">0", $AO$7:AO) / 24
```
→ Sum ALL hours / 24

---

### 5. Chart — Summary

**Fungsi**: Merangkum Tab 3.0 menjadi per sub-section summary. Sumber data
untuk A.Proposal rows 36-43.

#### Area Utama (rows 211-232)

| Kolom | Isi |
|-------|-----|
| BP | Row number (1, 2, 3...) |
| BQ | Hole section name ("Pre Spud", "17 1/2", "12 1/4", "8 1/2", "Completion", "Rig Release") |
| BR | Section type (Pre Spud / DRILLING / COMPLETION / Rig Release) |
| BW | Sub-section classifier (PreSPUD / DRILLING / NON DRILLING / COMPLETION / RIG RELEASE) |
| BY | Days per sub-section (dari Tab 3.0 col AU) |
| BZ | Cumulative drilling days (excl Pre Spud & Rig Release) |
| CA | Cumulative total days (semua) |

#### Calculated Values (proposal ini)

| Row | Hole | Type | Sub Sect | Days | Cum Drill | Cum Total |
|-----|------|------|----------|-----:|----------:|----------:|
| 212 | Pre Spud | Pre Spud | PreSPUD | 8.0 | - | 8.0 |
| 213 | Pre Spud | Pre Spud | PreSPUD | 6.0 | - | 14.0 |
| 214 | Pre Spud | Pre Spud | PreSPUD | 1.0 | - | 15.0 |
| 215 | Pre Spud | Pre Spud | PreSPUD | 3.0 | - | 18.0 |
| 216 | 17 1/2 | DRILLING | DRILLING | 4.2 | 4.2 | 22.2 |
| 217 | 17 1/2 | DRILLING | NON DRILLING | 4.7 | 8.9 | 26.9 |
| 218 | 12 1/4 | DRILLING | DRILLING | 4.6 | 13.5 | 31.5 |
| 219 | 12 1/4 | DRILLING | NON DRILLING | 5.4 | 18.9 | 36.9 |
| 220 | 8 1/2 | DRILLING | DRILLING | 7.7 | 26.6 | 44.6 |
| 221 | 8 1/2 | DRILLING | NON DRILLING | 1.7 | 28.3 | 46.3 |
| 222 | Completion | COMPLETION | COMPLETION | 14.4 | 42.7 | 60.7 |
| 223 | Rig Release | Rig Release | RIG RELEASE | 4.0 | - | 64.7 |

#### Pola Per Hole Section

- Setiap drilling hole section → **2 rows** (DRILLING + NON DRILLING)
- Pre Spud → multiple rows (per sub-section variant)
- Completion → 1 row
- Rig Release → 1 row

#### Formula A.Proposal Menarik Data

```excel
' Drilling days untuk hole section X:
P = OFFSET(Chart!$BQ$211, MATCH(X, Chart!$BQ$212:$BQ$232, 0), 8)

' Non-drilling days:
Q = OFFSET(Chart!$BQ$211, MATCH(X, Chart!$BQ$212:$BQ$232, 0)+1, 8)

' Rig Days:
= MAX(CA212:CA232) - MAX(BZ212:BZ232) + SUM(F29:J30)
= 64.7 - 42.7 + 42.6 ≈ 64.7 days
```

---

### 6. Name MGR — Config Center

**Fungsi**: Pusat konfigurasi — dropdown lists dan operational rates.

| Section | Rows | Content |
|---------|------|---------|
| KOP & Liner | 5-13 | KOP=100m, TOL 7"=1117m, Overlap 7"=70m |
| POOH & RIH Rate | 16-20 | Length/stand=28.5m, RIH/POOH=7 min/std, Running casing=12 min/jts, Stand-up=10 min/std, Length/joint=9.5m |
| Trayek Bor | 27-39 | Hole sections sorted (dropdown source) |
| Category L1 | 44-68 | 16 kategori (dropdown source Tab 2.0) |
| Sub Section | 73-97 | DRILLING, NON DRILLING, COMPLETION #1/#2/#3, PreSPUD, RIG RELEASE |
| Codes | 101+ | Lookup codes untuk Tab 3.0 |

---

## Rig Days Formula — Breakdown

```
Rig Days = MAX(Chart!CA) - MAX(Chart!BZ) + SUM(F29:J30)

Dimana:
  MAX(CA) = 64.7  (total cumulative, termasuk Pre Spud + Rig Release)
  MAX(BZ) = 42.7  (cumulative drilling only, excl Pre Spud & Rig Release)
  SUM(F29:J30) = 28.2 + 14.4 = 42.6  (dry hole + completion days)

Breakdown:
  64.7 - 42.7 = 22.0  (Pre Spud 18.0 + Rig Release 4.0)
  + 42.6              (Dry Hole 28.2 + Completion 14.4)
  = 64.6 ≈ 64.7      (rounding)

Simplified:
  Rig Days = Pre Spud + Drilling Sections + Completion + Rig Release
           = SUM(all section days)        (F74 "MOB / DEMOB DAYS": header-only, not in F31; F75 "INTERVAL TOTAL PERFO" ≠ demob)
```

---

## Implikasi untuk Web App

### Masalah Fundamental dengan Approach Saat Ini

1. **Tab 1.0 bukan static master** — hours dihitung dari formula `(depth-prev)/ROP×24`.
   Import sekali sebagai fixed `DrillingActivity.default_hours` salah untuk
   activities yang bergantung pada depth/ROP proposal.

2. **Tab 2.0 = variant library** — satu hole section punya banyak "resep".
   Model `CasingSection` + `ProposalActivity` saat ini tidak capture konsep
   "variant/template section" yang bisa dipilih.

3. **Tab 3.0 = sequencer** — engineer menyusun urutan paket.
   Web app perlu fitur "pilih template section" per casing section.

4. **Pre Spud & Rig Release** — ini section terpisah dengan drilling time sendiri.
   Harus dimodelkan sebagai `CasingSection` (atau model terpisah) agar
   total rig days benar.

### Yang Perlu Diubah

| Aspek | Saat Ini | Seharusnya |
|-------|----------|------------|
| Activity hours | Static (dari import) | Calculated: `(depth-prev)/ROP×24` + adjusting |
| Section variants | Tidak ada | `SectionTemplate` dengan preset activities |
| Pre Spud / Rig Release | Tidak dimodelkan | Section terpisah dengan activities |
| Sequencing | Implicit (by order) | Explicit variant selection per section |
| Adjusting hours | Tidak ada | Override field per activity |
