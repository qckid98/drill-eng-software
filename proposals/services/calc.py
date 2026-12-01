"""
Drilling-time totals.

Excel is the source of truth for activity hours: the workbook computes every
job's hours from its inputs (Tab 1.0!X → Z → Tab 2.0!R) and the importer stores
that result as hours_override (via SectionTemplateItem.default_hours). This
module only sums those hours; it never recomputes them. Changing depth, ROP or
operational rates in Django changes the exported workbook, not the totals below.

Calculation flow (mirrors Excel):
1. Per ProposalActivity: hours = effective_hours
   (hours_override, else master default_hours) + adjusting_hours.

2. Per casing section:
      drilling_days      = Σ(hours of DRILLING activities)      / 24
      non_drilling_days  = Σ(hours of NON_DRILLING activities)  / 24
      completion_days    = Σ(hours of COMPLETION activities)    / 24
      total_days         = drilling + non_drilling + completion
      calculated_rate    = interval_length_m / drilling_days

3. Per proposal (matches Excel A.Proposal formulas):
     total_dryhole_days    = Σ total_days of non-completion sections
     total_completion_days = Σ total_days of completion sections
     total_rig_days        = SUM(all section days)

   Excel formula (A.Proposal F31):
     RIG DAYS = MAX(Chart!CA) − MAX(Chart!BZ) + SUM(F29:J30)
   which simplifies to: all_section_days (Pre Spud + drilling holes +
   Completion + Rig Release). F74/F75 (mob/demob) are header-only cells with
   no formula consumers, so they are NOT added.
"""

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

from masterdata.models import PhaseType


Q3 = Decimal("0.001")
Q2 = Decimal("0.01")


def _q(value, places=Q2):
    if value is None:
        return Decimal("0")
    return Decimal(value).quantize(places, rounding=ROUND_HALF_UP)


def _d(value) -> Decimal:
    """Coerce to Decimal safely."""
    if value is None:
        return Decimal("0")
    return Decimal(str(value))


@dataclass
class SectionTotals:
    drilling_days: Decimal
    non_drilling_days: Decimal
    completion_days: Decimal
    total_days: Decimal
    calculated_rate_m_per_day: Decimal

    @property
    def drilling_rate_m_per_day(self) -> Decimal:
        """Backward-compatible name used by the original calculation tests."""
        return self.calculated_rate_m_per_day


@dataclass
class ProposalTotals:
    total_dryhole_days: Decimal
    total_completion_days: Decimal
    total_rig_days: Decimal


# ---------------------------------------------------------------------------
# Section-level calculation
# ---------------------------------------------------------------------------

def _is_completion(section) -> bool:
    from proposals.models import SectionKind
    return section.section_kind == SectionKind.COMPLETION or section.is_completion


def calculate_section_totals(section) -> SectionTotals:
    """Sum effective hours by phase type for a single casing section."""
    drilling_hours = Decimal("0")
    non_drilling_hours = Decimal("0")
    completion_hours = Decimal("0")

    # A completion section is completion work whatever the master activity's
    # phase_type says: activities are shared across Tab 2.0 packages (K4).
    completion_section = _is_completion(section)

    for pa in section.activities.select_related("activity").all():
        hours = pa.effective_hours or Decimal("0")
        ptype = PhaseType.COMPLETION if completion_section else pa.activity.phase_type
        if ptype == PhaseType.DRILLING:
            drilling_hours += hours
        elif ptype == PhaseType.COMPLETION:
            completion_hours += hours
        else:
            non_drilling_hours += hours

    drilling_days = drilling_hours / Decimal("24")
    non_drilling_days = non_drilling_hours / Decimal("24")
    completion_days = completion_hours / Decimal("24")
    total_days = drilling_days + non_drilling_days + completion_days

    interval = _d(section.interval_length_m) if section.depth_m else Decimal("0")
    if drilling_days > 0 and interval > 0:
        rate = interval / drilling_days
    else:
        rate = Decimal("0")

    return SectionTotals(
        drilling_days=_q(drilling_days, Q3),
        non_drilling_days=_q(non_drilling_days, Q3),
        completion_days=_q(completion_days, Q3),
        total_days=_q(total_days, Q3),
        calculated_rate_m_per_day=_q(rate, Q2),
    )


def recalculate_section(section, save: bool = True) -> SectionTotals:
    totals = calculate_section_totals(section)
    section.drilling_days = totals.drilling_days
    section.non_drilling_days = totals.non_drilling_days
    section.completion_days = totals.completion_days
    section.total_days = totals.total_days
    section.calculated_rate_m_per_day = totals.calculated_rate_m_per_day
    if save:
        section.save(update_fields=[
            "drilling_days", "non_drilling_days", "completion_days",
            "total_days", "calculated_rate_m_per_day",
        ])
    return totals


