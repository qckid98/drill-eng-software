"""
Drilling-time calculation engine.

This module is the Python-side replacement for the formula network in the
source workbook (sheets `A.Proposal`, `Tab 1.0`, `Tab 2.0`, `Tab 3.0`, `Chart`).

Calculation flow (mirrors Excel):
1. For each ProposalActivity, compute hours based on its calc_method:
   - FIXED: use default_hours from master activity
   - INTERVAL_ROP: (interval_m / drilling_rate) × 24
   - RATE_BASED: calculated from operational rates (depth, stands, joints)
   - MANUAL: engineer provides hours_override
   Then add adjusting_hours on top.

2. Per casing section:
     drilling_days      = Σ(hours of DRILLING activities)      / 24
     non_drilling_days  = Σ(hours of NON_DRILLING activities)  / 24
     completion_days    = Σ(hours of COMPLETION activities)    / 24
     total_days         = drilling + non_drilling + completion
     calculated_rate    = interval_length_m / drilling_days

3. Per proposal (matches Excel A.Proposal formulas):
     total_dryhole_days    = Σ total_days of non-completion sections
     total_completion_days = Σ total_days of completion sections
     total_rig_days        = SUM(all section days) + mob + demob

   Excel formula (A.Proposal row 31):
     RIG DAYS = MAX(Chart!CA) − MAX(Chart!BZ) + SUM(F29:J30)
   Which simplifies to: all_section_days + mob + demob
"""

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

from masterdata.models import HoursCalcMethod, PhaseType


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
# Activity hours calculation (replaces Excel Tab 1.0 formulas)
# ---------------------------------------------------------------------------

def calculate_activity_hours(proposal_activity) -> Decimal:
    """Calculate STD hours for a single ProposalActivity based on its calc_method.

    This replaces Excel Tab 1.0 col X formulas:
    - FIXED: return default_hours
    - INTERVAL_ROP: (interval / ROP) × 24
    - RATE_BASED: depth-based calculation using operational rates
    - MANUAL: return 0 (engineer must override)

    Does NOT include adjusting_hours — that's added by effective_hours property.
    """
    activity = proposal_activity.activity
    section = proposal_activity.casing_section
    calc_method = activity.hours_calc_method

    if calc_method == HoursCalcMethod.FIXED:
        return _d(activity.default_hours)

    if calc_method == HoursCalcMethod.INTERVAL_ROP:
        return _calc_interval_rop(section)

    if calc_method == HoursCalcMethod.RATE_BASED:
        return _calc_rate_based(proposal_activity)

    # MANUAL — no automatic calculation
    return Decimal("0")


def _calc_interval_rop(section) -> Decimal:
    """Excel formula: =(depth_current - depth_previous) / ROP × 24

    Where:
    - depth_current = section.depth_m
    - depth_previous = previous section's depth_m (by order)
    - ROP = section.drilling_rate_m_per_day (input from A.Proposal casing table)
    """
    depth = _d(section.depth_m)
    prev_depth = _d(section.previous_depth)
    rop = _d(section.drilling_rate_m_per_day)

    if rop <= 0 or depth <= 0:
        return Decimal("0")

    interval = depth - prev_depth
    if interval <= 0:
        return Decimal("0")

    # (interval_m / ROP_m_per_day) × 24 hours_per_day
    return (interval / rop) * Decimal("24")


def _calc_rate_based(proposal_activity) -> Decimal:
    """Rate-based calculation for RIH/POOH/Trip activities.

    Uses operational rates from the proposal:
    - LENGTH_PER_STAND (m)
    - RATE_RIH_POOH (min/stand)
    - RATE_RUNNING_CASING (min/joint)
    - RATE_STAND_UP (min/stand)
    - LENGTH_PER_JOINT (m)

    Common formulas from Excel:
    - RIH/POOH: (depth / length_per_stand) × rate_min_per_stand / 60
    - Running Casing: (depth / length_per_joint) × rate_min_per_joint / 60
    - Trip: (depth / length_per_stand) × rate_min_per_stand / 60 × 2 (round trip)

    Falls back to default_hours if rates not available.
    """
    section = proposal_activity.casing_section
    activity = proposal_activity.activity
    proposal = section.proposal

    depth = _d(section.depth_m)
    if depth <= 0:
        return _d(activity.default_hours)

    # Get operational rates from proposal
    rates = _get_operational_rates(proposal)
    if not rates:
        return _d(activity.default_hours)

    desc_upper = activity.description.upper()

    # Determine which rate formula to use based on activity description
    if any(kw in desc_upper for kw in ("RIH CASING", "RUNNING CASING", "RUN CASING")):
        length_per_joint = rates.get("LENGTH_PER_JOINT", Decimal("0"))
        rate_per_joint = rates.get("RATE_RUNNING_CASING", Decimal("0"))
        if length_per_joint > 0 and rate_per_joint > 0:
            joints = depth / length_per_joint
            return (joints * rate_per_joint) / Decimal("60")

    elif any(kw in desc_upper for kw in ("POOH", "RIH", "TRIP", "ROUND TRIP")):
        length_per_stand = rates.get("LENGTH_PER_STAND", Decimal("0"))
        rate_per_stand = rates.get("RATE_RIH_POOH", Decimal("0"))
        if length_per_stand > 0 and rate_per_stand > 0:
            stands = depth / length_per_stand
            hours = (stands * rate_per_stand) / Decimal("60")
            # Round trip = ×2
            if "ROUND TRIP" in desc_upper or "TRIP" in desc_upper:
                hours = hours * Decimal("2")
            return hours

    elif "STAND" in desc_upper or "STAND-UP" in desc_upper or "STANDUP" in desc_upper:
        length_per_stand = rates.get("LENGTH_PER_STAND", Decimal("0"))
        rate_stand_up = rates.get("RATE_STAND_UP", Decimal("0"))
        if length_per_stand > 0 and rate_stand_up > 0:
            stands = depth / length_per_stand
            return (stands * rate_stand_up) / Decimal("60")

    # Fallback to default hours if no matching rate formula
    return _d(activity.default_hours)


def _get_operational_rates(proposal) -> dict:
    """Extract operational rates from proposal as a dict.

    Maps rate_name keywords to Decimal values.
    """
    rates = {}
    for rate in proposal.operational_rates.all():
        name_upper = rate.rate_name.upper()
        value = _d(rate.value)
        if "LENGTH PER STAND" in name_upper:
            rates["LENGTH_PER_STAND"] = value
        elif "RIH" in name_upper or "POOH" in name_upper:
            rates["RATE_RIH_POOH"] = value
        elif "RUNNING CASING" in name_upper or "RUN CASING" in name_upper:
            rates["RATE_RUNNING_CASING"] = value
        elif "STAND-UP" in name_upper or "STAND UP" in name_upper or "STANDUP" in name_upper:
            rates["RATE_STAND_UP"] = value
        elif "LENGTH PER JOINT" in name_upper or "JOINT" in name_upper:
            rates["LENGTH_PER_JOINT"] = value
    return rates


# ---------------------------------------------------------------------------
# Section-level calculation
# ---------------------------------------------------------------------------

def calculate_section_totals(section) -> SectionTotals:
    """Calculate drilling time totals for a single casing section.

    First computes calculated_hours for INTERVAL_ROP/RATE_BASED activities,
    then sums hours by phase type.
    """
    drilling_hours = Decimal("0")
    non_drilling_hours = Decimal("0")
    completion_hours = Decimal("0")

    for pa in section.activities.select_related("activity").all():
        # Compute and cache calculated_hours for formula-based activities
        if pa.activity.hours_calc_method in (
            HoursCalcMethod.INTERVAL_ROP, HoursCalcMethod.RATE_BASED
        ):
            computed = calculate_activity_hours(pa)
            if pa.calculated_hours != computed:
                pa.calculated_hours = computed
                pa.save(update_fields=["calculated_hours"])

        hours = pa.effective_hours or Decimal("0")
        ptype = pa.activity.phase_type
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
      - RIG DAYS = all_sections_total + mob + demob
        (includes Pre Spud, all drilling holes, Completion, Rig Release)
    """
    from proposals.models import SectionKind

    dryhole = Decimal("0")
    completion = Decimal("0")
    sum_all_days = Decimal("0")

    for section in proposal.casing_sections.all():
        sum_all_days += section.total_days

        if section.section_kind == SectionKind.COMPLETION or section.is_completion:
            completion += section.total_days
        elif section.section_kind == SectionKind.DRILLING:
            # Only drilling hole sections count toward dry hole days
            dryhole += section.total_days
        # Pre Spud and Rig Release contribute to rig_days but NOT to
        # dryhole or completion (matches Excel SUMIFS exclusion)

    rig_days = (
        sum_all_days
        + _d(proposal.mob_days)
        + _d(proposal.demob_days)
    )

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