# ---------------------------------------------------------------------------
# Proposal-level calculation
# ---------------------------------------------------------------------------

def calculate_proposal_totals(proposal) -> ProposalTotals:
    """Calculate proposal-level totals matching Excel A.Proposal logic.

    Excel breakdown:
      - DRY HOLE BASED (DAYS) = SUM(R36:R42) — total_days of non-completion sections
      - COMPLETION BASED (DAYS) = SUM(R43) — total_days of completion sections
      - RIG DAYS = all_sections_total
        (includes Pre Spud, all drilling holes, Completion, Rig Release;
        F74/F75 mob/demob are header-only and not added)
    """
    from proposals.models import SectionKind

    dryhole = Decimal("0")
    completion = Decimal("0")
    sum_all_days = Decimal("0")

    for section in proposal.casing_sections.all():
        sum_all_days += section.total_days

        if _is_completion(section):
            completion += section.total_days
        elif section.section_kind == SectionKind.DRILLING:
            # Only drilling hole sections count toward dry hole days
            dryhole += section.total_days
        # Pre Spud and Rig Release contribute to rig_days but NOT to
        # dryhole or completion (matches Excel SUMIFS exclusion)

    # F31 = MAX(CA) − MAX(BZ) + SUM(F29:J30): mob/demob (F74/F75) are not added.
    rig_days = sum_all_days

    return ProposalTotals(
        total_dryhole_days=_q(dryhole, Q2),
        total_completion_days=_q(completion, Q2),
        total_rig_days=_q(rig_days, Q2),
    )


def recalculate_proposal(proposal, save: bool = True) -> ProposalTotals:
    """Recalculate all sections then proposal totals."""
    # Refresh each section first so cached fields are current
    for section in proposal.casing_sections.all():
        recalculate_section(section)
    # Re-fetch to pick up fresh values
    proposal.refresh_from_db()
    totals = calculate_proposal_totals(proposal)
    proposal.total_dryhole_days = totals.total_dryhole_days
    proposal.total_completion_days = totals.total_completion_days
    proposal.total_rig_days = totals.total_rig_days
    if save:
        proposal.save(update_fields=[
            "total_dryhole_days", "total_completion_days", "total_rig_days",
        ])
    # Auto-calculate overlap liner values on the Well
    update_overlap_liners(proposal)
    return totals


# ---------------------------------------------------------------------------
# Overlap liner auto-calculation
# ---------------------------------------------------------------------------
# In the Excel source (A.Proposal), overlap liner is calculated as:
#   Overlap Liner 7"   = depth of casing ABOVE the 7" liner − TOL of 7" liner
#   Overlap Liner 4½"  = depth of casing ABOVE the 4½" liner − TOL of 4½" liner
# ---------------------------------------------------------------------------

_LINER_7_OD = Decimal("7")
_LINER_4_OD = Decimal("4.5")
_OD_TOLERANCE = Decimal("0.05")


def _find_liner_and_previous(sections, target_od):
    """Find a liner section by OD and return (liner_section, previous_section)."""
    for idx, sec in enumerate(sections):
        if sec.od_csg is None or sec.top_of_liner_m is None:
            continue
        if abs(sec.od_csg - target_od) <= _OD_TOLERANCE:
            prev = sections[idx - 1] if idx > 0 else None
            return sec, prev
    return None, None


def update_overlap_liners(proposal):
    """Recalculate overlap_liner_7in_m and overlap_liner_4in_m on the Well."""
    sections = list(
        proposal.casing_sections.order_by("order").only(
            "od_csg", "depth_m", "top_of_liner_m", "order",
        )
    )
    well = proposal.well
    changed = False

    liner7, prev7 = _find_liner_and_previous(sections, _LINER_7_OD)
    if liner7 and prev7 and prev7.depth_m:
        overlap_7 = _q(prev7.depth_m - liner7.top_of_liner_m, Q2)
        if well.overlap_liner_7in_m != overlap_7:
            well.overlap_liner_7in_m = overlap_7
            changed = True
    elif well.overlap_liner_7in_m is not None:
        well.overlap_liner_7in_m = None
        changed = True

    liner4, prev4 = _find_liner_and_previous(sections, _LINER_4_OD)
    if liner4 and prev4 and prev4.depth_m:
        overlap_4 = _q(prev4.depth_m - liner4.top_of_liner_m, Q2)
        if well.overlap_liner_4in_m != overlap_4:
            well.overlap_liner_4in_m = overlap_4
            changed = True
    elif well.overlap_liner_4in_m is not None:
        well.overlap_liner_4in_m = None
        changed = True

    if changed:
        well.save(update_fields=["overlap_liner_7in_m", "overlap_liner_4in_m"])
